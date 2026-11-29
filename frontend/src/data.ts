export type Reference = { id: string; kind: string; title: string; body: string; source_url?: string; source_ids?: string[] }
export type FeedImage = { asset_id: string; source_url: string; alt: string; width?: number; height?: number }
export type Payload = { title: string; body?: string; enabled?: boolean; state?: string; next_step?: string; source?: string; source_url?: string; checked_at?: number; source_time?: number; source_ids?: string[]; icon_key?: string; images?: FeedImage[]; sources?: { id: string; title: string; url: string; published_at?: string; source_time?: number; read_scope?: string; read_at?: number }[]; filename?: string; job_id?: string; source_job_id?: string; session_id?: string; goal_ids?: string[]; basis?: { memories?: Payload[]; goals?: Payload[] }; [key: string]: unknown }
export type Item = { id: string; kind: string; payload: Payload; created: number; updated: number; source_session?: Session }
export type Session = { id: string; title: string; summary?: string; display_abstract: string; goal_setup_json?: string; kind: string; state: string; created: number; updated: number; unread?: number; match_kind?: string; match_message_id?: string; match_excerpt?: string; web_search_enabled?: number }
export type Job = { id: string; session_id?: string; task_id?: string; kind: string; status: string; input: string; result: string; error: string; attempt: number; created: number }
export type Action = { id: string; job_id: string; kind: string; title: string; target: string; body: string; status: string; content_hash: string; basis: string; created: number; source_session_id?: string; source_title?: string; source_state?: string; version: number; delivery_state?: string; delivery_error?: string; acknowledged_at?: number | null; chat_dismissed_at?: number | null }
export type Schedule = { id: string; task_id: string; title: string; instruction: string; kind: string; state: string; interval_seconds: number | null; next_due: number; enabled: number; removed_from_reminders?: number; goal_id?: string; session_id?: string }
export type CheckItem = { id: string; title: string; body?: string; priority: number; done: boolean; due_at?: number | null; source_url?: string }
export type Protocol = 'messages' | 'chat_completions'
export type EndpointUrls = Record<Protocol, string>
export type EndpointProfile = { id: string; urls: EndpointUrls; name?: string; model?: string; protocol?: Protocol }
export type CampusServiceInfo = { id: 'tis' | 'bb'; name: string }
export type CampusStatus = { logged_in: boolean; browser_login_supported?: boolean; browser_login_error?: string; services: CampusServiceInfo[] }
export type CampusBrowserLogin = { status: 'idle' | 'waiting' | 'succeeded' | 'failed'; phase?: string; error: string; latest_access?: string }
export type CampusLink = { title: string; url: string }
export type CampusPage = { id?: 'tis' | 'bb'; service?: 'tis' | 'bb'; name?: string; title: string; url: string; text: string; text_length?: number; truncated?: boolean; links: CampusLink[] }
export type CampusOverview = { logged_in: boolean; fetched_at: number; services: CampusPage[]; errors?: { service: 'tis' | 'bb'; error: string }[] }
export type CampusDashboardItem = { id: string; title: string; course: string; course_id?: string; published_at: number | null; published_label: string; summary: string; raw_summary?: string; model_generated?: boolean; kind: 'notice' | 'assignment' | 'exam' | 'deadline'; url: string; attachments: CampusLink[] }
export type CampusDeadline = { id: string; title: string; course: string; course_id?: string; kind: 'notice' | 'assignment' | 'exam' | 'deadline'; due_at: number; due_date?: string; time_precision?: 'date' | 'minute'; due_label: string; url: string; source: string; summary?: string; raw_summary?: string }
export type CampusMonitor = { enabled: boolean; schedule_id?: string | null; interval_seconds: number; next_due?: number | null; last_checked?: number; last_success?: number; status: string; error: string }
export type CampusDashboard = { logged_in: boolean; generated_at: number; cached?: boolean; stale?: boolean; cached_at?: number; cache_expires_at?: number; refresh_scheduled?: boolean; refresh_error?: string; model_generated?: boolean; brief?: string; summary_status?: 'empty' | 'unavailable' | 'complete' | 'partial' | 'failed'; summarized_items?: number; summary_requested_items?: number; summary_model?: string; coverage?: { announcements_read: number; calendar_events_read: number; calendars_read: number; calendar_days: number; attachments_parsed: boolean; warnings: string[] }; summary: { courses: number; messages: number; deadlines: number }; recent_messages: CampusDashboardItem[]; deadlines: CampusDeadline[] }
export const searchProviders = { bocha: '博查 Bocha', brave: 'Brave Search', anysearch: 'AnySearch' }
export type SearchProvider = keyof typeof searchProviders
export const nativeSearchLabels = {
  untested: '未测试。开启对话联网时使用第三方搜索。',
  supported: '已验证原生搜索。开启对话联网时优先使用 DeepSeek。',
  unsupported: '当前连接明确拒绝原生搜索。开启对话联网时使用第三方搜索。',
  unverified: '未收到服务端搜索回执。开启对话联网时使用第三方搜索。',
  failed: '原生搜索测试失败，可重试。开启对话联网时使用第三方搜索。',
}
export type Config = { model: string; protocol: Protocol; endpoint_id: string; endpoint_profiles: EndpointProfile[]; official_endpoints: EndpointUrls; workflow: string; notification_policy: string; api_key_configured: boolean; native_search_check: keyof typeof nativeSearchLabels; web_search_enabled: boolean; web_search_provider: SearchProvider; web_search_keys_configured: Record<SearchProvider, boolean>; timezone: string; feed_brief: string; [key: string]: string | number | boolean | EndpointProfile[] | EndpointUrls | Record<SearchProvider, boolean> }
export type AutoContent = { latest: { id: string; status: string; error: string; error_code: string; next_run: number; recovery_count: number; updated: number; result: string } | null; last_success: number | null }
export type State = { auto_content: { feed: AutoContent; ideas: AutoContent; next_due: number; timezone: string }; sessions: Session[]; main_session_id: string; jobs: Job[]; records: Item[]; actions: Action[]; notifications: { id: string; title: string; body: string; unread: number; created: number }[]; schedules: Schedule[]; check_items: CheckItem[]; feed_brief: string; feed_catalog: { id: string; title: string; url: string; source_type?: 'builtin' | 'custom' }[]; settings: Config; usage: { requests: number; input_tokens: number; output_tokens: number; estimated: number; cost_configured: boolean; estimated_cost: number; currency: string } }
export type GoalCard = { type: 'goal_choices'; card_id: string; setup_version: number; question: string; choices: { id: string; label: string; value: string; operation: string }[]; selected?: string }
export type GoalSetup = { status?: string; category?: string; version?: number; active_card_id?: string; saved_goal_id?: string }
export type Message = { interaction?: GoalCard; id: string; role: string; content: string; job_id: string; created: number; references: Reference[]; outbox_id?: string; origin_session_id?: string; unread: number }
export type Detail = Item & { source_session?: Session; schedules: Schedule[]; artifacts: Item[]; timeline: { id: number; kind: string; created: number; data: Record<string, unknown> }[] }
export type Editor = { kind: 'memory' | 'goal' | 'task' | 'check' | 'action' | 'source' | 'session' | 'brief'; id?: string; values: Record<string, string> }
export type Tab = 'activity' | 'approvals' | 'reminders' | 'identity'
export const labels: Record<string, string> = { pending: '等待处理', running: '进行中', succeeded: '已生成', failed: '失败', cancelled: '已取消', timed_out: '已超时', approved: '已批准，等待执行', rejected: '已拒绝，未执行', delivered: '已投递', invalidated: '已失效，未执行', uncertain: '执行结果待核查', active: '进行中', paused: '已暂停', completed: '已完成', once: '单次提醒', recurring: '周期提醒', heartbeat: '自动检查', campus: 'Blackboard 自动检查', tis: 'TIS 变更提醒' }
export const terminal = (status: string) => ['succeeded', 'failed', 'cancelled', 'timed_out'].includes(status)
export const browserTimezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || undefined
export const time = (value: number, timeZone?: string) => new Date(value * 1000).toLocaleString('zh-CN', { timeZone, month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })
export const localDate = (value: number, timeZone?: string) => {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(value * 1000).map(({ type, value }) => [type, value]))
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`
}
export class APIError extends Error {
  constructor(message: string, public status: number) { super(message) }
}
export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch('/api' + path, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
  const text = await response.text()
  let value: { detail?: string } | T | null = null
  try {
    value = text ? JSON.parse(text) : null
  } catch {
    if (!response.ok) throw new APIError(text.trim().slice(0, 300) || `请求失败（HTTP ${response.status}）`, response.status)
    throw new APIError(`服务器返回格式无效（HTTP ${response.status}）`, 502)
  }
  if (!response.ok) throw new APIError((value as { detail?: string } | null)?.detail || `请求失败（HTTP ${response.status}）`, response.status)
  return value as T
}
