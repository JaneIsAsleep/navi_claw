import json
import httpx
import pytest

from navi.agent import Agent
from navi.gateway import Gateway
from navi.model import Reply
from navi.storage import packed, uid
from navi.tui import action_details
from navi.web import create_app
from test_gateway import Clock, ROOT


class Extract:
    def __init__(self, items):
        self.items = items

    async def chat(self, **request):
        assert not request['config'].get('native_search_request') and not request['tools']
        return Reply([{'type': 'text', 'text': packed({'items': self.items})}], 100, 40)


@pytest.fixture
def gateway(tmp_path):
    return Gateway(ROOT, tmp_path, Extract([]), Clock())


async def ask(gateway, text, session=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(gateway)), base_url='http://testserver') as client:
        response = await client.post('/api/chat', json={'text': text, 'session_id': session, 'web_search_enabled': True})
        assert response.status_code == 200
        job = response.json()
        await gateway.run_one()
        saved = gateway.require('jobs', job['id'])
        assert saved['status'] == 'succeeded', saved['error']
        return saved, gateway.db.one('SELECT * FROM actions WHERE job_id=?', (job['id'],))


def decide(gateway, action, decision='approve'):
    assert action['status'] == 'pending'
    gateway.decide(action['id'], decision, action['content_hash'])
    gateway.deliver()
    return gateway.require('actions', action['id'])['status']


class PlanningModel:
    def __init__(self, *turns):
        self.turns = iter(turns)
        self.calls = []

    async def chat(self, **request):
        self.calls.append(request)
        assert not request["config"].get("native_search_request")
        assert {"read_records", "propose_batch"} <= {entry["name"] for entry in request["tools"]}
        turn = next(self.turns)
        if isinstance(turn, str):
            return Reply([{"type": "text", "text": turn}])
        return Reply([{"type": "tool_use", "name": name, "input": args, "id": uid()} for name, args in turn])


async def test_planner_understands_followup_and_can_rewrite_survivor(gateway):
    gateway.settings.update({"api_key": "synthetic"})
    rows = [gateway.record("memory", {"title": title, "body": title, "enabled": True})
            for title in ("周五晚上去健身房", "周四晚上去健身房", "每周三晚上固定去健身房")]
    read = [("read_records", {"kind": "memory"})]
    merged = {"title": "健身安排", "body": "周三晚上固定健身，另有周四和周五晚上的安排。"}
    step = {"operation": "merge", "kind": "memory", "ids": [row["id"] for row in rows], "changes": merged}
    gateway.model = PlanningModel(read, "找到三条健身安排。", read, [("propose_batch", {"steps": [step]})])
    first, action = await ask(gateway, "整理重复项和可合并项")
    assert not action
    second, action = await ask(gateway, "能帮我合并这三条去健身房的记忆吗？", first["session_id"])
    assert "找到三条健身安排" in packed(gateway.model.calls[2]["messages"])
    assert "审批" in second["result"] and merged["body"] in action_details(action)
    assert len(gateway.snapshot()["records"]) == 3
    assert decide(gateway, action) == "delivered"
    records = gateway.snapshot()["records"]
    assert len(records) == 1 and records[0]["payload"]["body"] == merged["body"]
    assert records[0]["payload"]["title"] == merged["title"]


async def test_multi_kind_planning_and_independent_rejection(gateway):
    gateway.settings.update({"api_key": "synthetic"})
    goal = gateway.record("goal", {"title": "健身", "state": "active"})
    memory = gateway.record("memory", {"title": "旧计划", "body": "已过期", "enabled": True})
    steps = [
        {"kind": "goal", "operation": "update", "ids": [goal["id"]], "changes": {"next_step": "慢跑"}},
        {"kind": "memory", "operation": "delete", "ids": [memory["id"]]},
        {"kind": "reminder", "operation": "create", "changes": {"title": "慢跑", "when": "明天晚上八点"}},
    ]
    gateway.model = PlanningModel([("read_records", {"kind": kind}) for kind in ("goal", "memory")],
                                  [("propose_batch", {"steps": steps})])
    job, _ = await ask(gateway, "把健身的下一步改成慢跑，旧计划忘掉，明晚八点叫我去跑步。")
    actions = gateway.db.all("SELECT * FROM actions WHERE job_id=? ORDER BY rowid", (job["id"],))
    assert len(actions) == 3
    assert decide(gateway, actions[0]) == "delivered"
    decide(gateway, actions[1], "reject")
    assert decide(gateway, actions[2]) == "delivered"
    assert gateway.require("records", memory["id"])


async def test_plan_rejects_unseen_and_changed_targets(gateway):
    row = gateway.record("memory", {"title": "旧计划", "body": "旧", "enabled": True})
    job = gateway.chat("整理旧计划")
    agent = Agent(gateway)
    plan = {"steps": [{"kind": "memory", "operation": "delete", "ids": [row["id"]]}]}
    for changed in (False, True):
        if changed:
            await agent.call_tool(job, gateway.job_config(), "read_records", {"kind": "memory"})
            gateway.record("memory", {**row["payload"], "body": "新"}, row["id"])
        with pytest.raises(ValueError, match="未读取或已变化"):
            await agent.call_tool(job, gateway.job_config(), "propose_batch", plan)
    assert not gateway.snapshot()["actions"]


async def test_campus_conversational_confirmation_requires_review(gateway, monkeypatch):
    deadline = {"id": "test-1", "title": "课程作业", "due_at": gateway.clock() + 7200}

    async def dashboard():
        return {"deadlines": [deadline]}

    monkeypatch.setattr(gateway.campus, "dashboard", dashboard)
    agent = Agent(gateway)
    monkeypatch.setattr(agent, "pending_campus_reminder", lambda job: {"deadlines": [deadline]})
    job = gateway.chat("行，麻烦你照刚才的安排来吧")
    result = await agent.call_tool(job, gateway.job_config(), "schedule_campus_deadlines", {
        "deadline_ids": ["test-1"], "remind_before_minutes": 60,
    })
    assert result["status"] == "pending_approval"
    assert not gateway.snapshot()["schedules"]
    action = gateway.db.one("SELECT * FROM actions WHERE job_id=?", (job["id"],))
    assert json.loads(action["body"])["items"][0]["changes"]["next_due"] == deadline["due_at"] - 3600


def reminder(gateway, title, session=None):
    return gateway.schedule({'title': title, 'instruction': title, 'kind': 'once', 'session_id': session,
                             'next_due': gateway.clock() + 3600})


def campus_group(gateway, size, session=None):
    job = gateway.chat('确认', session)
    schedules = [reminder(gateway, f'课程 {index}', job['session_id']) for index in range(size)]
    gateway.db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (job['id'],))
    gateway.db.execute("INSERT INTO tool_calls VALUES(?,?,?,?,?,?)",
                       (uid(), job['id'], 'schedule_campus_deadlines', '{}', packed({'schedules': schedules}), gateway.clock()))
    return schedules


async def test_delete_latest_ddl_group_once_after_restart(gateway):
    untouched = campus_group(gateway, 2)
    group = campus_group(gateway, 4)
    untouched.extend(campus_group(gateway, 2, gateway.session()['id']))
    untouched.append(reminder(gateway, '课程 0'))
    gateway.settings.update({'api_key': 'synthetic'})
    gateway.settings.save_native_search_check(gateway.settings.native_search_identity(gateway.job_config()), 'supported')
    job, action = await ask(gateway, '删除新创建的这些ddl提醒')
    assert not gateway.db.all('SELECT * FROM usage')
    assert len(gateway.snapshot()['actions']) == 1 and not gateway.snapshot()['notifications']
    assert '审批' in job['result'] and '课程 3' in action_details(action)
    assert {item['target'] for item in json.loads(action['body'])['items']} == {row['id'] for row in group}
    assert not gateway.evidence(job['id'])['outbox']
    assert all(row['enabled'] for row in gateway.snapshot()['schedules'])
    with pytest.raises(ValueError):
        gateway.edit_action(action['id'], {'body': 'changed'})
    with pytest.raises(ValueError):
        gateway.decide(action['id'], 'approve', 'wrong')
    gateway.decide(action['id'], 'approve', action['content_hash'])
    restored = Gateway(ROOT, gateway.directory, gateway.model, gateway.clock)
    restored.recover()
    restored.deliver()
    restored.deliver()
    assert len(restored.evidence(job['id'])['deliveries']) == 1
    for row in group:
        assert restored.require('tasks', row['task_id'])['state'] == 'cancelled'
        assert restored.require('schedules', row['id'])['removed_from_reminders']
    assert all(restored.require('schedules', row['id'])['enabled'] for row in untouched)
    _, repeated = await ask(restored, '把刚刚创建的这些 DDL 提醒都删掉')
    assert not repeated


async def test_invalidated_batch_rolls_back_every_reminder(gateway):
    group = campus_group(gateway, 3)
    _, action = await ask(gateway, '把这批DDL提醒全部取消')
    last = json.loads(action['body'])['items'][-1]['target']
    gateway.edit_schedule(last, {'title': '已更改'})
    assert decide(gateway, action) == 'invalidated'
    assert all(gateway.require('schedules', row['id'])['enabled'] for row in group)
    assert not gateway.db.all("SELECT * FROM deliveries")
    assert not gateway.db.all("SELECT * FROM audit WHERE kind='tracking.ended'")


@pytest.mark.parametrize('kind,request_text,items,modify,changes,delete', [
    ('reminder', '批量创建两个提醒：明天8点喝水，明天9点阅读',
     [{'title': '喝水', 'when': '明天8点', 'state': 'active'}, {'title': '阅读', 'when': '明天9点'}],
     '把这批提醒统一改到明天10点', [{'when': '明天10点'}], '删除这批提醒'),
    ('goal', '批量创建目标：阅读、运动', [{'title': '阅读'}, {'title': '运动'}],
     '暂停全部目标', [], '删除全部目标'),
    ('memory', '批量添加记忆：喜欢茶、喜欢咖啡', [{'title': '茶', 'body': '喜欢茶', 'enabled': True}, {'title': '咖啡', 'body': '喜欢咖啡'}],
     '停用所有记忆', [], '删除这批记忆'),
])
async def test_create_update_delete(gateway, kind, request_text, items, modify, changes, delete):
    gateway.model = Extract(items)
    job, action = await ask(gateway, request_text)
    assert not gateway.snapshot()['records'] and not gateway.snapshot()['schedules']
    assert decide(gateway, action) == 'delivered'
    gateway.deliver()
    assert len(next(row['data']['ids'] for row in gateway.audit(job['id']) if row['kind'] == 'batch.applied')) == 2
    gateway.model = Extract(changes)
    _, action = await ask(gateway, modify)
    assert decide(gateway, action) == 'delivered'
    if kind == 'goal':
        assert all(row['payload']['state'] == 'paused' for row in gateway.snapshot()['records'])
        linked = gateway.schedule({'kind': 'once', 'goal_id': gateway.snapshot()['records'][0]['id'],
                                   'title': '关联提醒', 'instruction': '跟进', 'next_due': gateway.clock() + 100})
    elif kind == 'memory':
        assert not Agent(gateway).context()['memories']
        gateway.db.execute("UPDATE sessions SET summary='cached'")
    else:
        assert len({row['next_due'] for row in gateway.snapshot()['schedules']}) == 1
    _, action = await ask(gateway, delete)
    assert decide(gateway, action) == 'delivered'
    if kind == 'goal':
        assert '关联提醒' in action_details(action)
        assert not gateway.require('schedules', linked['id'])['enabled']
        assert all(row['payload']['state'] == 'cancelled' for row in gateway.snapshot()['records'])
    elif kind == 'memory':
        assert not gateway.snapshot()['records'] and not gateway.main_session()['summary']
    else:
        assert all(row['removed_from_reminders'] for row in gateway.snapshot()['schedules'])


async def test_named_batch_reject_duplicate_and_ambiguity(gateway):
    for title in ('阅读', '运动', '外语'):
        gateway.record('goal', {'title': title})
    gateway.model = Extract([{'name': '阅读'}, {'name': '运动'}])
    _, action = await ask(gateway, '删除阅读和运动两个目标')
    assert len(json.loads(action['body'])['items']) == 2
    assert decide(gateway, action, 'reject') == 'rejected'
    assert not gateway.db.all('SELECT * FROM outbox')
    gateway.record('goal', {'title': '阅读'})
    _, action = await ask(gateway, '删除阅读和运动两个目标')
    assert not action
    gateway.model = Extract([{'title': '重复'}, {'title': '重复'}])
    _, action = await ask(gateway, '批量创建目标：重复、重复')
    assert not action and len(gateway.snapshot()['records']) == 4


async def test_clarification_accepts_all(gateway):
    reminder(gateway, '喝水')
    reminder(gateway, '喝水')
    _, action = await ask(gateway, '取消喝水提醒')
    assert not action
    _, action = await ask(gateway, '全部取消')
    assert decide(gateway, action) == 'delivered'
    assert all(not row['enabled'] for row in gateway.snapshot()['schedules'])


async def test_expired_creation_rolls_back_and_preserves_strict_policy(gateway):
    gateway.settings.update({'notification_policy': 'strict'})
    gateway.model = Extract([{'title': '阅读', 'when': '两小时后'}, {'title': '喝水', 'when': '一分钟后'}])
    _, action = await ask(gateway, '批量创建提醒：两小时后阅读，一分钟后喝水')
    gateway.clock.now += 61
    assert decide(gateway, action) == 'invalidated'
    assert not gateway.snapshot()['schedules']
    assert not gateway.db.all('SELECT * FROM tasks')
    _, action = await ask(gateway, '批量创建提醒：两小时后阅读，一分钟后喝水')
    assert decide(gateway, action) == 'delivered'
    gateway.clock.now += 61
    gateway.tick()
    await gateway.run_one()
    gateway.deliver()
    notice, = gateway.db.all("SELECT status FROM actions WHERE kind='notification'")
    assert notice['status'] == 'pending'
    assert not gateway.snapshot()['notifications']


async def test_no_cross_session_fallback_or_monitor_removal(gateway):
    campus_group(gateway, 2, gateway.session()['id'])
    gateway.schedule({'title': '检查', 'instruction': '检查', 'kind': 'heartbeat'})
    _, action = await ask(gateway, '删除这些DDL提醒')
    assert not action
    _, action = await ask(gateway, '删除全部提醒')
    assert len(json.loads(action['body'])['items']) == 2
    _, another = await ask(gateway, '确认')
    assert not another and not gateway.db.all('SELECT * FROM outbox')
    assert decide(gateway, action) == 'delivered'
    assert [row['kind'] for row in gateway.snapshot()['schedules'] if row['enabled']] == ['heartbeat']


async def test_individual_edits_and_missing_targets(gateway):
    for name in ['茶', '咖啡']:
        gateway.record('memory', {'title': name, 'body': '旧内容'})
    gateway.model = Extract([{'name': '茶', 'body': '红茶'}, {'name': '咖啡', 'body': '拿铁'}])
    _, action = await ask(gateway, '批量修改记忆：茶改成红茶，咖啡改成拿铁')
    assert decide(gateway, action) == 'delivered'
    assert {row['payload']['body'] for row in gateway.snapshot()['records']} == {'红茶', '拿铁'}
    _, action = await ask(gateway, '删除茶和咖啡两个记忆')
    last = json.loads(action['body'])['items'][-1]['target']
    gateway.delete_record(last)
    assert decide(gateway, action) == 'invalidated'
    assert len(gateway.snapshot()['records']) == 1


@pytest.mark.parametrize('prompt', ['把剩下的提醒都删了', '你自己去看还剩下哪些提醒，然后都删了'])
async def test_remaining_reminders_from_inventory(gateway, prompt):
    first = reminder(gateway, '喝水')
    second = reminder(gateway, '散步', gateway.session()['id'])
    ended = reminder(gateway, '旧通知')
    gateway.edit_schedule(second['id'], {'operation': 'pause'})
    gateway.edit_schedule(ended['id'], {'operation': 'complete'})
    gateway.schedule({'title': '自动检查', 'instruction': '检查', 'kind': 'heartbeat'})
    job, action = await ask(gateway, prompt)
    assert '查到 2 项' in job['result'] and not gateway.evidence(job['id'])['usage']
    assert {row['target'] for row in json.loads(action['body'])['items']} == {first['id'], second['id']}
    assert gateway.require('schedules', first['id'])['enabled']
    assert decide(gateway, action) == 'delivered'
    assert all(gateway.require('schedules', row['id'])['removed_from_reminders'] for row in (first, second))
    assert not gateway.require('schedules', ended['id'])['removed_from_reminders']
    _, action = await ask(gateway, prompt)
    assert not action


async def test_inventory_followup_bound_to_shown_rows(gateway):
    reminders = [reminder(gateway, name) for name in ('早饭', '午饭', '晚饭')]
    job, action = await ask(gateway, '我有哪些提醒？')
    assert not action and all(name in job['result'] for name in ('早饭', '午饭', '晚饭'))
    extra = reminder(gateway, '睡觉')
    _, action = await ask(gateway, '删除第1、3条')
    assert decide(gateway, action) == 'delivered'
    assert [gateway.require('schedules', row['id'])['enabled'] for row in [*reminders, extra]] == [0, 1, 0, 1]
    await ask(gateway, '列出今天的提醒')
    gateway.edit_schedule(extra['id'], {'title': '新的名称'})
    job, action = await ask(gateway, '都删了')
    assert not action and '变化' in job['result']


async def test_inventory_pages_and_independent_approvals(gateway):
    for index in range(28):
        gateway.record('memory', {'title': f'偏好{index}'})
    first, action = await ask(gateway, '看看我的记忆')
    assert not action and '下一页' in first['result'] and '共 28 项' in first['result']
    page, action = await ask(gateway, '下一页')
    assert not action and '25. 偏好3' in page['result']
    job, _ = await ask(gateway, '全部停用')
    actions = gateway.evidence(job['id'])['actions']
    assert len(actions) == 2
    large, small = sorted(actions, key=lambda row: len(row['body']), reverse=True)
    assert decide(gateway, large) == 'delivered'
    assert decide(gateway, small, 'reject') == 'rejected'
    assert len(Agent(gateway).context()['memories']) == 4


@pytest.mark.parametrize('kind,label', [('memory', '记忆'), ('goal', '目标'), ('reminder', '提醒')])
async def test_merge_keeps_content_and_guards_survivor(gateway, kind, label):
    if kind == 'reminder':
        for instruction in ('带水杯', '多喝水'):
            gateway.schedule({'title': '补水', 'instruction': instruction, 'kind': 'once', 'next_due': gateway.clock() + 90})
        reminder(gateway, '补水')
    else:
        for content in ('带水杯', '多喝水'):
            gateway.record(kind, {'title': '补水', 'body': content})
    job, action = await ask(gateway, '合并同名的' + label)
    assert '可合并 1 组' in job['result']
    entries = json.loads(action['body'])['items']
    assert len(entries) == 2 and '保留' in action_details(action) and '移除' in action_details(action)
    assert decide(gateway, action) == 'delivered'
    listing, _ = await ask(gateway, '查看' + label)
    assert '带水杯' in listing['result'] and '多喝水' in listing['result']
    assert ('共 2 项' if kind == 'reminder' else '共 1 项') in listing['result']


async def test_cleanup_duplicate_does_not_delete_last_copy(gateway):
    for title in ('早餐', '早餐', '阅读'):
        gateway.record('goal', {'title': title})
    _, action = await ask(gateway, '自行清理重复目标')
    keeper = json.loads(action['body'])['items'][0]['target']
    gateway.record('goal', {'title': '午餐'}, keeper)
    assert decide(gateway, action) == 'invalidated'
    assert len(Agent(gateway).context()['goals']) == 3


async def test_semantic_grouping_does_not_consult_disabled_memory(gateway):
    class GroupModel:
        async def chat(self, **request):
            assert not request['config'].get('native_search_request')
            assert '不参与' not in request['system'] + packed(request['messages'])
            if len(request['messages']) == 1:
                return Reply([{'type': 'tool_use', 'id': 'read', 'name': 'read_records', 'input': {'kind': 'memory'}}])
            rows = json.loads(request['messages'][-1]['content'][0]['content'])['items']
            assert {row['title'] for row in rows} == {'早起', '作息'}
            return Reply([{'type': 'tool_use', 'id': 'plan', 'name': 'propose_batch', 'input': {'steps': [
                {'kind': 'memory', 'operation': 'merge', 'ids': [row['id'] for row in rows]}]}}])

    gateway.settings.update({'api_key': 'synthetic'})
    gateway.model = GroupModel()
    for title in ('早起', '作息', '不参与'):
        gateway.record('memory', {'title': title, 'body': '七点起床', 'enabled': title != '不参与'})
    job, action = await ask(gateway, '自行整理相似的记忆')
    assert action and '审批' in job['result']
    assert decide(gateway, action) == 'delivered'
    assert len(gateway.snapshot()['records']) == 2


async def test_read_only_and_declined_cleanup(gateway):
    gateway.record('goal', {'title': '读书', 'state': 'completed'})
    gateway.record('goal', {'title': '跑步'})
    job, action = await ask(gateway, '查看已完成目标')
    assert not action and '读书' in job['result'] and '跑步' not in job['result']
    job, action = await ask(gateway, '不要删除全部目标')
    assert not action
    _, action = await ask(gateway, '清理已完成的目标')
    assert decide(gateway, action) == 'delivered'
    assert [row['title'] for row in Agent(gateway).context()['goals']] == ['跑步']


async def test_ended_reminders_are_only_hidden_on_explicit_request(gateway):
    active = reminder(gateway, '保留')
    ended = reminder(gateway, '已结束')
    gateway.edit_schedule(ended['id'], {'operation': 'cancel'})
    job, action = await ask(gateway, '查看已取消提醒')
    assert not action and '保留' not in job['result']
    _, action = await ask(gateway, '清理已结束的提醒')
    assert json.loads(action['body'])['operation'] == 'hide'
    assert decide(gateway, action) == 'delivered'
    assert gateway.require('schedules', active['id'])['enabled']
    assert gateway.require('schedules', ended['id'])['removed_from_reminders']
    assert gateway.require('tasks', ended['task_id'])['state'] == 'cancelled'


async def test_generic_cleanup_separates_retired_and_duplicate_records(gateway):
    for name in ('茶', '茶', '咖啡', '旧习惯'):
        gateway.record('memory', {'title': name, 'enabled': name != '旧习惯'})
    job, _ = await ask(gateway, '帮我清理一下我的记忆')
    actions = {json.loads(row['body'])['operation']: row for row in gateway.evidence(job['id'])['actions']}
    assert set(actions) == {'merge', 'delete'}
    assert decide(gateway, actions['delete'], 'reject') == 'rejected'
    assert decide(gateway, actions['merge']) == 'delivered'
    assert sorted(row['payload']['title'] for row in gateway.snapshot()['records']) == sorted(['茶', '咖啡', '旧习惯'])
