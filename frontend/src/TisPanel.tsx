import { useEffect, useRef, useState } from 'react'
import { ExternalLink, RefreshCw } from 'lucide-react'
import { api } from './data'
import type { CampusMonitor } from './data'
import s from './App.module.css'
import t from './TisPanel.module.css'

type Area = 'timetable' | 'exams' | 'grades' | 'courses'
type Term = { id: string; year: string; term: string; label: string }
type Segment = { weeks: number[]; week_label: string; location: string; teachers: string; raw_text: string }
type Entry = {
  id: string; course: string; course_code: string; semester: string; url: string; source: string; fetched_at: number; updated_at: number;
  weekday?: number; period_start?: number; period_end?: number; starts_at?: string | number | null; ends_at?: string | number | null;
  segments?: Segment[]; weeks?: number[]; location?: string; building?: string; teachers?: string; time_label?: string; seat?: string;
  exam_type?: string; status?: string; remark?: string; grade?: string; final_grade?: string; converted_grade?: string; final_converted_grade?: string;
  credits?: string; hours?: string; assessment?: string; course_type?: string; attempt?: string; section?: string; schedule_text?: string;
  campus?: string; language?: string; grading?: string; selected_at?: string; parse_warnings?: string[];
}
type AreaData = { status: string; error: string; checked_at: number | null; synced_at: number | null; count: number; raw_count: number; items: Entry[]; stale: boolean; url: string }
export type TisData = { source: string; semester: Term; terms: Term[]; current_semester: string; status: string; error: string; areas: Record<Area, AreaData>; permissions: Record<Area, boolean>; changes?: Record<string, { added: number; changed: number; removed: number }> }
const names: Record<Area, string> = { timetable: '课表', exams: '考试安排', grades: '成绩', courses: '已选课程' }
const statuses: Record<string, string> = { ok: '已同步', never: '尚未同步', failed: '同步失败', auth_required: '需要重新登录', partial: '部分同步成功', idle: '尚未同步', ready: '可同步' }
const date = (value?: number | null) => value ? new Date(value * 1000).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '暂无'

export function TisPanel({ loggedIn }: { loggedIn: boolean }) {
  const [data, setData] = useState<TisData | null>(null)
  const [semester, setSemester] = useState('current')
  const [area, setArea] = useState<Area>('timetable')
  const [week, setWeek] = useState(0)
  const [showGrades, setShowGrades] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [monitor, setMonitor] = useState<(CampusMonitor & { semester?: string }) | null>(null)
  const [interval, setIntervalSeconds] = useState(3600)
  const [monitorTerm, setMonitorTerm] = useState('current')
  const [limit, setLimit] = useState(8)
  const revision = useRef(0)

  async function read(selected = semester, refresh = false) {
    const current = ++revision.current
    setBusy(true)
    setError('')
    try {
      const next = await api<TisData>(`/campus/tis?semester=${encodeURIComponent(selected)}&refresh=${refresh}`)
      if (revision.current !== current) return
      setData(next)
      setError(next.error)
    } catch (reason) {
      if (revision.current === current) setError(reason instanceof Error ? reason.message : 'TIS 读取失败')
    } finally { if (revision.current === current) setBusy(false) }
  }

  useEffect(() => {
    if (loggedIn) void read()
    void api<CampusMonitor & { semester?: string }>('/campus/tis/monitor').then(value => {
      setMonitor(value); setIntervalSeconds(value.interval_seconds); setMonitorTerm(value.semester || 'current')
    }).catch(reason => setError(reason instanceof Error ? reason.message : 'TIS 提醒状态读取失败'))
    return () => { revision.current += 1 }
  }, [loggedIn])

  async function configure() {
    setBusy(true)
    try {
      setMonitor(await api<CampusMonitor & { semester?: string }>('/campus/tis/monitor', 'PUT', { enabled: !monitor?.enabled, interval_seconds: interval, semester: monitorTerm }))
      setError('')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'TIS 提醒设置失败') }
    finally { setBusy(false) }
  }

  function selectTerm(value: string) {
    setSemester(value); setData(null); setWeek(0); setLimit(8); setShowGrades(false)
    void read(value)
  }

  const current = data?.areas[area]
  const rows = (current?.items || []).filter(item => area !== 'timetable' || !week || item.weeks?.includes(week))
  const syncChanges = data?.changes ? Object.values(data.changes).reduce((sum, c) => sum + c.added + c.changed + c.removed, 0) : null

  function renderItem(item: Entry) {
    return <article key={item.id} className={t.entry}>
      <div className={t.title}><h4>{item.course || '课程名称未提供'}</h4>{item.course_code && <span>{item.course_code}{item.section ? ` / ${item.section}` : ''}</span>}</div>
      {area === 'timetable' && <>
        <p className={t.strong}>周{'一二三四五六日'[(item.weekday || 1) - 1]} · 第 {item.period_start}-{item.period_end} 节{item.starts_at && item.ends_at ? ` · ${item.starts_at} 至 ${item.ends_at}` : ' · 具体时间未提供'}</p>
        {item.segments?.filter(segment => !week || segment.weeks.includes(week)).map((segment, index) => <div key={index} className={t.segment}>
          <p>{segment.week_label || '周次待确认'} · {segment.location || '地点待确认'}</p><p>{segment.teachers || '教师未提供'}</p>
          <details><summary>原始排课文字</summary><p className={t.pre}>{segment.raw_text}</p></details>
        </div>)}
        {item.parse_warnings?.map(warning => <p key={warning} role="status">{warning}</p>)}
      </>}
      {area === 'exams' && <>
        <p className={t.strong}>{item.time_label || '考试时间尚未提供'}</p>
        <p>{item.building} {item.location || '考场待确认'}{item.seat ? ` · 座位 ${item.seat}` : ''}</p>
        <p>{item.exam_type} · {item.status}{item.remark ? ` · ${item.remark}` : ''}</p>
      </>}
      {area === 'grades' && <>
        <p className={t.strong}>显示成绩：{item.grade || '未公布'} · 最终成绩：{item.final_grade || '未提供'}</p>
        <p>{item.status} · 学分 {item.credits || '未提供'}{item.attempt ? ` · ${item.attempt}` : ''}</p>
        <p>{item.assessment} · {item.course_type}{item.hours ? ` · ${item.hours} 学时` : ''}</p>
        {(item.converted_grade || item.final_converted_grade) && <p>等级折算成绩：{item.converted_grade || '未提供'} · 最终折算：{item.final_converted_grade || '未提供'}</p>}
      </>}
      {area === 'courses' && <>
        <p className={t.strong}>{item.status} · {item.credits || '未提供'} 学分</p><p>{item.teachers || '教师未提供'}</p>
        <p className={t.pre}>{item.schedule_text || 'TIS 未提供排课详情'}</p>
        <p>{[item.campus, item.course_type, item.language, item.grading].filter(Boolean).join(' · ')}</p>
        {item.selected_at && <p>选课时间：{item.selected_at}</p>}
      </>}
      <p className={t.meta}>内容更新：{date(item.updated_at)} · <a href={item.url} target="_blank" rel="noopener noreferrer">{item.source} 原页面</a></p>
    </article>
  }

  return <section className={`${s.campusSection} ${t.panel}`} aria-label="TIS 教务信息">
    <div className={s.campusSectionHead}><div><span className={s.campusEyebrow}>TIS</span><h3>教务信息</h3></div><span role="status">{busy ? '正在读取 TIS…' : statuses[data?.status || 'idle'] || data?.status}</span></div>
    <div className={s.rowActions}>
      <select aria-label="TIS 学期" value={semester} disabled={busy || !loggedIn} onChange={event => selectTerm(event.target.value)}>
        <option value="current">当前学期{data ? `（${data.terms.find(term => term.id === data.current_semester)?.label || data.current_semester}）` : ''}</option>
        {data?.terms.map(term => <option key={term.id} value={term.id}>{term.label}</option>)}
      </select>
      <button className={s.secondary} disabled={busy || !loggedIn} onClick={() => void read(semester, true)}><RefreshCw size={16} />同步 TIS</button>
      <a className={s.secondary} href="https://tis.sustech.edu.cn/authentication/main" target="_blank" rel="noopener noreferrer"><ExternalLink size={16} />打开 TIS</a>
    </div>
    {error && <p role="alert" className={s.failureText}>{error}</p>}
    {data?.status === 'auth_required' && <p role="status">TIS 登录已过期，下方保留上次同步内容，请在页面顶部重新登录 CAS。</p>}
    {syncChanges !== null && <p className={s.subtle}>本次同步识别 {syncChanges} 项新增、变更或移除；首次同步用于建立本地数据。</p>}
    <div className={t.statusGrid}>{data && (Object.keys(names) as Area[]).map(key => <div key={key}><strong>{names[key]}</strong><span>{statuses[data.areas[key].status] || data.areas[key].status} · {data.areas[key].count} 项</span><small>上次成功：{date(data.areas[key].synced_at)}</small></div>)}</div>
    <div className={t.tabs} role="tablist" aria-label="TIS 数据类别">{(Object.keys(names) as Area[]).map(key => <button key={key} role="tab" aria-selected={area === key} onClick={() => { setArea(key); setLimit(8) }}>{names[key]}</button>)}</div>
    {area === 'timetable' && <label className={t.filter}>教学周 <select aria-label="TIS 教学周" value={week} onChange={event => setWeek(Number(event.target.value))}>
      <option value={0}>全部周次</option>{Array.from({ length: 30 }, (_, index) => index + 1).map(n => <option key={n} value={n}>第 {n} 周</option>)}
    </select></label>}
    {current?.error && <p role="alert" className={s.failureText}>{current.error}</p>}
    {current?.stale && <p role="status">当前显示上次同步数据，最近成功读取：{date(current.synced_at)}。</p>}
    {current && <p className={s.subtle}>{data?.semester.label} · {current.count} 项{area === 'timetable' ? `（合并前 ${current.raw_count} 段排课，保留各段周次和地点）` : ''} · 最近检查：{date(current.checked_at)}</p>}
    {area === 'grades' && !showGrades ? <button className={s.secondary} onClick={() => setShowGrades(true)}>显示成绩</button> : <div role="tabpanel" aria-label={names[area]}>
      {rows.slice(0, limit).map(renderItem)}
      {!rows.length && <p className={s.empty}>{current?.status === 'never' || !current ? '尚未读取，请点击“同步 TIS”。' : current?.status !== 'ok' ? '本次读取未成功，尚无可展示的缓存。' : area === 'exams' ? 'TIS 当前查询未返回考试安排，请留意原平台后续发布。' : week && area === 'timetable' ? '该教学周没有已解析的排课。' : '该学期的此项查询未返回记录。'}</p>}
      {rows.length > limit && <button className={s.secondary} onClick={() => setLimit(value => value + 20)}>显示更多（{limit} / {rows.length}）</button>}
      {area === 'grades' && <button className={s.textButton} onClick={() => setShowGrades(false)}>隐藏成绩</button>}
    </div>}
    <div className={t.monitor}>
      <h4>TIS 变更提醒 · {monitor?.enabled ? '已启用' : '未启用'}</h4>
      <p className={s.subtle}>启用后，Navi 运行时检查课表、考试、成绩发布状态和已选课程变化。首次建立基线，有变化才发站内提醒，通知不含成绩数值。</p>
      <div className={s.rowActions}>
        <select aria-label="TIS 提醒学期" value={monitorTerm} disabled={busy || monitor?.enabled} onChange={event => setMonitorTerm(event.target.value)}>
          <option value="current">跟随当前学期</option>{data?.terms.map(term => <option key={term.id} value={term.id}>{term.label}</option>)}
        </select>
        <select aria-label="TIS 检查周期" value={interval} disabled={busy || monitor?.enabled} onChange={event => setIntervalSeconds(Number(event.target.value))}>
          {[...new Set([1800, 3600, 21600, interval])].sort((a, b) => a - b).map(seconds => <option key={seconds} value={seconds}>每 {seconds / 60} 分钟</option>)}
        </select>
        <button className={s.secondary} disabled={busy || (!monitor?.enabled && (!data || !loggedIn || data.status === 'auth_required'))} onClick={() => void configure()}>{monitor?.enabled ? '暂停 TIS 变更提醒' : '启用 TIS 变更提醒'}</button>
      </div>
      {monitor?.error && <p role="alert" className={s.failureText}>{monitor.error}</p>}
      <p className={s.subtle}>上次完整检查：{date(monitor?.last_success)}</p>
    </div>
  </section>
}
