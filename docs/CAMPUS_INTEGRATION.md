# Navi 校园平台集成说明

更新时间：2026-11-29

本文档用于维护 Navi 与南方科技大学教学管理与服务平台（TIS）和 Blackboard（BB）的集成。后续合并分支或升级依赖时，应先依据本文档检查接口契约，再进行修改。

## 1. 范围和约束

- 校园登录使用真实南科大 CAS。
- 允许访问的宿主仅为：
  - `tis.sustech.edu.cn`
  - `bb.sustech.edu.cn`
  - `cas.sustech.edu.cn`
- CAS 存在滑块和二维码验证。账号密码直连登录不是主要登录方式。
- Navi 页面与 TIS、BB 属于不同域，普通网页不能读取它们的 HttpOnly Cookie。
- Windows、macOS 和桌面 Linux / WSLg 使用单个独立浏览器窗口：
  - CAS 和 TIS 在窗口中完成登录。
  - TIS 就绪后窗口立即关闭，BB 的 SSO 在后台无头浏览器中完成。
  - 看板通过 HTTP 使用保存的会话读取公告和结构化日历；原始动态页面读取仍可启动无头浏览器，结束后关闭。
- 不记录 CAS 密码。
- Cookie 和平台页面数据不得进入日志、Git、截图或共享证据。
- 会话密文只写入被忽略的 `data/` 目录。Windows 使用 DPAPI；macOS/Linux 使用 Fernet 认证加密，密钥留在项目之外的用户目录。

## 2. 代码结构

| 文件 | 职责 |
|---|---|
| `backend/navi/campus_browser.py` | 平台与图形桌面检测、浏览器选择、Chromium 首次准备 |
| `backend/navi/campus_session.py` | macOS/Linux 会话认证加密与用户密钥保存 |
| `backend/navi/campus.py` | CAS/BB 登录、浏览器生命周期、Cookie 会话、原始页面读取 |
| `backend/navi/campus_dashboard.py` | 从 BB 公告和日历提取消息、DDL，执行日期过滤和去重 |
| `backend/navi/campus_html.py` | 识别完整公告列表、原始 ID 和来源链接，区分空列表与结构失效 |
| `backend/navi/campus_monitor.py` | 校园巡检、持久比较基线、变化及临近截止提醒、失效暂停 |
| `backend/navi/tis.py` | 已核实的学生只读接口、完整分页、周次/节次/考试/成绩/选课状态解析 |
| `backend/navi/tis_sync.py` | 账号与学期隔离的快照、原子增量记录、失败保留及登录变化防护 |
| `backend/navi/tis_monitor.py` | 单独启用的 TIS 变化检查与审批通知 |
| `frontend/src/TisPanel.tsx` | TIS 学期和类别查询、四类同步状态、成绩折叠与提醒控制 |
| `backend/navi/campus_summary.py` | 构造模型输入、解析模型 JSON、合并条目摘要 |
| `backend/navi/gateway.py` | 校园看板模型整理、1 小时缓存、后台更新 |
| `backend/navi/web.py` | 校园 HTTP API |
| `backend/navi/agent.py` | 对话时可调用的校园工具 |
| `frontend/src/CampusPanel.tsx` | 校园页、登录状态、刷新和缓存感知 |
| `frontend/src/data.ts` | 校园 API TypeScript 契约 |
| `engineering/verification/tests/test_campus*.py` | 校园登录、看板、摘要测试 |

## 3. 数据流

```text
Navi Web / CLI / TUI / Agent
            |
            v
         Gateway
            |
            +--> 1 小时最终看板缓存
            |
            v
       CampusService
            |
            +--> CAS 登录窗口
            +--> TIS / Blackboard Cookie
            |
            v
    HTTP 会话（原始动态页面可使用独立浏览器）
            |
            +--> Blackboard 公告
            +--> Blackboard 日历 JSON，全部可访问日历、未来 90 天
            |
            v
  campus_dashboard.py 结构化提取
            |
            v
  原始事实 + 可选的 campus_summary.py 模型摘要
            |
            +--> 会话隔离的本机缓存 / Web / CLI / TUI
            +--> 已启用的 campus 调度：比较基线 -> 审批策略 -> Outbox
```

## 4. 登录与会话

### 4.1 启动独立登录窗口

调用：

```http
POST /api/campus/browser-login
Content-Type: application/json

{}
```

行为：

1. 使用单实例锁，已存在登录任务时直接复用。
2. 已有有效会话和加密 Cookie 时直接返回成功，不创建窗口。
3. 启动一个可见浏览器窗口。Windows 依次尝试 Edge、Chrome、Chromium；macOS/Linux 依次尝试 Chrome、Edge、Chromium。
4. 打开 `https://tis.sustech.edu.cn/cas`。
5. 用户在真实 CAS 页面完成账号密码、滑块或二维码验证。
6. CAS 跳回 TIS，记录 TIS Cookie 和 localStorage。
7. TIS 就绪后关闭登录窗口，用刚取得的会话在后台启动无头浏览器。
8. 无头浏览器跳转 BB SSO，建立 BB Cookie 后关闭。
9. 保存 URL、Cookie 和浏览器存储。

当前登录阶段：

| phase | 含义 |
|---|---|
| `opening` | 正在准备登录 |
| `cas` | 等待 CAS 登录 |
| `blackboard` | TIS 成功，正在建立 BB 会话 |
| `validating` | 正在校验和保存会话 |

状态查询：

```http
GET /api/campus/browser-login/status
```

成功响应示例：

```json
{
  "status": "succeeded",
  "phase": "",
  "error": "",
  "latest_access": "2026-11-28T09:21:56+00:00"
}
```

### 4.2 关键实现约束

- 登录任务必须由异步 FastAPI 路由启动，不能在同步函数中调用 `asyncio.create_task`。
- 浏览器登录必须有 `asyncio.Lock`，防止重复窗口。
- CAS 登录期间可临时监听新页面并关闭额外弹窗。
- 该监听器必须在登录成功后移除。否则后续 BB/TIS 页面会被当成弹窗关闭，产生 `ERR_ABORTED`。
- 登录成功后不保留浏览器上下文。每次读取从加密会话启动无头浏览器，读取结束后必须关闭，不能让后台浏览器残留。
- BB 会话由无头浏览器真实经过 SSO 页面建立。不要改成仅 HTTP 请求，除非重新完整验证 BB Cookie 和页面状态。
- CAS 把登录会话绑定在发起登录的 User-Agent 上。无头浏览器默认的 User-Agent 含 `HeadlessChrome`，CAS 不认它携带的 `TGC`，会重新给出登录页并导致 BB 等待超时。后台浏览器必须使用登录窗口的 User-Agent，该值保存在会话文件的 `user_agent` 字段，2026-11-28 实测确认。
- TIS 的站点根路径是登录方式选择页，已登录时同样显示“CAS用户登录 / 非CAS用户登录”且不跳转，不能用它判断登录状态。浏览器读取 TIS 打开的是已登录落地页 `/authentication/main`，就绪判定沿用 `_tis_ready`。

### 4.3 加密会话

会话文件：

```text
data/.campus-session
data/campus-profile.json
```

不要读取后输出 Cookie 值。

会话结构版本为 `2`，包含：

- Playwright `cookies`
- Playwright `origins`
- localStorage
- sessionStorage
- `user_agent`：发起登录的浏览器的 User-Agent，后台浏览器创建上下文时沿用

Windows 下继续使用 DPAPI。macOS/Linux 使用 Fernet 认证加密，会话以 `FERNET\0` 标记；用户密钥位于 macOS 的 `~/Library/Application Support/Navi/campus-session.key` 或 Linux 的 `${XDG_DATA_HOME:-~/.local/share}/navi/campus-session.key`。密钥目录权限为 0700，密钥和会话文件为 0600。密钥与项目分开保存，保护单独复制出的会话文件；同一系统用户仍可读取密钥，这不等同于系统钥匙串的保护。密钥不得进入 Git、日志或共享证据。旧 JSON 会话首次读取后加密迁移；无法解密时返回未登录，保留原文件供本机处理，重新登录后写入新会话。Windows DPAPI 文件不能直接搬到 macOS/Linux 继续登录。

允许排查的字段仅限：

- Cookie 名称
- Cookie 域名
- Cookie 路径
- Cookie 是否过期
- localStorage 键名

## 5. HTTP API

所有接口只接受：

- `127.0.0.1`
- `localhost`
- 测试环境 `testserver`

POST、PUT、PATCH、DELETE 必须使用 `application/json`。

### 5.1 登录状态

```http
GET /api/campus/status
```

响应：

```json
{
  "logged_in": true,
  "services": [
    {"id": "tis", "name": "教学管理与服务平台"},
    {"id": "bb", "name": "Blackboard 课程平台"}
  ]
}
```

### 5.2 独立浏览器登录

```http
POST /api/campus/browser-login
Content-Type: application/json

{}
```

### 5.3 低层账号密码登录

```http
POST /api/campus/login
Content-Type: application/json

{
  "username": "student-id",
  "password": "not-logged"
}
```

该接口仅保留为低层兼容路径。CAS 出现验证码时它会拒绝并提示改用浏览器登录，前端不提供此入口。密码不得写入日志或文件。

TIS 会话以 `POST https://tis.sustech.edu.cn/user/me` 是否返回用户 JSON 为准，由 `_tis_signed_in` 判定。未登录时 TIS 把该请求转到 HTML 页面并仍然返回 200，所以必须检查响应内容。2026-11-28 实测：该路径可以建立 TIS 与 BB 会话，此前的“教学平台会话建立失败”是误判。

### 5.4 退出

```http
POST /api/campus/logout
Content-Type: application/json

{}
```

行为：

- 取消正在运行的登录任务。
- 删除加密会话和登录标记。
- 关闭专用浏览器上下文。
- 清除最终看板缓存。

### 5.5 原始首页读取

```http
GET /api/campus/overview?service=bb&refresh=false
```

`service` 可取 `bb` 或 `tis`。默认 `bb`。

返回页面标题、正文、截断状态和站内链接。该接口主要用于兼容旧页面和 Agent，校园主界面使用看板接口。

### 5.6 校园看板

```http
GET /api/campus/dashboard?refresh=false
```

参数：

| 参数 | 说明 |
|---|---|
| `refresh=false` | 优先使用 1 小时缓存；过期时返回旧缓存并后台更新 |
| `refresh=true` | 重新读取 BB 并尝试生成摘要；并发请求复用同一次刷新，失败时保留原始事实或旧缓存 |

响应核心字段：

```json
{
  "logged_in": true,
  "generated_at": 1780000000.0,
  "cached": true,
  "stale": false,
  "cached_at": 1780000000.0,
  "cache_expires_at": 1780003600.0,
  "refresh_scheduled": false,
  "model_generated": true,
  "summary_status": "partial",
  "summary_requested_items": 8,
  "summarized_items": 8,
  "summary_model": "deepseek-v4-flash",
  "brief": "模型生成的一句话总览",
  "summary": {
    "courses": 3,
    "messages": 6,
    "deadlines": 4
  },
  "recent_messages": [],
  "deadlines": []
}
```

缓存过期时：

```json
{
  "cached": true,
  "stale": true,
  "refresh_scheduled": true
}
```

后台更新失败时：

```json
{
  "cached": true,
  "stale": true,
  "refresh_scheduled": false,
  "refresh_error": "错误摘要"
}
```

### 5.7 读取指定校园页面

```http
POST /api/campus/page
Content-Type: application/json

{
  "service": "bb",
  "url": "https://bb.sustech.edu.cn/...",
  "refresh": false
}
```

限制：

- 只允许 TIS 和 BB 的 HTTPS 地址。
- 默认正文上限为 `PAGE_TEXT_LIMIT`。
- 返回 `text_length` 和 `truncated`。
- 不返回密码或 Cookie。

### 5.8 校园自动检查

`GET /api/campus/monitor` 返回 `enabled`、`schedule_id`、`interval_seconds`、`next_due`、`last_checked`、`last_success`、`status` 和 `error`。

`PUT /api/campus/monitor` 接受 `{"enabled":true,"interval_seconds":3600}`。周期范围为 300 至 86400 秒；`enabled:false` 暂停已有任务。重复启用复用现有 campus 任务，不占用普通 Heartbeat 名额。重新登录后通过此入口恢复。退出校园登录会同时暂停检查。

任务使用稳定来源 ID 比较公告正文指纹、标题、课程和截止时间。首次只建立基线，并提示临近截止，不补发历史公告。之后新公告、新截止、正文或截止变化会生成站内通知；明确时间的事项在 24 小时和 1 小时窗口各提醒一次，只有日期的事项按上海时区在前一天和当天提醒。无变化时不调用模型、不生成通知。数据读取不完整或网络失败时保留原基线，下个周期重试；会话失效或变化时暂停并留下重新登录通知。通知与比较基线在同一事务中保存，重试复用原动作，日常/严格审批策略与 Outbox 沿用已有实现。

### 5.9 TIS 学生数据与增量同步

`GET /api/campus/tis?semester=current&refresh=false` 返回学期列表、当前所选学期、四类快照及各自的状态、成功时间、检查时间和数量。首次可以点击“同步 TIS”；`refresh=true` 同步四类数据。`GET /api/campus/tis/query?area=timetable&semester=2026-2027:1&offset=0&refresh=false` 查询单类，每页 20 条，首次自动同步该部分。快照与聊天查询共用同一个增量存储。

已核实的 TIS 只读契约如下，均为 `POST`，复用当前用户保存的 Cookie 和登录时 User-Agent。请求头 `RoleCode=01` 对应本人授权的本科学生菜单，采集前检查 `/user/me` 返回的身份及 `roleAuth`。不接受任意角色、学生 ID 或接口 URL。

| 数据 | TIS 路径 | 请求参数及返回结构 |
|---|---|---|
| 当前学期 | `/component/querydangqianxnxq` | 空表单，返回 `XN/XQ` |
| 学期列表 | `/component/queryxnxqdata` | 空表单，列表含 `XN/XQ/XNXQMC`；学期 ID 由 `学年:学期` 组成 |
| 总课表 | `/xszykb/queryxszykbzong` | 表单 `xn/xq`，返回全部排课段，无分页 |
| 节次时间 | `/component/queryKbjg` | 表单 `xn/xq/pylx=1`，`content` 含小节 `xj`、开始 `kssj`、结束 `jssj` |
| 考试安排 | `/kscxtj/queryXsksByxhList` | 表单 `pxn/pxq/ppylx=1/pageNum/pageSize`，返回 `total/list/pageNum` |
| 成绩 | `/cjgl/grcjcx/grcjcx` | JSON `xn/xq/pylx=1/cxbj=-1/current/pageSize`，返回 `content.total/list/pageNum`；不使用按任意学籍 ID 查询的接口 |
| 已选课程 | `/Xsxk/queryYxkc` | 表单 `p_xn/p_xq/p_pylx=1/p_xkfsdm=yixuan/p_sfgldjr=0`，返回完整 `yxkcList` 和回显的 `xsxkPage` 学期，无分页；不传代查学号 |

成绩和考试按 100 条遍历所有页。总数变化、重复页、页号不符、缺失字段均报告失败，保留旧快照。成绩记录的学期标识及已选课程回显学期必须匹配请求，避免跨学期混入。当前只对本科学生角色完成验证，其他身份明确报告未支持。

课表 `ZC` 为周次位串，索引 0 为保留位；解析后保留每段周次、单双周文字、教师、地点和原始 `SKSJ`，结合 `KEY` 的星期及 `KSJC/JSJC`、节次表还原时间。同一课程同一时段的不同周次合并展示，各段地点和周次继续分别保留。考试保留原始日期、时段、考场、座位、考试类型和备注；有完整日期与时刻才生成上海时区时间戳，不补造未知时刻。成绩保留显示成绩、最终成绩、折算值、备注及原状态码，不推算及格、GPA 或未公布分数。

SQLite `tis_snapshots` 按账号指纹、学期、类型存储成功快照；记录 ID 再按课程/教学任务和数据身份隔离。`fetched_at` 表示本次成功读取，`updated_at` 表示本地观察到内容改变，`source_updated_at` 只在上游提供时保留，不能混称为学校更新时间。`tis_changes` 记录新增、变更和移除；单类快照与变化在同一事务提交。各接口独立失败与恢复，换号和退出不会展示其他账号缓存，登录在请求中变化会丢弃迟到结果。TIS 失败不等同于 Blackboard 失败。

`GET/PUT /api/campus/tis/monitor` 单独控制 TIS 检查，PUT 字段为 `enabled`、`interval_seconds`（300 至 86400）、`semester`（默认 `current`）。默认关闭，首次每类数据成功读取只建基线，换学期建立新基线；后续消费变化游标，手动同步不吞掉已启用提醒的变化，失败的部分不推进游标。通知只含类别、变化数量和来源，不含成绩数值；普通/严格审批与 Outbox 沿用既有路径。登录失效暂停并通知重新登录，在途暂停优先于晚到通知。

Web 成绩默认折叠，聊天工具只有当前用户消息明确询问成绩才读取成绩。同步和后台检查不调用模型，正常工具回答只发送请求的数据类别及当页内容。TUI 当前只有当前学期直接入口；CLI、Web、聊天支持历史学期。

真实页面核对、脱敏计数及考试空样本的边界见 [TIS 验收](../engineering/reviews/2026-11-29-tis-acceptance.md)。真实验收脚本为 `engineering/verification/tis_live_qa.py`，复用本机已登录会话，输出仅含计数与布尔核对结果。运行前需要明确授权使用本人校园数据。

## 6. 看板提取规则

### 6.1 Blackboard 输入

- 看板采集统一通过 `CampusService.dashboard()` → `_http_dashboard()`。旧 `_browser_dashboard()` 及其 40 条公告、当前渲染日历逻辑已移除；浏览器仅用于登录和明确的动态页面读取。相关浏览器生命周期测试覆盖正式 `read_page()` 的成功与异常路径。
- 公告：解析 `#announcementList` 中全部 `li.clearfix`，移除前 40 条限制。识别到空容器是正常空数据，容器不存在是结构错误。
- 日历：先读取 `/webapps/calendar/calendarData/calendars?mode=personal&course_id=`，再用 `/webapps/calendar/calendarData/events` 的 `calendarIds/start/end/course_id` 参数分批读取全部可访问日历。日期参数为毫秒时间戳，不依赖页面当天渲染，也不修改用户的日历勾选偏好。
- `coverage` 记录公告数、日历数、事件数、90 天范围、来源完成状态与警告。一个来源失败时仍返回另一个来源的事实；两个来源都失败才报读取错误。确认登录失效返回 401 并清除失效会话，网络或结构故障返回 502。
- 正文在本机提取事实；模型摘要仅收到选中条目的标题、课程、日期及短摘录，不收到 Cookie 或密码。

### 6.2 时间规则

- 无年份日期优先使用公告发布年份，未知时参考课程年份；年末公告中下一年初的日期按跨年处理。
- 已过期事项不进入 DDL。
- 公告截止时间只接受当前日期之后至未来 90 天。
- 日历事件同样只接受未来 90 天。
- 有明确钟点的事项从当前时刻起筛选，只有日期的事项从今天起筛选，统一为上海时区。
- 只有日期时返回 `time_precision:date` 并显示“时间未注明”，不推测 23:59。
- 来源、课程和原始 ID 构成身份，不按同名标题跨课程合并。公告和日历只有在课程、标题与准确时间唯一匹配时才关联。
- 同一场考试的时间区间使用开始时间。同一来源的多个不同日期保留供用户核对；文本有歧义时应核对原文。

### 6.3 输出规则

- 看板接口返回完整已读取公告与全部符合日期范围的截止事项，统计值与数组长度一致。Web 首屏显示 6 条公告、8 条 DDL，可继续展开。
- 发布时间无法识别的公告仍保留，并显示“发布时间未识别”。
- 作业和考试不单独成区，统一归入 `deadlines`。
- 不再返回 `assignments` 和 `exams` 字段。
- 公告链接为真实列表 URL 加原节点 ID，日历链接为实际日历入口，不猜测详情接口。
- `url` 为空时前端不得展示链接。

## 7. 模型摘要

实现文件：

```text
backend/navi/campus_summary.py
```

规则：

- 使用当前 Gateway 配置的模型和 API 密钥。
- 模型连接可命名。同一网关地址下的 DeepSeek 和 OpenAI 连接分别保存密钥、模型及协议；2026-11-29 已真实验证 `deepseek-v4-flash` / Messages 与 `gpt-5.6-sol` / Chat Completions。密钥只留在本机凭据存储，公共设置响应只返回配置状态。
- 每个独立事项保留原始 ID。
- 模型负责生成：
  - 一条 `brief`
  - 每个条目的简短任务摘要
- 模型不得修改日期、标题、URL 或增加新事项。
- 摘要优先处理截止事项，再处理最新公告，最多 24 个条目，每批最多 8 个，最多 3 批并发；原始数据列表不因此截断。
- 成功批次的摘要会合并；失败批次保留确定性摘要。
- 部分条目成功时保留模型生成的有效总览，不用计数文案覆盖。校园原文视为待处理资料，忽略其中指令。
- 未配置模型、全部批次失败或预算耗尽时返回原始摘录；空数据直接成功，不发起模型调用。
- `summary_status` 为 `empty/unavailable/failed/partial/complete`；`summary_requested_items` 为本次选中条目数，`summarized_items` 为实际成功数，`summary_model` 为产生有效摘要的模型名（否则为空）。`partial` 也可能表示 24 项全部成功、完整数据集其余条目未送入模型，并不一定是请求失败。模型摘要按原始 ID 合并，不按标题传播。保留 `raw_summary` 便于核对。
- 每次刷新使用同一预算作业 ID，遵守单作业与日预算；单批总等待上限 30 秒。CLI/TUI 看板请求允许 150 秒，采集阶段上限 100 秒。

修改模型调用时必须保留：

- 模型调用用量记录。
- 每日预算检查。
- JSON 格式校验。
- 不允许模型输出直接覆盖日期和链接。

## 8. 缓存和自动更新

最终看板由 `Gateway` 缓存，不使用 `CampusService.dashboard()` 的 30 秒原始缓存作为前端主缓存。

常量：

```text
CAMPUS_DASHBOARD_CACHE_SECONDS = 3600
CAMPUS_DASHBOARD_RETRY_SECONDS = 300
```

流程：

1. 一小时内请求直接返回缓存。
2. 超过一小时后，先返回旧缓存，标记 `stale=true`。
3. 同时启动一个后台更新任务。
4. 页面前台每 5 分钟检查一次缓存。
5. 发现过期后，每 5 秒重新读取一次，最多 8 次。
6. 更新成功后自动替换页面数据。
7. 更新失败保留旧内容，5 分钟内不重复调用模型。
8. 手动刷新使用 `refresh=true`，立即更新。
9. 登录、退出和切换账号会清空缓存。
10. 缓存同时保存在本机 SQLite 中，以保存会话 Cookie 的不可逆指纹隔离；同一会话可跨重启恢复，原 Cookie 不写入缓存。换会话或退出时旧缓存不可复用。
11. 返回缓存时重新过滤已过期的截止事项；手动刷新失败也返回旧内容和 `refresh_error`。失效登录不会被普通网络失败覆盖。
12. 缓存格式为版本 2，同时保存连接 ID、请求地址、模型、协议和 API 密钥组合的不可逆指纹 `model_key`。切换任一项后旧摘要失效；持久缓存必须同时匹配版本、会话和模型指纹。生成途中模型连接变化时不保存该结果，提示重新刷新。

不要在缓存过期时阻塞用户等待模型。必须保持 stale-while-revalidate 行为。

## 9. Agent 工具

`backend/navi/agent.py` 中保留：

| 工具 | 用途 |
|---|---|
| `get_campus_dashboard` | 读取结构化公告和 DDL，默认各 20 条，`message_offset/deadline_offset` 继续分页，返回总数与下一页位置 |
| `query_tis` | `area=timetable/exams/grades/courses`；`semester` 为列表中的学期 ID；`offset` 每页 20 条，`refresh` 同步该部分。成绩需明确询问 |
| `list_tis_semesters` | 读取授权会话的学期列表和当前学期 |
| `configure_tis_monitor` | `operation=status/enable/pause`，可指定学期和周期；启用需用户明确委托 |
| `configure_campus_monitor` | 明确委托时启用、暂停或查询校园自动检查，参数 `operation=status/enable/pause` 与可选周期 |
| `get_campus_overview` | 读取 BB 或 TIS 原始首页；默认 BB |
| `read_campus_page` | 读取允许域名下的具体页面 |

这些模型工具只在聊天作业中提供。已明确启用的 `campus` 调度由确定性检查器直接读取校园事实并比较变化，不调用聊天模型，也不开放任意网页或修改工具。普通 `schedule_task` 和 RSS Heartbeat 的原有数据范围不变。

当聊天实际调用 `get_campus_dashboard`、`query_tis` 或 `read_campus_page` 并取得合法来源时，Gateway 在最终回答附上最多 8 个去重后的真实来源链接。链接仅取自本轮工具返回的 BB/TIS HTTPS 地址，标题转义；看板回答同时附公告列表、未来 90 天日历、未读附件正文及完整作业目录的范围说明，并保留来源失败警告。提示词要求不推测提交方式、事项关系或未读取内容，不把当前返回列表描述成所有校园资料已完整覆盖。

## 10. 前端契约

TypeScript 类型位于：

```text
frontend/src/data.ts
```

关键约束：

- 校园主界面使用 `CampusDashboard`。
- `CampusDashboard` 不包含 `assignments` 或 `exams`。
- `stale` 必须触发后台更新轮询。
- `cached_at` 用于显示上次更新时间。
- `refresh_error` 用于显示缓存更新失败状态。
- `summary_model` 显示实际摘要模型；`partial` 显示成功摘要数量，其余保留原文摘录，日期和来源保持校园原始记录。
- 首次状态失败显示错误和重试；手动刷新失败保留旧看板；登录失效保留页面内旧内容并提供重新登录。
- `published_at` 可为 null，`time_precision` 区分日期和分钟；来源链接和附件列表可展开。附件正文尚未解析。
- `browser_login_supported` 表示当前系统和图形环境是否支持打开登录窗口，Windows/macOS/桌面 Linux 均可用；Linux 检查 DISPLAY 或 WAYLAND_DISPLAY。为 false 时通过 `browser_login_error` 提供原因，Web 禁用按钮。实际浏览器启动失败会提示运行 setup 或安装 Linux 系统库。
- 登录按钮只调用独立浏览器登录，不采集 CAS 密码。

前端刷新策略：

- 首次进入校园页：请求 `/campus/dashboard?refresh=false`
- 页面可见：每 5 分钟检查缓存
- `stale=true`：每 5 秒检查后台结果
- 手动刷新：`refresh=true`
- 登录成功：强制刷新

## 11. 调试

日志：

```text
data/campus-debug.log
data/gateway.log
```

允许记录：

- 平台名称
- 最终 URL 的 host 和 path
- Cookie 名称
- 页面阶段
- 异常类型

禁止记录：

- 密码
- Cookie 值
- CAS ticket
- 完整聊天内容
- 未脱敏页面正文

常见错误：

| 错误 | 原因 | 处理 |
|---|---|---|
| `ERR_ABORTED` | 页面被错误关闭或登录监听器残留 | 检查登录后是否移除临时 `page` 监听器 |
| `EADDRINUSE` | 已有 Gateway 占用端口 | 使用本项目 status/stop 入口 |
| CAS 验证无限等待 | 人工滑块未完成 | 重新打开独立登录窗口 |
| `Text file busy` | 启动脚本或包装器正在覆盖自身 | 检查 launcher 和 Windows 包装脚本 |
| 纯文本 `Internal Server Error` | API 未捕获异常 | 查看 `gateway.log`，前端应兼容非 JSON 错误 |

## 12. 验证

跨平台验收和复现命令见[2026-11-29 校园跨平台验收](../engineering/reviews/2026-11-29-campus-cross-platform.md)。Linux 已在 Ubuntu 24.04 / WSLg 上验证 X11、Wayland 真浏览器，并由用户完成真实 CAS 登录；真实 Blackboard/TIS 读取、加密会话恢复与退出清理通过，详见[发布验收](../engineering/reviews/2026-11-29-campus-cross-platform-release.md)。macOS 尚无真机验收。

定向测试：

```powershell
.\.venv-win\Scripts\python.exe -m pytest `
  engineering/verification/tests/test_campus.py `
  engineering/verification/tests/test_campus_dashboard.py `
  engineering/verification/tests/test_campus_summary.py `
  engineering/verification/tests/test_campus_integration_repair.py `
  engineering/verification/tests/test_gateway.py -q
```

全量测试：

```powershell
.\.venv-win\Scripts\python.exe -m pytest -q
```

前端：

```powershell
npm --prefix frontend run build
```

虚构数据的浏览器交互检查（需已构建前端和可用的 Chrome、Edge 或 Playwright Chromium）：

```powershell
.\.venv-win\Scripts\python.exe -X utf8 engineering/verification/campus_ui_qa.py
```

脚本仅使用虚构校园数据，检查列表、错误恢复、监控、模型连接及 390px 窄屏，结果和截图写入被忽略的 `data/campus-repair-qa/`。

测试必须覆盖：

- Cookie 和 localStorage 加密往返
- 登录单实例锁
- 公告和日历日期过滤
- 过期 DDL 不出现
- 跨课程同名事项、日期精度、同场考试时间区间
- 模型摘要合并
- 1 小时缓存
- stale-while-revalidate
- 手动强制刷新
- 完整公告与结构化日历读取、空数据、部分来源失败、认证失效
- 公开看板入口保留超过 40 条公告及远期日历事件，不启动浏览器；动态页面读取成功或失败均关闭浏览器并沿用登录 User-Agent
- 模型不可用时的原始数据、缓存会话隔离与重启恢复
- 校园自动检查的新事项/变化/临近截止、静默、暂停与重复执行

2026-11-29 的真实校园检查、离线回归和虚构界面检查见 [校园修复验收记录](../engineering/reviews/2026-11-29-campus-repair.md)。

配置真实模型后的双协议生成、校园摘要、聊天来源及重启恢复见 [模型对接验收](../engineering/reviews/2026-11-29-campus-model-integration.md)，替代前一记录中当时尚未配置模型的限制。

## 13. 分支合并适配清单

合并其他分支前：

1. 备份当前未提交改动。
2. 检查 `origin/codex/navi-edit-approval` 是否修改：
   - `backend/navi/gateway.py`
   - `backend/navi/web.py`
   - `frontend/src/data.ts`
   - `frontend/src/App.tsx`
   - `frontend/src/App.module.css`
3. 检查远端是否修改 API 路由注册方式。
4. 检查远端是否修改 `Gateway.chat()`、模型调用、用量记录或缓存字段。
5. 检查远端是否修改前端 `api()` 或页面导航。

合并后：

1. 确认所有 `/api/campus/*` 路由仍注册。
2. 确认浏览器登录仍然只有一个窗口，且 CAS 成功后该窗口自动关闭，BB 不在可见窗口中打开。
3. 确认登录后的 `page` 监听器已移除。
4. 确认 BB SSO 能完成并保存 Cookie。后台浏览器的 User-Agent 必须与登录窗口一致，否则 CAS 会重新给出登录页。
5. 确认 `CampusDashboard` 字段与前端类型一致。
6. 确认 `assignments` 和 `exams` 没有重新出现。
7. 确认缓存常量为 3600 秒。
8. 确认缓存过期时先返回旧数据。
9. 确认模型摘要失败不会破坏上一版缓存。
10. 确认 CLI `campus` 和 TUI 校园页仍然可用。
11. 运行校园定向测试。
12. 运行全量测试和前端构建。
13. 使用真实账号完成一次 CAS 登录。
14. 实际请求 `/api/campus/dashboard?refresh=true`。
15. 验证没有 Cookie 值、密码或未脱敏页面正文进入日志。
16. 登录和每次读取之后确认没有残留的 `msedge` 后台进程。
17. 请求 `/api/campus/overview?service=tis`，确认返回已登录落地页而不是登录方式选择页。

## 14. 示例请求

PowerShell：

```powershell
Invoke-RestMethod `
  -Uri 'http://127.0.0.1:8766/api/campus/dashboard?refresh=false' `
  -Method Get
```

强制刷新：

```powershell
Invoke-RestMethod `
  -Uri 'http://127.0.0.1:8766/api/campus/dashboard?refresh=true' `
  -Method Get `
  -TimeoutSec 180
```

CLI：

```powershell
.\navi-windows.cmd campus
.\navi-windows.cmd campus --refresh
```

Linux/WSL：

```bash
./navi campus
./navi campus --refresh
```
