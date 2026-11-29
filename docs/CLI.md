# Navi 命令行

在项目目录运行 `./start.command --no-browser` 启动 Gateway。用 `./navi --help` 查看命令，用 `./navi settings set --help` 或 `./navi goal --help` 查看子命令和参数。CLI、Web 和全屏终端界面使用同一个 Gateway 和数据库。

## 配置、校园和课程演示

```sh
./navi settings set --set-key --notification-policy strict
./navi settings check --wait
./navi settings set --workflow deadline_briefing --daily-requests 100
./navi settings usage
./navi campus
./navi campus --refresh
./navi campus-monitor
./navi campus-monitor --enable --interval 3600
./navi campus-monitor --disable
./navi tis
./navi tis --refresh
./navi tis --area timetable --semester '2026-2027:1'
./navi tis --area grades --semester '2025-2026:2' --refresh
./navi tis --area courses --offset 20
./navi tis-monitor
./navi tis-monitor --enable --interval 3600 --semester current
./navi tis-monitor --disable
./navi check-items add '提交课程简报'
./navi schedule '定期检查' '检查关注事项并提醒我' --kind heartbeat --interval 3600 --in 0
./navi jobs
./navi actions
```

`settings set` 支持修改模型、协议、自定义 Endpoint、时区、工作流、通知策略、调用限额和费用字段。保存密钥使用 `--set-key` 或 `--set-search-key`，两者都通过隐藏输入读取。新增自定义 Endpoint 同时提供 `--messages-url` 和 `--completions-url`，可用 `--endpoint-name '校园 DeepSeek'` 命名；同一组 URL 下不同名称分别保存密钥、模型与协议。相同名称和 URL 再次配置会复用已有连接。切换用 `--endpoint ID`，会恢复其模型与协议；显式的 `--model`、`--protocol` 可覆盖，传 `official` 可切回默认地址。连接 ID 从 `settings show` 的 `endpoint_profiles` 获取；对当前自定义连接使用 `--endpoint-name` 可重命名。真实连接测试及原生搜索测试使用配置的服务额度。

```sh
./navi settings set --endpoint-name '校园 DeepSeek' \
  --messages-url 'https://gateway.example/v1/messages' \
  --completions-url 'https://gateway.example/v1/chat/completions' \
  --model deepseek-v4-flash --protocol messages --set-key
./navi settings show
./navi settings set --endpoint CONNECTION_ID
./navi settings check --wait
```

示例网关需替换为用户自己的服务地址。密钥不作为命令行参数填写。校园看板的 `summary_model`、`summary_requested_items` 和 `summarized_items` 分别说明实际模型、请求整理数及成功数；切换连接、模型或密钥后旧摘要缓存失效，标题、日期和链接仍取自校园来源。

`campus` 返回与 Web 校园页共用的全部已读取公告、未来 90 天 DDL 与可选模型摘要，模型不可用时保留原文摘录。默认读取一小时缓存；缓存过期时先返回旧内容并在后台更新，`--refresh` 重新读取，失败时保留缓存并返回错误说明。请求允许等待 150 秒。使用前需在 Web 校园页完成 CAS 登录。

`campus-monitor` 查看自动检查状态，`--enable` 启用或恢复，`--disable` 暂停，`--interval` 指定 300 至 86400 秒的周期，默认一小时。首次建立基线并提示临近截止，之后有变化才发送站内提醒；严格通知策略需审批。电脑休眠或 Gateway 停止期间不执行，会话过期时暂停。TUI 的 F1 命令面板提供「更新校园数据」「启用校园自动检查」「暂停校园自动检查」。

`tis` 读取与 Web 共用的本机 TIS 快照和学期列表，`--refresh` 重新同步全部四类；使用 `--area` 则只查询指定部分，首次查询会同步该部分，每页 20 条并返回 `next_offset`。`--semester` 必须取 TIS 学期列表中的 ID，默认 `current`。空考试列表只代表接口尚未返回记录。CLI/TUI 的 TIS 请求最长等待 480 秒，正常同步不调用模型。先在 Web 登录 CAS，并执行一次 `tis` 或同步，再启用 `tis-monitor`。该提醒与 Blackboard 的 `campus-monitor` 分别控制，首次成功读取建立基线，后续按账号和学期比较变化；提醒正文只含类别和数量，不含成绩数值。`current` 跟随平台当前学期，换学期重新建立基线。

TUI F1 提供「同步 TIS」「TIS 课表」「TIS 考试安排」「TIS 成绩」「TIS 已选课程」「启用/暂停 TIS 变更提醒」。直接查看只覆盖当前学期，成绩需要主动选中该类别；历史学期、周期编辑通过 CLI、Web 或聊天完成。三端聊天可询问“查询 TIS 当前学期课表”“查询上学期成绩”，或明确要求持续检查并提醒。

## 对话、提醒和审批

| 操作 | 命令 |
|---|---|
| 对话、流式输出 | `chat '消息' --new-session --stream`，实时增量写到标准错误，最终作业 JSON 写到标准输出 |
| 搜索历史 | `search-sessions '关键词' --all --limit 20 --offset 0`，按标题和正文检索，包含封存话题 |
| 继续对话并引用已有条目 | `chat '讨论下一步' --session "$SESSION_ID" --reference "$RECORD_ID" --wait`，可重复指定最多五条引用 |
| 查看、标记已读、清空主对话 | `session "$SESSION_ID"`、`read-session "$SESSION_ID"`、`reset-main --yes` |
| 安排、调整提醒 | `schedule` 支持 `--at`、`--in`、`--goal`、`--calendar-timezone`，`edit-schedule` 支持修改标题、内容、间隔和触发时间 |
| 确认收到、清理列表 | `notifications`、`acknowledge "$OUTBOX_ID"`、`dismiss-reminder "$ACTION_ID"`、`schedule-history "$SCHEDULE_ID"`、`complete-schedule "$SCHEDULE_ID"`、`remove-schedule "$SCHEDULE_ID"` |
| 修改及处理审批 | `edit-action "$ACTION_ID" --body '新内容'`、`action-history "$ACTION_ID"`、`approve "$ACTION_ID" --hash "$HASH"`、`reject "$ACTION_ID" --hash "$HASH"` |
| 查看运行轨迹 | `jobs`、`job "$JOB_ID" --stream`、`evidence "$JOB_ID"`、`audit --job "$JOB_ID"` |

提案修改后使用新版本的 `content_hash`。目标或提醒的对话修改提案若需调整，先拒绝旧提案，再从对话发起新修改。目标或提醒详情命令与 Web 管理页具有相同的直接编辑行为。

## 目标、记忆和资料

| 功能 | 子命令 |
|---|---|
| 目标 | `goal list/show/add/edit/pause/resume/complete/reactivate/delete` |
| 目标引导 | `goal start career --wait`，再从 `messages` 的 `interaction` 取卡片 ID、选项 ID 和 `setup_version`，交给 `goal choose` |
| 记忆 | `memory list/show/add/edit/enable/disable/delete` |
| 构想 | `ideas --wait` 生成构想，`idea list/show/start` 可查看或开始已有构想 |
| 成果 | `artifact list/show/download`。用 `artifact download "$ARTIFACT_ID" -o report.md` 保存到新文件，用 `-o -` 输出原始字节 |
| 动态 | `feed list/show/brief/refresh/generate`。使用 `feed list --before "$CURSOR"` 读取下一页 |
| 订阅 | `feed sources/follow/preview/add-source/toggle-source`。先预览公开订阅 URL，再用 `add-source` 添加 |
| 本机关注事项 | `check-items list/add/edit/delete/replace`。`replace` 接收 JSON 文件，也可用 `-` 从标准输入读取 |

命令中的 ID、游标和哈希取自对应列表或工单回执。普通命令输出 JSON，可用 shell 工具处理。

Web 提供内联图片预览、Markdown 排版、双栏讨论、浏览器草稿及滚动位置恢复，还有点击式审批和目标引导。CLI 对应操作使用 JSON 和显式参数。动态里已有的来源链接随记录返回，图片预览仍在 Web。图片代理接口没有独立 CLI 命令。
