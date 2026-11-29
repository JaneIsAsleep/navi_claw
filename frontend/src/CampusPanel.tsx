import { useEffect, useRef, useState } from 'react'
import { Bell, CalendarClock, ExternalLink, FileText, LogIn, LogOut, RefreshCw } from 'lucide-react'
import { api } from './data'
import type { CampusBrowserLogin, CampusDashboard, CampusDashboardItem, CampusDeadline, CampusMonitor, CampusStatus } from './data'
import s from './App.module.css'
import { TisPanel } from './TisPanel'


function dueDistance(timestamp: number, precision?: string) {
  if (precision !== 'date' && timestamp * 1000 < Date.now()) return '已截止'
  const day = (value: number) => new Date(value).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
  const start = Date.parse(day(Date.now()))
  const target = Date.parse(day(timestamp * 1000))
  const days = Math.round((target - start) / 86400000)
  if (days < 0) return '已过期'
  if (days === 0) return '今天'
  if (days === 1) return '明天'
  return `${days} 天后`
}

function deadlineDate(timestamp: number) {
  const parts = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric' }).formatToParts(timestamp * 1000)
  return { month: `${parts.find(part => part.type === 'month')?.value}月`, day: parts.find(part => part.type === 'day')?.value }
}


export function CampusPanel() {
  const [status, setStatus] = useState<CampusStatus | null>(null)
  const [dashboard, setDashboard] = useState<CampusDashboard | null>(null)
  const [browserLogin, setBrowserLogin] = useState<CampusBrowserLogin>({ status: 'idle', error: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [monitor, setMonitor] = useState<CampusMonitor | null>(null)
  const [interval, setIntervalSeconds] = useState(3600)
  const [messageLimit, setMessageLimit] = useState(6)
  const [deadlineLimit, setDeadlineLimit] = useState(8)
  const revision = useRef(0)

  async function refreshStatus() {
    const current = await api<CampusStatus>('/campus/status')
    setStatus(current)
    return current
  }

  async function refreshDashboard(refresh = false) {
    const currentRevision = revision.current
    setBusy(true)
    setError('')
    try {
      const next = await api<CampusDashboard>(`/campus/dashboard?refresh=${refresh}`)
      if (currentRevision !== revision.current) return
      setDashboard(next)
      setError(next.refresh_error || '')
      if (!next.logged_in) await refreshStatus()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '校园信息读取失败')
      const current = await refreshStatus().catch(() => null)
      if (current && !current.logged_in) setStatus(current)
    } finally {
      setBusy(false)
    }
  }

  async function revalidateDashboard() {
    await refreshDashboard()
    await refreshMonitor().catch(() => undefined)
  }

  async function refreshMonitor() {
    const next = await api<CampusMonitor>('/campus/monitor')
    setMonitor(next)
    setIntervalSeconds(next.interval_seconds)
  }

  async function configureMonitor() {
    setBusy(true)
    try {
      setMonitor(await api<CampusMonitor>('/campus/monitor', 'PUT', { enabled: !monitor?.enabled, interval_seconds: interval }))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '自动检查设置失败')
    } finally { setBusy(false) }
  }

  useEffect(() => {
    void refreshStatus()
      .then(current => current.logged_in ? refreshDashboard() : undefined)
      .catch(reason => setError(reason instanceof Error ? reason.message : '校园平台状态读取失败'))
    void refreshMonitor().catch(reason => setError(reason instanceof Error ? reason.message : '自动检查状态读取失败'))
  }, [])

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible' && status?.logged_in) void revalidateDashboard()
    }, 5 * 60 * 1000)
    return () => window.clearInterval(timer)
  }, [status?.logged_in])

  useEffect(() => {
    if (!dashboard?.stale) return
    let attempts = 0
    const timer = window.setInterval(() => {
      attempts += 1
      void revalidateDashboard()
      if (attempts >= 8) window.clearInterval(timer)
    }, 5000)
    return () => window.clearInterval(timer)
  }, [dashboard?.stale, dashboard?.cached_at])

  useEffect(() => {
    if (browserLogin.status !== 'waiting') return
    let cancelled = false
    const timer = window.setInterval(() => {
      void api<CampusBrowserLogin>('/campus/browser-login/status')
        .then(async current => {
          if (cancelled) return
          setBrowserLogin(current)
          if (current.status === 'succeeded') {
            const next = await refreshStatus()
            setStatus(next)
            if (next.logged_in) await refreshDashboard(true)
          }
          if (current.status === 'failed') setError(current.error || '浏览器登录失败')
        })
        .catch(reason => { if (!cancelled) setError(reason instanceof Error ? reason.message : '浏览器登录状态读取失败') })
    }, 1000)
    return () => { cancelled = true; window.clearInterval(timer) }
  }, [browserLogin.status])

  async function startBrowserLogin() {
    setBusy(true)
    setError('')
    try {
      setBrowserLogin(await api<CampusBrowserLogin>('/campus/browser-login', 'POST', {}))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '无法启动浏览器登录')
    } finally {
      setBusy(false)
    }
  }

  async function logout() {
    revision.current += 1
    setBusy(true)
    setError('')
    try {
      setStatus(await api<CampusStatus>('/campus/logout', 'POST', {}))
      setDashboard(null)
      setBrowserLogin({ status: 'idle', phase: '', error: '' })
      await refreshMonitor()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '退出失败，请重试')
    } finally {
      setBusy(false)
    }
  }

  function renderMessage(item: CampusDashboardItem) {
    return <article className={s.campusMessage} key={item.id}>
      <div className={s.campusMessageTop}>
        <time>{item.published_label}</time>
      </div>
      <h4>{item.title}</h4>
      {item.course && <p className={s.campusCourse}>{item.course}</p>}
      {item.summary && <p className={s.campusSummaryText}>{item.summary}</p>}
      {item.raw_summary && <details><summary>原文摘录</summary><p>{item.raw_summary}</p></details>}
      {item.url && <a href={item.url} target="_blank" rel="noopener noreferrer">查看公告原文</a>}
      {item.attachments.length > 0 && <details><summary>附件与相关链接（{item.attachments.length}）</summary>{item.attachments.map((link, index) => <p key={`${link.url}:${index}`}><a href={link.url} target="_blank" rel="noopener noreferrer">{link.title}</a></p>)}</details>}
    </article>
  }

  function renderDeadline(item: CampusDeadline) {
    const date = deadlineDate(item.due_at)
    return <article className={s.campusDeadline} key={item.id}>
      <div className={s.campusDeadlineDate}><span>{date.month}</span><strong>{date.day}</strong></div>
      <div className={s.campusDeadlineBody}>
        <span className={s.campusDue}>{dueDistance(item.due_at, item.time_precision)} · {item.due_label}</span>
        <h4>{item.title}</h4>
        <p className={s.campusCourse}>{item.course || item.source}</p>
        {item.summary && <p className={s.campusSummaryText}>{item.summary}</p>}
        {item.url && <a href={item.url} target="_blank" rel="noopener noreferrer">查看来源</a>}
      </div>
    </article>
  }

  const browserLoginMessage = ({
    opening: '正在打开独立浏览器登录窗口。',
    cas: '请在独立浏览器窗口中完成 CAS 登录和人机验证。',
    validating: '登录成功，正在验证校园会话。',
    blackboard: 'TIS 已登录，正在自动连接 Blackboard。',
  } as Record<string, string>)[browserLogin.phase || ''] || '等待浏览器登录完成。'

  if (!status) return <div>{error
    ? <><p role="alert" className={s.failureText}>{error}</p><button className={s.secondary} onClick={() => { setError(''); void refreshStatus().then(current => current.logged_in ? refreshDashboard() : undefined).catch(reason => setError(String(reason))) }}>重试连接</button></>
    : <p className={s.subtle}>正在读取校园平台状态。</p>}</div>

  if (!status.logged_in && !dashboard) {
    return <div className={s.settings}>
      <h2>CAS 登录</h2>
      <p className={s.subtle}>登录后只在本机保存平台会话，不保存 CAS 密码。校园看板会在本机整理 Blackboard 的通知、截止时间、作业和考试。</p>
      {status.browser_login_supported === false && <p role="status">{status.browser_login_error || '当前环境无法打开登录窗口。请在 Windows、macOS 或有图形桌面的 Linux 中运行 Navi。'}</p>}
      {error && <p role="alert" className={s.failureText}>{error}</p>}
      {browserLogin.status === 'waiting'
        ? <p role="status" className={s.subtle}>{browserLoginMessage} 成功后窗口会自动关闭。</p>
        : <button type="button" className={s.primary} disabled={busy || status.browser_login_supported === false} onClick={() => void startBrowserLogin()}><LogIn size={18} />使用独立浏览器登录</button>}
    </div>
  }

  return <div className={s.campusDashboard}>
    <header className={s.campusDashboardHeader}>
      <div>
        <span className={s.campusEyebrow}>BLACKBOARD · TIS</span>
        <h2>学习总览</h2>
        {dashboard?.brief && <p>{dashboard.brief}</p>}
      </div>
      <div className={s.rowActions}>
        {dashboard?.stale && <span className={s.badge}>{dashboard.refresh_error ? '缓存内容，更新失败' : '缓存内容，后台更新中'}</span>}
        <a className={s.secondary} href="https://bb.sustech.edu.cn/" target="_blank" rel="noopener noreferrer"><ExternalLink size={17} />打开 Blackboard</a>
        <button className={s.secondary} disabled={busy} onClick={() => void refreshDashboard(true)}><RefreshCw size={17} />刷新</button>
        <button className={s.textButton} disabled={busy} onClick={() => void logout()}><LogOut size={17} />退出 CAS</button>
      </div>
    </header>

    {error && <p role="alert" className={s.failureText}>{error}</p>}
    {!status.logged_in && <div role="status"><p>登录已过期，下方保留上次读取的内容。</p>{browserLogin.status === 'waiting'
      ? <p>{browserLoginMessage}</p>
      : <button className={s.primary} disabled={busy} onClick={() => void startBrowserLogin()}>重新登录 CAS</button>}</div>}
    {!dashboard && busy && <p role="status" className={s.subtle}>正在整理校园信息。</p>}

    <TisPanel key={revision.current} loggedIn={status.logged_in} />

    <section className={s.campusSection} aria-label="校园自动检查">
      <span className={s.campusEyebrow}>BLACKBOARD</span>
      <p className={s.subtle}>Blackboard 同步：{dashboard?.stale ? '当前为缓存，等待更新' : dashboard ? '已读取公告和截止事项' : '尚未成功读取'} · 上次成功：{dashboard?.cached_at ? new Date(dashboard.cached_at * 1000).toLocaleString('zh-CN') : '暂无'}</p>
      <div className={s.campusSectionHead}><h3>校园自动检查</h3><span>{monitor?.enabled ? '已启用' : '未启用'}</span></div>
      <p className={s.subtle}>Navi 运行时检查新公告、截止时间变化和临近截止事项；有变化时发送站内提醒。首次检查建立基线，不补发历史公告。</p>
      <div className={s.rowActions}>
        <select aria-label="校园检查周期" value={interval} disabled={monitor?.enabled || busy} onChange={event => setIntervalSeconds(Number(event.target.value))}>
          {[...new Set([1800, 3600, 21600, interval])].sort((a, b) => a - b).map(seconds => <option key={seconds} value={seconds}>每 {seconds / 60} 分钟</option>)}
        </select>
        <button className={s.secondary} disabled={busy || !status.logged_in} onClick={() => void configureMonitor()}>{monitor?.enabled ? '暂停自动检查' : '启用自动检查'}</button>
      </div>
      {monitor?.error && <p role="alert" className={s.failureText}>{monitor.error}</p>}
      {monitor?.last_success && <p className={s.subtle}>上次检查成功：{new Date(monitor.last_success * 1000).toLocaleString('zh-CN')}</p>}
    </section>

    {dashboard && <>
      <div className={s.campusStats}>
        <div className={s.campusStat}><Bell size={19} /><span>可读取公告</span><strong>{dashboard.summary.messages}</strong></div>
        <div className={s.campusStat}><CalendarClock size={19} /><span>临近截止</span><strong>{dashboard.summary.deadlines}</strong></div>
      </div>
      {dashboard.summary_status && ['unavailable', 'failed'].includes(dashboard.summary_status) && <p role="status" className={s.subtle}>智能摘要暂不可用，当前显示原文摘录和已识别的日期。</p>}
      {dashboard.summary_status === 'partial' && <p className={s.subtle}>已为 {dashboard.summarized_items} 个条目生成摘要，其余条目显示原文摘录。</p>}
      {dashboard.summary_model && <p className={s.subtle}>摘要模型：{dashboard.summary_model}。日期和来源保留校园原始记录。</p>}
      {dashboard.coverage && <p className={s.subtle}>已读取 {dashboard.coverage.announcements_read} 条公告、{dashboard.coverage.calendar_events_read} 条日历事件，日历范围为未来 {dashboard.coverage.calendar_days} 天。附件正文尚未解析。{dashboard.coverage.warnings.join('；')}</p>}

      <section className={s.campusSection}>
        <div className={s.campusSectionHead}>
          <div><span className={s.campusEyebrow}>UP NEXT</span><h3>临近截止</h3></div>
        </div>
        {dashboard.deadlines.length
          ? <div className={s.campusDeadlineList}>{dashboard.deadlines.slice(0, deadlineLimit).map(renderDeadline)}</div>
          : <p className={s.empty}>未来一段时间没有识别到截止事项。</p>}
        {dashboard.deadlines.length > deadlineLimit && <button className={s.secondary} onClick={() => setDeadlineLimit(value => value + 16)}>显示更多截止事项（已显示 {deadlineLimit} / {dashboard.deadlines.length}）</button>}
      </section>

      <section className={s.campusSection}>
        <div className={s.campusSectionHead}>
          <div><span className={s.campusEyebrow}>ANNOUNCEMENTS</span><h3>课程公告</h3></div>
          <span className={s.subtle}>来自 Blackboard 公告</span>
        </div>
        {dashboard.recent_messages.length
          ? <div className={s.campusMessageGrid}>{dashboard.recent_messages.slice(0, messageLimit).map(renderMessage)}</div>
          : <p className={s.empty}>近期没有新的课程公告。</p>}
        {dashboard.recent_messages.length > messageLimit && <button className={s.secondary} onClick={() => setMessageLimit(value => value + 12)}>显示更多公告（已显示 {messageLimit} / {dashboard.recent_messages.length}）</button>}
      </section>

      <p className={s.campusUpdated}><FileText size={14} />信息由 Blackboard 页面自动整理{dashboard.cached_at ? `，上次更新 ${new Date(dashboard.cached_at * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })}` : ''}，重要安排请打开原文核对。</p>
    </>}

  </div>
}
