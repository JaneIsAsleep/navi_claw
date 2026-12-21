import json

from .item_edits import (
    ENDED_REMINDERS, KIND_LABELS, PAGE_SIZE, apply_item_edit, current_item, prepare_item_edit,
    snapshot, validate_changes,
)
from .reminder_time import reminder_timing, timezone_for
from .storage import packed


OPERATIONS = {'create': '创建', 'update': '修改', 'delete': '删除', 'cancel': '取消', 'merge': '合并', 'hide': '移出列表'}


def merge_scope(kind, record):
    if kind == 'reminder':
        return tuple(record.get(field) for field in
                     ('state', 'kind', 'session_id', 'goal_id', 'next_due', 'interval_seconds', 'calendar_timezone'))
    if kind == 'memory':
        return (record.get('enabled', True),)
    return (record.get('state', 'active'),)


def prepare_merge(gateway, conn, job, kind, groups):
    entries, seen = [], set()
    timezone = json.loads(job['config'])['timezone']
    for index, group in enumerate(groups, 1):
        rewrite = {}
        if isinstance(group, dict):
            rewrite = group['changes']
            group = group['ids']
        if len(group) < 2 or len(set(group)) != len(group) or seen.intersection(group):
            raise ValueError('合并需要不同的记录，每项只能参加一组。')
        seen.update(group)
        records = [current_item(gateway, kind, identity, conn=conn) for identity in group]
        if len({merge_scope(kind, current) for _, current in records}) != 1:
            raise ValueError('状态、提醒时间、周期或归属不同，不能合并。')
        if kind == 'reminder' and records[0][1]['kind'] not in {'once', 'recurring'}:
            raise ValueError('自动检查任务不能合并。')
        fields = {'reminder': ('instruction',), 'goal': ('body', 'next_step'), 'memory': ('body',)}[kind]
        merged = {}
        for field in fields:
            parts = []
            for _, current in records:
                content = current.get(field, '')
                if content and content not in parts:
                    parts.append(content)
            merged[field] = '\n'.join(parts)
        if rewrite:
            if set(rewrite) - {'title', *fields} or any(not isinstance(value, str) or not value.strip() for value in rewrite.values()):
                raise ValueError('合并只能整理非空标题和文字内容。')
            merged.update(rewrite)
        for position, (row, current) in enumerate(records):
            before = {field: current.get(field, '') for field in fields}
            if 'title' in rewrite:
                before['title'] = current['title']
            if kind == 'reminder':
                before.update(next_due=current['next_due'], interval_seconds=current['interval_seconds'])
            if kind == 'memory':
                before['enabled'] = current['enabled']
            else:
                before['state'] = current['state']
            if position == 0:
                changes = {field: value for field, value in merged.items() if value != before[field]}
                if changes:
                    validate_changes(kind, changes)
            else:
                changes = {} if kind == 'memory' else {'state': 'cancelled'}
            expected, linked = snapshot(gateway, kind, row, changes, conn)
            if linked:
                raise ValueError('被合并的目标有关联提醒，请先处理关联提醒或将该目标排在第一位。')
            entries.append({'target': row['id'], 'title': current['title'], 'object_kind': kind,
                            'before': before, 'changes': changes, 'expected': expected, 'linked_reminders': linked,
                            'timezone': timezone, 'group': index, 'keep': position == 0})
    return f'合并 {len(entries)} 项{KIND_LABELS[kind]}为 {len(groups)} 项', {
        'object_kind': 'batch', 'kind': kind, 'operation': 'merge', 'items': entries}


def prepare_creation(kind, values, anchor, timezone):
    fields = dict(values)
    if not fields.get('title'):
        raise ValueError('每条新记录都需要标题。')
    validate_changes(kind, fields, conversational=True)
    if 'state' in fields:
        raise ValueError('新建记录不能指定结束或暂停状态。')
    if kind == 'reminder':
        when = fields.pop('when', '')
        timing = reminder_timing(when, anchor, timezone_for(timezone))
        if not timing:
            raise ValueError('请为每条提醒指定明确的时间。')
        fields.update(timing)
        fields.setdefault('instruction', fields['title'])
    elif kind == 'memory':
        fields.setdefault('enabled', True)
    else:
        fields['state'] = 'active'
    return fields


def prepare_batch(gateway, conn, job, kind, operation, items):
    if kind not in KIND_LABELS or operation not in OPERATIONS or (kind == 'memory' and operation == 'cancel'):
        raise ValueError('不支持这类批量操作。')
    if not isinstance(items, list) or not 1 <= len(items) <= PAGE_SIZE:
        raise ValueError(f'每批需要 1 至 {PAGE_SIZE} 项，请缩小范围。')
    if operation == 'merge':
        return prepare_merge(gateway, conn, job, kind, items)
    timezone = json.loads(job['config'])['timezone']
    entries, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('批量项目格式无效。')
        if operation == 'hide':
            key = item.get('id')
            row = gateway.db.one(ENDED_REMINDERS + ' AND s.id=?', (key,), conn=conn)
            if kind != 'reminder' or not row:
                raise ValueError('只能移出已结束的普通提醒。')
            entry = {'target': key, 'title': row['title'], 'timezone': timezone, 'linked_reminders': [],
                     'expected': snapshot(gateway, kind, row, {}, conn)[0], 'changes': {},
                     'before': {field: row[field] for field in ('state', 'instruction', 'next_due')}}
        elif operation == 'create':
            changes = prepare_creation(kind, item, job['created'], timezone)
            if kind == 'reminder' and changes['next_due'] <= gateway.clock():
                raise ValueError('有提醒时间已过，请修改后重试。')
            key = json.dumps(changes, sort_keys=True)
            entry = {'title': changes['title'], 'before': {}, 'changes': changes,
                     'linked_reminders': [], 'timezone': timezone}
        else:
            changes = dict(item)
            key = changes.pop('id', None)
            if not isinstance(key, str) or not key:
                raise ValueError('缺少要操作的记录。')
            row, current = current_item(gateway, kind, key, conn=conn)
            if kind == 'reminder' and row['kind'] not in {'once', 'recurring'}:
                raise ValueError('请单独管理自动检查任务。')
            if operation in {'delete', 'cancel'}:
                if changes:
                    raise ValueError('删除和取消不能附带其他修改。')
                changes = {'state': 'cancelled'}
            elif changes.get('state') == 'cancelled':
                raise ValueError('取消记录请单独发起删除或取消操作。')
            if kind == 'memory' and operation == 'delete':
                entry = {'expected': snapshot(gateway, kind, row, {}, conn)[0],
                         'before': {'body': current.get('body', ''), 'enabled': current['enabled']},
                         'changes': {}, 'linked_reminders': [], 'timezone': timezone}
            else:
                _, body = prepare_item_edit(gateway, kind, key, changes, job['created'], timezone, conn)
                entry = json.loads(body)
                if kind == 'reminder':
                    entry['before'].update(next_due=current['next_due'], instruction=current['instruction'])
                else:
                    entry['before'].setdefault('body', current.get('body', ''))
            entry.update(title=current['title'], target=key)
        if key in seen:
            raise ValueError('有重复项目，请合并后重试。')
        seen.add(key)
        entries.append(entry)
    title = f'批量{OPERATIONS[operation]} {len(entries)} 项{KIND_LABELS[kind]}'
    return title, {'object_kind': 'batch', 'kind': kind, 'operation': operation, 'items': entries}


def apply_batch(gateway, conn, payload, stop_ids):
    plan = json.loads(payload['body'])
    kind, operation = plan['kind'], plan['operation']
    job = gateway.require('jobs', payload['job_id'], conn=conn)
    if job['status'] != 'succeeded' or not job['session_id']:
        raise ValueError('原对话请求已失效，请重新发起批量操作。')
    affected = []
    for entry in plan['items']:
        if operation == 'create':
            values = entry['changes']
            if kind == 'reminder':
                if values['next_due'] <= gateway.clock():
                    raise ValueError('批准的提醒时间已经过去。')
                created = gateway.schedule({**values, 'session_id': job['session_id'],
                                            'kind': 'recurring' if 'interval_seconds' in values else 'once'}, conn=conn)
            else:
                created = gateway.record(kind, {**values, 'source_job_id': job['id']}, conn=conn)
            affected.append(created['id'])
            continue
        target = entry['target']
        if operation == 'hide':
            row = gateway.db.one(ENDED_REMINDERS + ' AND s.id=?', (target,), conn=conn)
            if not row or snapshot(gateway, kind, row, {}, conn)[0] != entry['expected']:
                raise ValueError('已结束的提醒在审批期间发生变化。')
            gateway.edit_schedule(target, {'operation': 'remove_from_list'}, conn=conn)
            affected.append(target)
            continue
        remove = operation == 'delete' or (operation == 'merge' and not entry['keep'])
        if operation == 'merge' and entry['keep'] and not entry['changes']:
            row, _ = current_item(gateway, kind, target, conn=conn)
            if snapshot(gateway, kind, row, {}, conn)[0] != entry['expected']:
                raise ValueError('要保留的记录已变化，请重新整理。')
        elif kind == 'memory' and remove:
            row, _ = current_item(gateway, kind, target, conn=conn)
            if snapshot(gateway, kind, row, {}, conn)[0] != entry['expected']:
                raise ValueError('原记忆在审批期间已变化。')
            gateway.delete_record(target, conn=conn)
        else:
            apply_item_edit(gateway, conn, target, packed(entry), stop_ids)
            if kind == 'reminder' and remove:
                gateway.edit_schedule(target, {'operation': 'remove_from_list'}, conn=conn)
        affected.append(target)
    gateway.db.event('batch.applied', {'action_id': payload['id'], 'operation': operation, 'kind': kind,
                                       'ids': affected}, job['id'], gateway.clock(), conn=conn)
