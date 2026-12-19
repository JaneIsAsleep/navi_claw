import json
import re

from .item_edits import KIND_LABELS, PAGE_SIZE, name_key
from .inventory import (ENDED, FILTERS, LISTING, MANAGE, PAGE, REFERENCE, REMAINING, catalog, duplicate_groups,
                        filter_rows, fingerprint, prior_inventory, selected_rows, show_inventory, state, suggest_groups)
from .reminder_time import number, timezone_for
from .storage import packed


NOUN = {'reminder': r'提醒|定时任务', 'goal': '目标', 'memory': '记忆|记住|忘记'}
DELETE = re.compile(r'删除|删掉|移除|清除|清空|忘掉|忘记|删')
CANCEL = re.compile(r'取消|停止|关掉|关闭|撤销')
UPDATE = re.compile(r'修改|调整|更新|更改|改成|改为|改到|改名|暂停|恢复|完成|禁用|停用|启用')
CREATE = re.compile(r'创建|新建|新增|设置|设定|建立|添加|安排|保存|记住|提醒我')
GROUP = re.compile(r'批量|一并|一起|统一|分别|所有|全部|全都|都(?:给我|帮我)?(?:删|取消|改|设|调|暂停|恢复|停用|启用|完成|关)|[这那](?:些|批|几)|一批|多个|多条|多项')
COUNT = re.compile(r'([一两二三四五六七八九十百\d]{1,4})\s*(?:个(?!半?小时)|项|条|份)')
RECENT = re.compile(r'刚才|刚刚|刚[建设创加添]|新建|新创|新加|新增|上[一轮次批]|[这那](?:些|批|几|[一二两三四五六七八九十\d])|最近')
CAMPUS = re.compile(r'ddl|blackboard|校园|截止', re.I)
STATE = {'暂停': 'paused', '恢复': 'active', '完成': 'completed'}
NEW_VALUE = re.compile(r'改到|改为|改成|修改为|调整为|调整到|更新为')
LIST = re.compile(r'、|以及|和|[；;\n]')


def created_ids(gateway, job, kind, campus_only, all_campus=False):
    rows = gateway.db.all("""
        WITH receipts AS (
            SELECT job_id, result FROM tool_calls
            WHERE ?='reminder' AND name IN ('schedule_campus_deadline','schedule_campus_deadlines')
              AND json_extract(result,'$.error') IS NULL
            UNION ALL
            SELECT job_id, data FROM audit WHERE NOT ? AND kind='batch.applied'
              AND json_extract(data,'$.operation')='create' AND json_extract(data,'$.kind')=?
        )
        SELECT receipts.* FROM receipts JOIN messages ON messages.job_id=receipts.job_id
        JOIN jobs ON jobs.id=receipts.job_id
        WHERE messages.session_id=? AND messages.role='user' AND jobs.status='succeeded'
          AND messages.rowid<(SELECT rowid FROM messages WHERE job_id=? AND role='user')
        ORDER BY messages.rowid DESC
    """, (kind, bool(campus_only), kind, job['session_id'], job['id']))
    ids = []
    for row in rows:
        if not all_campus and row['job_id'] != rows[0]['job_id']:
            break
        result = json.loads(row['result'])
        ids.extend(result.get('ids', []))
        ids.extend(item['id'] for item in result.get('schedules', [result]) if item.get('id'))
    return list(dict.fromkeys(ids))


def resolve_targets(text, rows, items):
    result = []
    for item in items:
        name = item.get('name')
        if not isinstance(name, str) or not name_key(name) or name_key(name) not in name_key(text):
            raise ValueError('请列出要操作的每项名称。')
        exact = [row for row in rows if row['id'] == name or name_key(row['title']) == name_key(name)]
        matches = exact or [row for row in rows if name_key(name) in name_key(row['title'])]
        if len(matches) != 1:
            raise ValueError(f'「{name}」没有唯一匹配，请补充名称或记录 ID。')
        result.append({'id': matches[0]['id'], **{key: value for key, value in item.items() if key != 'name'}})
    return result


def group_scope(text, kind):
    selector = NEW_VALUE.split(text, 1)[0]
    if not re.search(NOUN[kind], selector):
        return None
    campus = kind == 'reminder' and CAMPUS.search(selector)
    recent = RECENT.search(selector)
    every = re.search(r'全部|所有|全都', selector)
    if not recent and not every:
        return None
    rest = re.sub(
        rf"{NOUN[kind]}|{DELETE.pattern}|{CANCEL.pattern}|{UPDATE.pattern}|{CREATE.pattern}|{COUNT.pattern}|"
        r'请你?|帮我|麻烦你?|把|将|给我|我想要?|我的|我|在|刚刚?|才|新|了|掉|的|这|那|最近|上次|上一轮|上一批|'
        r'一批|批量|批|些|几|所有|全部|全|都|同时|一并|一起|统一|普通|站内|时间|内容|标题|下一步|'
        r'来|一下|吧|[\s。！!，,]', '', selector)
    if campus:
        rest = CAMPUS.sub('', rest)
    if rest:
        return None
    if campus:
        return 'recent_campus' if recent else 'all_campus'
    return 'recent' if recent else 'all'


def named_removals(text, kind, rows):
    names = re.sub(r'^(?:请你?|帮我|把|将|批量|删除|取消|移除|删掉|我的|[：:\s])+', '', text)
    names = re.sub(rf'^(?:{NOUN[kind]})[：:]', '', names)
    names = re.sub(rf'(?:{COUNT.pattern}|{NOUN[kind]}|一起|全部|都|删除|取消|删掉|的|[！!。\s])+$', '', names)
    parts = [part.strip(' 「」“”"') for part in LIST.split(names)]
    if len(parts) >= 2 and all(parts):
        return resolve_targets(text, rows, [{'name': part} for part in parts])
    return None


async def extract_items(agent, job, config, kind, operation, shared):
    prompt = (
        f'提取用户本轮明确要求批量{operation}的{KIND_LABELS[kind]}，只输出 {{"items":[{{...}}]}}。'
        '不执行操作。缺信息或指代不明返回空数组，不猜测。'
        '创建时每项填 title，不填 state 或 enabled；修改或删除时用 name 逐字摘录用户点名的原名称。'
        '删除或取消只填 name。其他操作仅填写用户指定的字段，保留原话。'
        '目标用 title/body/next_step/state(active,paused,completed)，记忆用 title/body/enabled(布尔)，'
        '提醒用 title/instruction/when/state，创建提醒必须有 when，逐字摘录时间含日期和周期，不换算。'
        + ('本次对象已经选定，items 数组中仅返回一个包含统一改动的对象，不填 name。' if shared else
           '多个对象分别列出，不得省略。')
    )

    def validate(value):
        items = value.get('items')
        if not isinstance(items, list) or len(items) > PAGE_SIZE or any(
                not isinstance(item, dict) or set(item) - {'name', 'title', 'body', 'next_step', 'state', 'enabled', 'instruction', 'when'}
                for item in items):
            raise ValueError('批量项目格式或数量无效。')

    items = (await agent.structured(job, config, prompt, validate))['items']
    if (shared and len(items) != 1) or (not shared and len(items) < 2):
        raise ValueError('请分别列出各项名称和所需的改动或时间。')
    for item in items:
        if operation == 'create':
            if kind in {'reminder', 'goal'} and item.get('state') == 'active':
                item.pop('state')
            if kind == 'memory' and item.get('enabled') is True:
                item.pop('enabled')
        if 'when' in item and (not isinstance(item['when'], str) or item['when'] not in job['input']):
            raise ValueError('请明确每项提醒的时间。')
        if 'state' in item and not any(word in job['input'] and state == item['state'] for word, state in STATE.items()):
            raise ValueError('请明确要变更的状态。')
        if 'enabled' in item and not re.search('启用' if item['enabled'] else '停用|禁用', job['input']):
            raise ValueError('请明确要启用或停用记忆。')
    return items


async def plan_items(agent, job, config, kind, operation, text):
    if operation == 'create':
        return await extract_items(agent, job, config, kind, operation, False)
    rows = catalog(agent.g, kind)
    scope = group_scope(job['input'], kind)
    if scope is None:
        if operation in {'delete', 'cancel'}:
            named = named_removals(job['input'], kind, rows)
            if named:
                return named
        return resolve_targets(job['input'], rows, await extract_items(agent, job, config, kind, operation, False))
    if scope == 'all':
        selected = [row['id'] for row in rows]
    else:
        ids = created_ids(agent.g, job, kind, scope.endswith('_campus'), scope == 'all_campus')
        available = {row['id']: row for row in rows if row.get('session_id') == job['session_id']}
        selected = [identity for identity in ids if identity in available]
    if not selected:
        raise ValueError('没有找到可处理的这批记录，请在原对话操作或列出具体名称。')
    changes = {}
    if operation == 'update':
        states = [value for word, value in STATE.items() if word in text]
        if kind != 'memory' and len(states) == 1 and not re.search('改|调整|更新', text):
            changes = {'state': states[0]}
        elif kind == 'memory' and re.search('启用|停用|禁用', text) and not re.search('改|调整|更新', text):
            changes = {'enabled': '启用' in text}
        else:
            changes, = await extract_items(agent, job, config, kind, operation, True)
    return [{'id': identity, **changes} for identity in selected]


def scope_text(text, kind):
    scope = NEW_VALUE.split(text, 1)[0]
    scope = re.sub('|'.join(FILTERS), '', scope)
    scope = re.sub(r'还剩下|还剩余|还剩什么|去看|看一下|帮我|给我|麻烦|一下|一遍|一键|已取消|已结束|历史提醒|'
                   r'设置过|设置|保存过|保存|创建过|创建|安排|智能|哪几条|哪几项|都有什么|有多少[条项个]|关于|有关|相关|'
                   r'记住了什么|记住了哪些|记得哪些|记录了哪些|一共有几[条项个]|有几[条项个]|有哪几[条项个]', '', scope)
    scope = LISTING.sub('', scope)
    scope = re.sub(r'剩下|剩余|现有|当前|已有|现在|目前|然后|自己|自行|自动|帮忙|你|去|还|先|再|给|所有|全部|全都|都|'
                   r'普通|站内|单次|一次性|周期|重复性|今天|明天|过期|逾期|重复|同名|类似|相似|相关|相同|相近|相互|语义|意思|'
                   r'里面|名单|一共|一起|批量|统一|把|将|我|请|的|掉|了|吧|'
                   r'这页|这些|这批|它们|上面|刚才列出|刚才列|[，,。！!：:？?\s]', '', scope)
    for pattern in (NOUN[kind], MANAGE.pattern, DELETE.pattern, CANCEL.pattern, UPDATE.pattern):
        scope = re.sub(pattern, '', scope)
    return scope.strip('「」“”"')


def inventory_operation(text, kind, rows, selected):
    if re.search('合并|归并|整合|去重|重复(?!性)', text):
        if selected and '第' in text and '重复' not in text:
            return 'merge', [[row['id'] for row in rows]]
        return 'merge', duplicate_groups(kind, rows, similar='去重' not in text and '重复' not in text)
    if MANAGE.search(text) and not DELETE.search(text):
        if '清' in text and re.search('已停用|已禁用|已完成|过期|逾期', text):
            return 'delete', [{'id': row['id']} for row in rows]
        return 'merge', duplicate_groups(kind, rows)
    if DELETE.search(text) or CANCEL.search(text):
        return ('delete' if DELETE.search(text) else 'cancel'), [{'id': row['id']} for row in rows]
    if kind == 'memory':
        if re.search('停用|禁用|启用', text):
            enabled = '启用' in text
            return 'update', [{'id': row['id'], 'enabled': enabled} for row in rows if row.get('enabled', True) != enabled]
    else:
        for word, target in STATE.items():
            if word in text:
                return 'update', [{'id': row['id'], 'state': target} for row in rows
                                  if state(kind, row) != target and (state(kind, row) != 'completed' or word == '恢复')]
    return None, []


async def inventory_reply(agent, job, config, text, allow_write):
    if job['kind'] != 'chat' or job['task_id'] or job['trigger_key'].startswith('idea-start:'):
        return None
    kinds = [kind for kind, noun in NOUN.items() if re.search(noun, text)]
    if not kinds and re.search('记得什么|记得哪些', text):
        kinds = ['memory']
    lookup = LISTING.search(text) or re.fullmatch(r'(?:我的|现有|剩下的|当前的)?(?:提醒|目标|记忆)[?？。 ]*', text)
    directive = NEW_VALUE.split(text, 1)[0]
    manage = MANAGE.search(directive)
    page = PAGE.fullmatch(text.strip())
    verb_text = re.sub('|'.join(FILTERS) + '|已取消', '', text)
    mutation = DELETE.search(verb_text) or CANCEL.search(verb_text) or UPDATE.search(verb_text) or manage
    if CREATE.search(directive) and not (lookup or DELETE.search(directive) or CANCEL.search(directive)):
        return None
    if not (page or lookup or mutation):
        return None
    if re.search(r'调用\s*\w+|自动检查|监控|巡检|如何|怎么|举例|假如|如果|模拟|只讨论', text):
        return None
    if not page and not kinds and not (mutation and (REFERENCE.search(text) or REMAINING.search(text) or manage)):
        return None
    prior = prior_inventory(agent, job)
    if page and not prior:
        return None
    follow = prior and (page or (mutation and (not kinds or REFERENCE.search(text) or '这批' in text)))
    if follow:
        if not kinds and len(prior['groups']) > 1 and not page:
            return '上一份清单有多种记录，请说明本次处理提醒、目标还是记忆。'
        kinds = kinds or list(prior['groups'])
        if not set(kinds) <= set(prior['groups']):
            return '上次清单没有这类记录，请先查看对应清单。'
    if not kinds:
        return None
    if not page and not follow:
        if not manage and not lookup and not REMAINING.search(text):
            return None
        if CREATE.search(text) and not (lookup or manage or DELETE.search(text) or CANCEL.search(text)):
            return None
        if RECENT.search(text) and not lookup and not manage:
            return None
    if not allow_write and mutation and not lookup:
        return '没有更改任何记录。可以先查看清单，再明确指定要做的操作。' if manage or follow or REMAINING.search(text) else None
    zone = timezone_for(config['timezone'])
    groups = {}
    write = mutation and allow_write and not page
    ended = prior['ended'] if follow else bool(ENDED.search(text))
    if write and re.search('除了|除外|保留|不包括|排除|不要|别删|不删|只删|其中|不动|先不|不合并|别合并', text):
        return '没有更改任何记录。请先查看清单，再用序号选出需要处理的项目。'
    for kind in kinds:
        rows = catalog(agent.g, kind, ended)
        if follow:
            rows = selected_rows(rows, prior, kind, text)
        scope = scope_text(job['input'], kind)
        if len(kinds) > 1:
            scope = re.sub(r'提醒|目标|记忆|和|及|、|与', '', scope)
        elif manage:
            scope = scope.strip('、')
        if not page and scope and not (follow and '第' in text):
            if CAMPUS.search(scope) and kind == 'reminder':
                if group_scope(job['input'], kind) and write:
                    return None
                ids = set(created_ids(agent.g, job, kind, True, True))
                rows = [row for row in rows if row['id'] in ids]
                scope = CAMPUS.sub('', scope)
            if scope:
                if not (lookup or manage or follow or REMAINING.search(text)):
                    return None
                if not (lookup or manage or follow) and (LIST.search(text) or COUNT.search(text)):
                    return None
                matches = [row for row in rows if scope.casefold() in ' '.join(
                    str(row.get(key, '')) for key in ('title', 'instruction', 'body', 'next_step')).casefold()]
                if not matches:
                    if not manage and not lookup and not follow and not re.search('剩下|剩余|已有|现有', text):
                        return None
                    return f'没有找到匹配「{scope}」的{KIND_LABELS[kind]}。未执行变更，可先查看完整清单。'
                rows = matches
        groups[kind] = filter_rows(kind, rows, directive, zone, agent.g.clock())
    if not write:
        start = max(0, prior['start'] + (-PAGE_SIZE if '上一页' in text else PAGE_SIZE)) if page else 0
        if start and not any(len(rows) > start for rows in groups.values()):
            return '已到清单末尾。'
        return show_inventory(agent.g, job, groups, zone, start)
    requests, notes = [], []
    for kind, rows in groups.items():
        if not follow and re.fullmatch(
                rf'(?:请|帮我|你|自行|自己|自动|麻烦)*清理(?:一下)?(?:我的)?{KIND_LABELS[kind]}[ 。！!]*', text):
            if kind == 'reminder':
                history = catalog(agent.g, kind, ended=True)
                if history:
                    requests.append((kind, 'hide', [{'id': row['id']} for row in history]))
                    notes.append(f'拟移出 {len(history)} 条已结束提醒')
            else:
                retired = 'completed' if kind == 'goal' else 'disabled'
                old = [row for row in rows if state(kind, row) == retired]
                if old:
                    requests.append((kind, 'delete', [{'id': row['id']} for row in old]))
                    notes.append(f'拟移除 {len(old)} 项' + ('已完成目标' if kind == 'goal' else '已停用记忆'))
                    rows = [row for row in rows if state(kind, row) != retired]
        if kind == 'reminder' and ended:
            if not (DELETE.search(text) or '清理' in text):
                return '已结束的提醒只能移出列表，历史仍会保留。'
            operation, items = 'hide', [{'id': row['id']} for row in rows]
        else:
            operation, items = inventory_operation(text, kind, rows, follow)
        if not operation and NEW_VALUE.search(text):
            changes, = await extract_items(agent, job, config, kind, 'update', True)
            operation, items = 'update', [{'id': row['id'], **changes} for row in rows]
        if not operation:
            return None
        if operation == 'merge' and not items and re.search('相似|类似|相近|语义|自行|自己|自动|智能', text):
            items, note = await suggest_groups(agent, job, config, kind, rows)
            if note:
                notes.append(note)
        if items:
            requests.append((kind, operation, items))
        notes.append(f'{KIND_LABELS[kind]}：查到 {len(rows)} 项，' +
                     (f'可合并 {len(items)} 组' if operation == 'merge' else f'拟处理 {len(items)} 项'))
    if not requests:
        return '；'.join(notes) + '。没有需要变更的记录。\n\n' + show_inventory(agent.g, job, groups, zone)
    for kind, rows in groups.items():
        current = {row['id']: fingerprint(row) for row in catalog(agent.g, kind, ended)}
        if any(current.get(row['id']) != fingerprint(row) for row in rows):
            raise ValueError('清单在整理期间已变化，请重新查看。')
    actions = agent.g.propose_batches(job['id'], requests)
    return '；'.join(notes) + f'。已准备审批，共 {len(actions)} 张卡。请逐卡核对，批准后才执行。'


async def batch_reply(agent, job, config, text, pending):
    if job['kind'] != 'chat' or job['task_id'] or job['trigger_key'].startswith('idea-start:'):
        return None
    follow = pending and re.fullmatch(r'(?:全部|都|全都|一起)(?:取消|删除|改|修改|处理|执行|选中)?[了吧。！! ]*', text.strip())
    if follow:
        kind = pending['kind']
        operation = 'delete' if DELETE.search(text) else 'cancel' if pending['changes'].get('state') == 'cancelled' else 'update'
        if operation != 'update' and pending['changes'].get('state') != 'cancelled':
            return '上一轮是修改请求，请重新说明要删除的对象。'
    else:
        directive = re.split(r'[:：\n]|改为|改成|改到', text, 1)[0]
        count = next((match for match in COUNT.finditer(directive)
                      if re.match(r'\s*(?:普通|站内|校园|DDL|的|\s)*(?:目标|提醒|记忆|定时任务)', directive[match.end():], re.I)), None)
        if not (GROUP.search(directive) or (count and number(count[1]) > 1)
                or LIST.search(directive) and not re.search(r'下一步|正文|内容|描述', directive)
                or not UPDATE.search(directive) and re.search(r'、|[；;\n]', text)
                or (CAMPUS.search(text) and RECENT.search(text) and (DELETE.search(text) or CANCEL.search(text)))):
            return None
        kinds = [key for key, pattern in NOUN.items() if re.search(pattern, directive)]
        if not kinds:
            return None
        operation = next((op for op, pattern in [('delete', DELETE), ('cancel', CANCEL), ('update', UPDATE), ('create', CREATE)]
                          if pattern.search(directive)), None)
        if operation not in {'delete', 'cancel'} and NEW_VALUE.search(text):
            operation = 'update'
        if not operation or (operation == 'create' and 'reminder' in kinds and CAMPUS.search(text)):
            return None
        if len(kinds) != 1 or re.search('除了|除外|保留|不包括|排除|只删|其中', text):
            return '请按提醒、目标或记忆分别提出批量请求，并直接列出需要操作的项目。'
        kind = kinds[0]
    try:
        if follow:
            edits = pending['changes'] if operation == 'update' else {}
            items = [{'id': row['id'], **edits} for row in pending['candidates']]
        else:
            items = await plan_items(agent, job, config, kind, operation, text)
            if count and number(count[1]) != len(items):
                raise ValueError(f'当前匹配 {len(items)} 项，与指定数量不同，请核对范围。')
        actions = agent.g.propose_batches(job['id'], [(kind, operation, items)])
    except (ValueError, OverflowError) as error:
        return f'整批未执行。{error}'
    return '已准备审批：' + '、'.join(action['title'] for action in actions) + '。请逐卡核对，批准后才执行。'
