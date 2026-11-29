"""Synthetic contracts and failure/recovery tests; never contain live student data."""
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from navi.agent import Agent, campus_source_note
from navi.campus import CampusError, CampusSessionExpired
from navi.cli import build_parser, execute
from navi.gateway import Gateway
from navi.tis import AREAS, ENDPOINTS, TisClient, exam_times, normalize, weeks
from navi.web import create_app

ROOT = Path(__file__).resolve().parents[3]
TERM = {'id': '2026-2027:1', 'year': '2026-2027', 'term': '1', 'label': '2026秋季'}
OLD = {'id': '2025-2026:2', 'year': '2025-2026', 'term': '2', 'label': '2026春季'}
CONTEXT = {'account': 'synthetic-account', 'terms': [TERM, OLD], 'current_semester': TERM['id'], 'permissions': dict.fromkeys(AREAS, True)}


class NoModel:
    async def complete(self, *args, **kwargs):
        raise AssertionError('TIS sync and monitoring must not call a model')


def raw_course(identity='one'):
    return {'id': identity, 'rwid': 'rw-one', 'rwh': 'SYNTHETIC-001', 'kcdm': 'TEST101', 'kcmc': '虚构课程',
            'sxbj': '1', 'xf': '3', 'dgjsmc': '测试教师', 'pkjgmx': '周一 3-4 节，测试教室', 'xksj': '2026-09-01'}


def raw_timetable(label='1-16周', mask='0' + '1' * 16 + '0' * 17, location='测试教室'):
    return {'RWH': 'SYNTHETIC-001', 'KEY': 'xq1_jc2', 'KSJC': 3, 'JSJC': 4, 'ZC': mask,
            'SKSJ': f'虚构课程\n[测试教师]\n[TEST101]\n[{label}][{location}][3-4节]'}


def test_timetable_mask_parity_split_locations_and_periods():
    assert weeks('', '0' + '10' * 8 + '0' * 17) == list(range(1, 17, 2))
    assert weeks('1-8单周，10-16双周，19周') == [1, 3, 5, 7, 10, 12, 14, 16, 19]
    rows = [raw_timetable('1-7单周', '', '甲教室'), raw_timetable('2-8双周', '', '乙教室')]
    periods = [{'xj': '3', 'kssj': '10:20'}, {'xj': '4', 'jssj': '12:10'}]
    result = normalize('timetable', rows + rows, TERM, periods)
    assert len(result) == 1 and result[0]['weeks'] == list(range(1, 9))
    assert len(result[0]['segments']) == 2 and result[0]['starts_at'] == '10:20' and result[0]['ends_at'] == '12:10'
    assert all(s['location'] and s['teachers'] for s in result[0]['segments'])
    changed = normalize('timetable', [raw_timetable(location='新教室')], TERM, periods)[0]
    assert changed['id'] == result[0]['id']
    unknown = normalize('timetable', [raw_timetable('待定', '')], TERM, periods)[0]
    assert unknown['weeks'] == [] and unknown['parse_warnings']


def test_exams_timezone_partial_date_and_grades_without_inferred_pass_fail():
    label, start, end, precision = exam_times({'KSRQ2': '2026-12-02', 'KSJTSJ': '09:00-11:00'})
    assert end - start == 7200 and precision == 'minute'
    assert exam_times({'KSRQ2': '2026-12-02'})[1:] == (None, None, 'date')
    assert exam_times({'KSSJMS': '时间待安排'})[1:] == (None, None, 'unknown')
    assert exam_times({'KSRQ2': '2026-02-30', 'KSJTSJ': '09:00-11:00'})[1:] == (None, None, 'unknown')
    assert exam_times({'KSRQ2': '2026-12-02', 'KSJTSJ': '25:00-26:00'})[1:] == (None, None, 'date')
    _, valid_start, invalid_end, _ = exam_times({'KSRQ2': '2026-12-02', 'KSJTSJ': '09:00-25:00'})
    assert valid_start and invalid_end is None
    grade = {'rwid': 'r1', 'glcjid': 'g1', 'kcdm': 'TEST', 'kcmc': '虚构课程', 'xscj': '0', 'zzcj': '缓考', 'cjbzmc': '待审核'}
    row = normalize('grades', [grade], TERM)[0]
    assert row['grade'] == '0' and row['final_grade'] == '缓考' and '待审核' in row['status']
    assert not any(k in row for k in ('gpa', 'passed', 'xh', 'username'))
    assert normalize('courses', [{**raw_course(), 'sxbj': 'A'}], TERM)[0]['status'] == '候补'
    exam = normalize('exams', [{'KCDM': 'TEST', 'KCMC': '虚构课程', 'KSRQ2': '2026-12-02', 'KSJTSJ': '09:00-11:00', 'CDMC': '测试考场', 'ZWH': '7'}], TERM)[0]
    assert exam['seat'] == '7' and exam['ends_at'] - exam['starts_at'] == 7200
    with pytest.raises(CampusError, match='其他学期'):
        normalize('grades', [{**grade, 'xnxq': '2025-20262'}], TERM)


@pytest.mark.asyncio
async def test_student_menu_permissions_accept_relative_paths_and_refuse_other_role():
    client = TisClient(SimpleNamespace(session_key=lambda: 'scope', _client=lambda: httpx.AsyncClient()))
    roles = {'01': [{'url': 'cjgl/grcjcx/go/1'}, {'url': '/Xsxk/query/1'}]}
    async def read(http, path, values=None, **kwargs):
        if path == '/user/me':
            return {'id': 'synthetic-id', 'yhdm': 'synthetic-user', 'roleAuth': roles}
        if path.endswith('querydangqianxnxq'):
            return {'XN': TERM['year'], 'XQ': '1'}
        return [{'XN': TERM['year'], 'XQ': '1', 'XNXQMC': TERM['label']}]
    client.request = read
    result = await client.context()
    assert result['permissions'] == {'timetable': True, 'exams': False, 'grades': True, 'courses': True}
    assert 'synthetic-id' not in json.dumps(result) and 'synthetic-user' not in json.dumps(result)
    roles.clear()
    roles['02'] = [{'url': 'cjgl/grcjcx/go/1'}]
    with pytest.raises(CampusError, match='学生权限'):
        await client.context()


@pytest.mark.asyncio
async def test_client_paginates_grade_json_exam_form_and_blocks_incomplete_pages():
    client = TisClient(None)
    calls = []
    async def request(http, path, values, as_json=False):
        calls.append((path, values, as_json))
        page = values.get('current', values.get('pageNum'))
        body = {'list': [{'id': n} for n in range((page - 1) * 2, min(page * 2, 5))], 'total': 5, 'pageNum': page}
        return {'content': body} if as_json else body
    client.request = request
    assert len(await client.paged(None, 'grades', {'xn': TERM['year'], 'xq': '1'}, 2)) == 5
    assert len(calls) == 3 and all(c[2] and c[1]['pageSize'] == 2 for c in calls)
    calls.clear()
    assert len(await client.paged(None, 'exams', {'pxn': TERM['year'], 'pxq': '1'}, 2)) == 5
    assert all(not c[2] and 'pageNum' in c[1] for c in calls)
    async def broken(*args, **kwargs):
        return {'total': 5, 'list': [{'id': 1}], 'pageNum': 1}
    client.request = broken
    with pytest.raises(CampusError, match='分页'):
        await client.paged(None, 'exams', {}, 2)


@pytest.mark.asyncio
async def test_transport_expiry_and_error_sanitization():
    campus = SimpleNamespace(_read_session=lambda: [], _cookie_header=lambda *a: {})
    client = TisClient(campus)
    for response, exception in [
        (httpx.Response(200, text='<html>cas/login secret-response</html>', headers={'content-type': 'text/html'}), CampusSessionExpired),
        (httpx.Response(403, text='private response'), CampusError),
        (httpx.Response(200, json={'code': 500, 'msg': 'private response'}), CampusError),
    ]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response)) as http:
            with pytest.raises(exception) as error:
                await client.request(http, ENDPOINTS['grades'])
            assert 'private' not in str(error.value) and 'secret-response' not in str(error.value)
    with pytest.raises(ValueError):
        await client.request(None, '/Xsxk/addXuanke')


def gateway(tmp_path, monkeypatch):
    g = Gateway(ROOT, tmp_path, NoModel(), lambda: 1806400000.0)
    state = {'scope': 'session-one', 'context': copy.deepcopy(CONTEXT), 'failures': {}, 'rows': {a: [] for a in AREAS}, 'calls': []}
    state['rows']['courses'] = [raw_course()]
    monkeypatch.setattr(g.campus, 'session_key', lambda: state['scope'])
    monkeypatch.setattr(g.campus, 'status', lambda: {'logged_in': bool(state['scope'])})
    async def context():
        if state.get('context_error'):
            raise state['context_error']
        return copy.deepcopy(state['context'])
    async def fetch(area, term):
        state['calls'].append((area, term['id']))
        if state['failures'].get(area):
            raise state['failures'][area]
        rows = state['rows'][area]
        return {'items': normalize(area, rows, term), 'raw_count': len(rows)}
    monkeypatch.setattr(g.tis.client, 'context', context)
    monkeypatch.setattr(g.tis.client, 'fetch', fetch)
    return g, state


@pytest.mark.asyncio
async def test_incremental_restart_account_and_semester_isolation(tmp_path, monkeypatch):
    g, state = gateway(tmp_path, monkeypatch)
    first = await g.tis.sync()
    original = first['areas']['courses']['items'][0]
    assert first['changes']['courses']['added'] == 1 and not g.tis_monitor.status()['enabled']
    g.clock = lambda: 1806400300.0
    again = await g.tis.sync()
    assert all(not any(c.values()) for c in again['changes'].values())
    repeated = again['areas']['courses']['items'][0]
    assert repeated['updated_at'] == original['updated_at'] and repeated['fetched_at'] > original['fetched_at']
    state['rows']['courses'][0]['sxbj'] = 'A'
    updated = await g.tis.sync()
    assert updated['changes']['courses']['changed'] == 1
    assert (await g.tis.dashboard(OLD['id']))['areas']['courses']['count'] == 0
    old_term = await g.tis.sync(OLD['id'])
    assert old_term['areas']['courses']['items'][0]['id'] != original['id']
    restored, other_state = gateway(tmp_path, monkeypatch)
    assert (await restored.tis.dashboard())['areas']['courses']['items'][0]['status'] == '候补'
    state['scope'] = 'session-two'
    state['context']['account'] = 'different-account'
    assert (await g.tis.dashboard())['areas']['courses']['count'] == 0
    state['scope'] = 'session-three'
    state['context']['account'] = CONTEXT['account']
    assert (await g.tis.dashboard())['areas']['courses']['count'] == 1
    state['rows']['courses'] = []
    removed = await g.tis.sync()
    assert removed['changes']['courses']['removed'] == 1


@pytest.mark.asyncio
async def test_partial_failures_expiry_and_recovery_preserve_successful_snapshots(tmp_path, monkeypatch):
    g, state = gateway(tmp_path, monkeypatch)
    await g.tis.sync()
    old = g.db.one("SELECT data,succeeded FROM tis_snapshots WHERE area='courses'")
    state['failures']['courses'] = CampusError('请求失败')
    value = await g.tis.sync()
    assert value['status'] == 'partial' and value['areas']['courses']['stale']
    assert g.db.one("SELECT data,succeeded FROM tis_snapshots WHERE area='courses'") == old
    state['context_error'] = CampusSessionExpired('TIS 会话失效')
    value = await g.tis.sync()
    assert value['status'] == 'auth_required' and value['areas']['courses']['count'] == 1
    state.pop('context_error')
    state['failures'].clear()
    value = await g.tis.sync()
    assert value['status'] == 'ok' and value['changes']['courses'] == {'added': 0, 'changed': 0, 'removed': 0}
    state['context_error'] = CampusError('验证暂不可用')
    query = await g.tis.query('courses', refresh=True)
    assert query['status'] == 'failed' and query['stale'] and query['total'] == 1


@pytest.mark.asyncio
async def test_account_change_during_read_discards_late_result(tmp_path, monkeypatch):
    g, state = gateway(tmp_path, monkeypatch)
    async def late(area, term):
        state['scope'] = 'other-session'
        return {'items': normalize('courses', [raw_course()], term), 'raw_count': 1}
    monkeypatch.setattr(g.tis.client, 'fetch', late)
    with pytest.raises(CampusSessionExpired):
        await g.tis.sync(areas=['courses'])
    assert not g.db.all('SELECT * FROM tis_snapshots')


async def monitor_run(g):
    g.tick()
    await g.run_one()
    return g.db.all("SELECT * FROM jobs WHERE kind='tis' ORDER BY created,rowid")[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize('policy', ['daily', 'strict'])
async def test_opt_in_monitor_baseline_manual_sync_replay_partial_recovery_and_approval(tmp_path, monkeypatch, policy):
    g, state = gateway(tmp_path, monkeypatch)
    g.settings.update({'notification_policy': policy})
    await g.tis.sync()
    assert not g.db.all("SELECT * FROM schedules WHERE kind='tis'")
    g.tis_monitor.configure(True, 300)
    assert (await monitor_run(g))['status'] == 'succeeded'
    assert not g.db.all('SELECT * FROM actions')
    state['rows']['courses'][0]['sxbj'] = 'A'
    await g.tis.sync()  # Manual sync must not consume the monitor's notification cursor.
    state['failures']['grades'] = CampusError('暂不可用')
    g.clock = lambda: 1806400300.0
    job = await monitor_run(g)
    assert job['status'] == 'succeeded' and g.tis_monitor.status()['status'] == 'partial'
    action, = g.db.all('SELECT * FROM actions')
    assert '已选课程' in action['body'] and '虚构课程' not in action['body']
    assert action['status'] == ('approved' if policy == 'daily' else 'pending')
    assert len(g.db.all('SELECT * FROM outbox')) == (1 if policy == 'daily' else 0)
    await g.tis_monitor.run(job)
    state['failures'].clear()
    g.clock = lambda: 1806400600.0
    await monitor_run(g)
    assert len(g.db.all('SELECT * FROM actions')) == 1
    state['context_error'] = CampusSessionExpired('会话失效')
    g.clock = lambda: 1806400900.0
    assert (await monitor_run(g))['error_code'] == 'campus_auth_required'
    assert not g.tis_monitor.status()['enabled']


@pytest.mark.asyncio
async def test_monitor_pause_during_fetch_wins(tmp_path, monkeypatch):
    g, state = gateway(tmp_path, monkeypatch)
    await g.tis.metadata()
    g.tis_monitor.configure(True, 300)
    original = g.tis.client.fetch
    async def pause(area, term):
        g.tis_monitor.configure(False)
        return await original(area, term)
    monkeypatch.setattr(g.tis.client, 'fetch', pause)
    await monitor_run(g)
    assert not g.db.all('SELECT * FROM actions') and not g.tis_monitor.status()['enabled']


@pytest.mark.asyncio
async def test_api_chat_query_pagination_and_consent(tmp_path, monkeypatch):
    g, state = gateway(tmp_path, monkeypatch)
    state['rows']['courses'] = [raw_course(str(i)) for i in range(25)]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(g)), base_url='http://localhost') as client:
        response = await client.get('/api/campus/tis?refresh=true')
        assert response.status_code == 200 and response.json()['areas']['courses']['count'] == 25
        assert 'account' not in response.json() and 'scope' not in response.json()
        assert (await client.get('/api/campus/tis?semester=invalid')).status_code == 400
        assert (await client.put('/api/campus/tis/monitor', json={'enabled': True, 'interval_seconds': 1})).status_code == 400
        assert (await client.get('/api/campus/tis/query?area=mutate')).status_code == 400
    job = g.chat('查询我的已选课程')
    agent = Agent(g)
    result = await agent.call_tool(job, g.job_config(), 'query_tis', {'area': 'courses'})
    assert len(result['items']) == 20 and result['total'] == 25 and result['next_offset'] == 20
    assert 'TIS' in campus_source_note([result])
    with pytest.raises(ValueError, match='成绩'):
        await agent.call_tool(job, g.job_config(), 'query_tis', {'area': 'grades'})
    with pytest.raises(ValueError, match='明确'):
        await agent.call_tool(job, g.job_config(), 'configure_tis_monitor', {'operation': 'enable'})
    grades = g.chat('查询当前学期成绩')
    result = await agent.call_tool(grades, g.job_config(), 'query_tis', {'area': 'grades'})
    assert result['status'] == 'ok'


def test_cli_tis_historical_query_and_monitor_are_separate():
    calls = []
    api = SimpleNamespace(call=lambda *a, **k: calls.append((a, k)))
    execute(api, build_parser().parse_args(['tis', '--area', 'exams', '--semester', '2025-2026:2', '--refresh']))
    assert '/campus/tis/query?' in calls[-1][0][1] and '2025-2026%3A2' in calls[-1][0][1]
    execute(api, build_parser().parse_args(['tis-monitor', '--enable']))
    assert calls[-1][0][1] == '/campus/tis/monitor' and calls[-1][0][2]['enabled'] is True


@pytest.mark.asyncio
async def test_tui_tis_sync_and_explicit_area_selection(tmp_path, monkeypatch):
    from navi.tui import NaviTerminal
    g, state = gateway(tmp_path, monkeypatch)
    async def empty_bb(refresh=False):
        return {'recent_messages': [], 'deadlines': []}
    monkeypatch.setattr(g, 'campus_dashboard', empty_bb)
    await g.tis.sync()
    app = NaviTerminal(transport=httpx.ASGITransport(app=create_app(g)))
    async with app.run_test(size=(105, 31)) as pilot:
        for _ in range(40):
            await pilot.pause(0.05)
            if app.online:
                break
        app.show_tis('courses')
        for _ in range(40):
            await pilot.pause(0.05)
            if app.tis_data and not app.tis_loading:
                break
        assert app.tis_data['areas']['courses']['count'] == 1
        assert any(row['payload']['title'] == '虚构课程' for row in app.library_rows())
        app.show_tis('grades')
        await pilot.pause(0.1)
        assert app.tis_area == 'grades' and not any(row['payload']['title'] == '虚构课程' for row in app.library_rows())
