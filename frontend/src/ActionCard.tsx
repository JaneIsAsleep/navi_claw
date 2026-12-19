import { useRef } from 'react'
import { Check } from 'lucide-react'
import { type Action, labels, time } from './data'
import { Markdown } from './Markdown'
import s from './App.module.css'

type EditValue = string | number | boolean | null
type ItemEdit = {
  before: Record<string, EditValue>
  changes: Record<string, EditValue>
  timezone: string
  linked_reminders: { id: string; title: string }[]
}
type Batch = {
  object_kind: 'batch'
  kind: 'reminder' | 'goal' | 'memory'
  operation: 'create' | 'update' | 'delete' | 'cancel' | 'merge' | 'hide'
  items: (ItemEdit & { title: string; target?: string; group?: number; keep?: boolean })[]
}
const fields: Record<string, string> = { title: '标题', body: '内容', instruction: '提醒内容', next_step: '下一步', next_due: '下次提醒时间', state: '状态', enabled: '是否启用', interval_seconds: '间隔（秒）', calendar_timezone: '重复时区' }

function editValue(field: string, value: EditValue, timezone: string) {
  if (value == null || value === '') return '未填写'
  if (typeof value === 'boolean') return value ? '启用' : '停用'
  if (field === 'next_due' && typeof value === 'number') {
    return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium', timeZone: timezone }).format(value * 1000) + `（${timezone}）`
  }
  return field === 'state' ? labels[value] || value : value
}

function Changes({ entry }: { entry: ItemEdit }) {
  return <>
    <dl className={s.editChanges}>{Object.keys({ ...entry.before, ...entry.changes }).map(field => <div key={field}>
      <dt>{fields[field] || field}</dt>
      {field in entry.before && <dd><span>{field in entry.changes ? '修改前' : '当前'}</span>{editValue(field, entry.before[field], entry.timezone)}</dd>}
      {field in entry.changes && <dd><span>{field in entry.before ? '修改后' : '新值'}</span>{editValue(field, entry.changes[field], entry.timezone)}</dd>}
    </div>)}</dl>
    {!!entry.linked_reminders.length && <p>同时结束关联提醒 {entry.linked_reminders.map(reminder => reminder.title).join('、')}</p>}
  </>
}

function BatchDetails({ batch }: { batch: Batch }) {
  const removal = { memory: '永久删除下列记忆。', goal: '取消下列目标并结束关联提醒。', reminder: '取消并从提醒列表移除，保留历史。' }
  return <>
    <p>整批批准或拒绝，任一项失效则整批不执行。{batch.operation === 'delete' && removal[batch.kind]}
      {batch.operation === 'hide' && '只移出已结束的提醒，保留历史。'}
      {batch.operation === 'merge' && '每组仅保留标注的记录。其余记录：' + removal[batch.kind]}</p>
    {batch.items.map((entry, index) => <section key={entry.target ?? index}>
      <strong>{entry.group ? `第 ${entry.group} 组 · ${entry.keep ? '保留' : '移除'}：` : `${index + 1}. `}{entry.title}</strong>
      {entry.target && <p className={s.editTarget}>记录 ID <code>{entry.target}</code></p>}
      <Changes entry={entry} />
    </section>)}
  </>
}

export function ActionCard({ row, working, decide, edit, openSource, history, dismiss }: { row: Action; working: boolean; decide: (row: Action, decision: string) => void; edit: (row: Action) => void; openSource: (id: string) => void; history: (path: string) => void; dismiss?: (row: Action) => void }) {
  const container = useRef<HTMLElement>(null)
  const itemEdit = row.kind === 'item_edit' ? JSON.parse(row.body) as ItemEdit | Batch : null
  const status = itemEdit && row.status === 'delivered' ? '已执行' : itemEdit && row.status === 'pending' ? '待审批' : labels[row.status]
  function decision(value: string) { container.current?.focus(); decide(row, value) }
  return <article ref={container} tabIndex={-1} className={s.actionCard} aria-label={'审核请求 ' + row.title}>
    <div className={s.actionHeading}><h3>{row.title}</h3><span className={s.badge}>{row.delivery_state === 'uncertain' ? labels.uncertain : status}</span></div>
    {itemEdit && 'items' in itemEdit ? <BatchDetails batch={itemEdit} /> : itemEdit ? <>
      <p className={s.editTarget}>记录 ID <code>{row.target}</code></p>
      <Changes entry={itemEdit} />
    </> : <>
      <p>{row.kind === 'export' ? '写入本机成果文件：' + row.target : row.source_session_id ? '站内提醒，正常发回创建对话；封存期间转发主对话并标明来源。' : '站内提醒，暂无关联对话，保留在提醒历史。'}</p>
      <Markdown>{row.body}</Markdown>
    </>}
    <div className={s.meta}><span>版本 {row.version} · {time(row.created)}</span><span>{row.basis || '等待你决定'}</span></div>
    {row.delivery_error && <p className={s.failureText}>{row.delivery_error}</p>}
    {row.source_title ? <button className={s.textButton} onClick={() => openSource(row.source_session_id!)}>原提案：{row.source_title}{row.source_state === 'archived' ? '（已封存）' : ''}</button> : <p className={s.subtle}>暂无关联对话</p>}
    <button className={s.textButton} onClick={() => history('/actions/' + row.id + '/history')}>版本与执行记录</button>
    {dismiss && (
      <button type="button" className={s.secondary} disabled={working} title={row.status === 'pending' ? '收起卡片，提案仍可在审核请求中处理' : '从对话中收起'} onClick={() => dismiss(row)}>收到</button>
    )}
    {row.status === 'pending' && <div className={s.approvalButtons}>
      <button className={s.primary} disabled={working} onClick={() => decision('approve')}><Check size={16} />批准执行</button>
      <button className={s.secondary} disabled={working} onClick={() => decision('reject')}>拒绝</button>
      {!itemEdit && <button className={s.textButton} disabled={working} onClick={() => edit(row)}>编辑后重新审批</button>}
    </div>}
  </article>
}
