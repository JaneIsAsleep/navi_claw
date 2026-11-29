# 校园入口统一、最终验收与推送准备

日期：2026-11-29。工作分支：`navi-login-close-after-cas`。验收基线：`7312930`。本记录覆盖当前工作区的 Blackboard 数据修复、TIS 四类只读同步、独立自动检查、双模型连接、旧入口清理和 Windows 停机修复，保留此前已存在的登录流程改动。

## 最终实现

校园看板统一通过 `CampusService.dashboard()` → `_http_dashboard()` 采集完整公告与结构化日历。删除旧 `_browser_dashboard()` 以及其中的 40 条公告限制、当前渲染日历抓取和空公告报错逻辑。公开接口及 Web、CLI、TUI 调用方式保持兼容。

浏览器仍用于 CAS 登录和明确的动态页面读取。原旧入口测试迁到正式 `read_page()`，分别验证成功和失败时沿用登录 User-Agent、关闭页面和浏览器、保留有效会话。新增公开看板回归，验证 220 条公告与 75 天后的日历事件均可返回，且不启动浏览器。

虚构数据的浏览器验收脚本已整理到 `engineering/verification/campus_ui_qa.py`，可以随源码共享；截图与结果仍写入被忽略的 `data/campus-repair-qa/`。功能表、校园接口说明和现状评估同步更新，旧入口清理已标记完成。

TIS 增加课表、考试、成绩和已选课程专用解析、按账号与学期隔离的持久快照、部分失败保留和增量通知。三端与聊天共用同一同步服务，Web 分别显示 Blackboard 与 TIS 状态。HTTP 停机等待新增 5 秒上限，避免 Windows 连接重置后无限等待；超时请求取消后继续执行 Gateway 生命周期清理。

## 最终验收结果

| 验证层次 | 执行内容 | 结果 |
|---|---|---|
| 校园定向回归 | 登录、动态页面生命周期、完整采集、错误分类、摘要降级、缓存、监控和来源 | 42 项通过 |
| 全项目 Python 回归 | 项目 `.venv-win` 的 `python -m pytest -q`，包含 TIS 和停机回归的最终版本 | 348 项通过，87.24 秒；仅已有 Starlette/httpx TestClient 弃用警告 |
| 前端生产构建 | `npm run build`，TypeScript 与 Vite | 通过 |
| Edge 界面验收 | 列表展开、监控启停、失败保留内容、重登、状态重试、摘要模型、命名连接恢复、密钥不回显及复制 | 全部通过；390px 校园与设置页无横向溢出，页面错误 0 |
| 通用真实模型验收 | 执行 `navi_verification.live.main()`，仅将验收输出及隔离状态改为本机 `data/` | 8 组通过，9 个作业、11 次实际模型调用；输入 24749、输出 1881 tokens |
| 真实校园采集 | 保存会话经过统一 HTTP 入口访问 BB | 220 条公告、25 个日历、7 条事件、10 条未来事项，来源警告 0 |
| TIS 真实身份校验 | 带会话调用 `/user/me`，只记录成功与否 | 通过，未输出身份内容 |
| OpenAI 校园摘要 | `gpt-5.6-sol` / Chat Completions，正式 HTTP 看板强制刷新 | HTTP 200，24/24 项成功；单次约 11.778 秒 |
| DeepSeek 校园摘要 | `deepseek-v4-flash` / Messages，切回后普通看板请求 | HTTP 200，旧模型缓存未复用，24/24 项成功；单次约 3.255 秒 |
| 两种模型校园问答 | 在内存数据库真实调用 `get_campus_dashboard` | 均成功，带实际 BB 来源及读取范围说明 |
| 三端及原始事实一致性 | 正式 CLI 子进程、TUI HTTP 适配器、Web HTTP 接口对比原始数据 | 均读取 220 条公告；ID、标题、课程、日期和来源差异 0 |
| 真实巡检与通知 | 内存数据库内由模型启用每 1800 秒检查、执行基线、Outbox 投递，再由模型暂停 | 启用与暂停均调用正确工具；基线成功，内存投递 1 条；结束后已暂停 |
| 动态页面读取 | 应用运行环境下使用真实会话读取 BB 页面，测试状态仅在内存 | 有正文、User-Agent 保留、浏览器关闭，测试没有保存会话 |
| 服务重启恢复 | launcher 停止及后台启动，再读取状态和看板 | 默认 DeepSeek、密钥配置、登录和有效缓存保留；缓存恢复新增模型调用 0 |

通用真实模型的八组分别覆盖：工具调用与结果回传、严格通知拒绝、批准进入 Outbox 并防重复投递、工作流切换、长会话压缩与继续及文档审批导出、日常通知策略、Python 官方 RSS、重启持久恢复。所有任务使用隔离固定数据，真实校园问答及监控另在内存数据库中执行。

动态页面首次检查在 Node 验收宿主派生的临时进程中未找到 Edge。定位为该进程的浏览器安装路径环境与应用环境不同；使用应用正常 Python/PowerShell 环境复核后通过。没有据此修改生产浏览器路径，也没有跳过动态页面验证。

摘要 `partial` 表示完整 230 条数据中优先选择 24 条；本轮这 24 条全部成功。单次耗时不作为性能保证。看板事实保持不变不等同于每句模型概括均完美，重要要求仍需核对来源。

## 使用与范围

服务已由当前目录后台启动，入口为 `http://127.0.0.1:8766`，默认「校园 DeepSeek」。正式校园自动检查保持关闭，用户可以在校园页、CLI、TUI 或聊天中明确开启。验收中的临时校园进程和内存数据库已关闭。

本轮同时完成 TIS 课表、考试、成绩、已选课程的只读同步、账号/学期隔离、持久增量和独立提醒。两个学期已与官方页面核对，三端和双模型查询通过，见 [TIS 验收](2026-11-29-tis-acceptance.md)。Blackboard 的数据新鲜度一致性、日期语义、个人完成状态、课程检索、增量摘要、附件正文和完整作业目录继续按优化建议跟进。真实休眠和一周试用仍未由短时验收证明。

## 推送准备

已执行 `git fetch origin`。核对时本地 HEAD 与 `origin/codex/navi-edit-approval` 同为 `7312930`，无提交差异。当前本地分支没有 upstream。`origin/main` 仍为 `658c447`，相对当前 HEAD 少 13 个已存在提交；审阅本轮新增改动应以 `origin/codex/navi-edit-approval` 为基线，避免把已有功能混入本轮差异说明。

推送范围包含此前 32 个校园及模型文件，以及本轮 TIS 客户端、持久同步、监控、页面、数据库扩展、验收脚本、记录和 Windows 停机回归，合计 45 个变更文件。个人数据、会话、模型密钥、测试截图与本机原始验收结果保留在忽略规则下。原学号材料和 Git 历史不做改写。

最终凭据扫描覆盖 11201 个可读项目文件，校园密码零命中；本次两把模型密钥均只命中 Git 忽略的 `data/.credentials.json`。唯一不可读项为运行中的 `data/gateway.lock`，大小 1 字节。扫描包含当前源码、构建、本地状态、日志和 Git 元数据，匹配值只在检查进程内存中。32 个待提交文件另经密钥格式扫描，零命中；所有改动 Markdown 的本地链接检查通过。

TIS 扩展及停机修复后的最新验收为 348 项 Python 全量测试通过、生产构建通过、两学期官方页面核对通过、正式 Web/CLI/TUI 一致及双模型 TIS 查询通过。真实未完成 TCP 请求在 5 秒上限后取消并执行生命周期清理；正式 launcher 停止耗时 1.375 秒，后台重启后快照、登录、默认模型和关闭的提醒状态一致。表中 Blackboard 与通用模型结果保留为对应阶段的验收证据。最新凭据扫描及考试空样本边界见 TIS 验收。

最终 45 个文件已暂存，密钥格式扫描零命中，未暂存任何 `data/` 文件；Markdown 本地链接检查和 `git diff --cached --check` 通过，工作区没有额外未暂存改动或未跟踪文件。凭据、加密校园会话、数据库与原始验收证据均受忽略规则保护。

## 本次提交清单与数据边界

本次提交以当前暂存区为准，共 45 个文件，其中新增 21 个、修改 24 个。功能代码、测试脚本和可共享文档一起提交。没有创建提交，也没有推送；本节仅整理待提交范围。

| 类别 | 文件数 | 提交内容 |
|---|---:|---|
| 后端 | 17 | CAS 登录与浏览器生命周期修复、Blackboard 统一采集和缓存、TIS 四类只读解析与持久增量、独立提醒、聊天工具和三端接口、命名模型连接、Windows 停机修复 |
| 前端 | 5 | Blackboard/TIS 独立状态、学期与教学周筛选、成绩显式展示、提醒开关、模型连接设置 |
| 自动化测试 | 8 | 校园登录与采集、缓存和错误恢复、TIS 解析与隔离、增量通知和审批、模型连接、CLI/Gateway、真实 TCP 停机回归 |
| 验收脚本 | 4 | 虚构界面验收、真实 TIS 官方页面对照、双模型查询和三端一致性；脚本读取执行者自己的本机会话与配置，结果写入忽略目录 |
| 使用与接口文档 | 5 | README、校园接口说明、CLI 用法、功能对照、使用说明 |
| 评估与验收文档 | 6 | 产品评估、校园修复和优化记录、双模型验收、TIS 验收、本提交说明 |

以下本机内容均未进入暂存区，也未被 Git 跟踪：

- `data/.campus-session`：登录 Cookie 与会话。
- `data/.credentials.json`：模型 API 密钥。
- `data/navi.sqlite3` 及所有备份：正式校园缓存、课表、成绩、已选课程、增量记录和运行状态。
- `data/tis-acceptance/`：真实验收快照、模型测试聊天与工具返回、原始结果 JSON。
- 其余 `data/` 下的测试数据库、截图、日志、运行凭据和本地证据。
- `frontend/dist/`、依赖目录及本机虚拟环境：忽略规则下的生成内容。

`data/` 被整体忽略，暂存区中没有上述文件；接收本次代码后需要自行配置模型密钥和登录校园平台。普通 `git commit` 只提交暂存区，不会附带这些本地文件。

需要保留的区别是：6 份评估和验收文档包含测试时间、学期、记录数量、接口路径、模型名称、网关地址、验证结论与已知边界。这些属于本次提交的汇总记录。真实课程/公告正文、成绩数值、账号密码、Cookie 和密钥不纳入这些文档。排除原始文件不等于排除所有测试衍生信息。已有历史中的学号材料按用户要求维持不变。

完整文件清单如下，路径相对于项目根目录：

```text
backend/navi/agent.py
backend/navi/campus.py
backend/navi/campus_dashboard.py
backend/navi/campus_html.py
backend/navi/campus_monitor.py
backend/navi/campus_summary.py
backend/navi/cli.py
backend/navi/cli_features.py
backend/navi/config.py
backend/navi/gateway.py
backend/navi/server.py
backend/navi/storage.py
backend/navi/tis.py
backend/navi/tis_monitor.py
backend/navi/tis_sync.py
backend/navi/tui.py
backend/navi/web.py
frontend/src/App.tsx
frontend/src/CampusPanel.tsx
frontend/src/TisPanel.module.css
frontend/src/TisPanel.tsx
frontend/src/data.ts
engineering/verification/tests/test_campus.py
engineering/verification/tests/test_campus_integration_repair.py
engineering/verification/tests/test_campus_summary.py
engineering/verification/tests/test_cli_features.py
engineering/verification/tests/test_gateway.py
engineering/verification/tests/test_model_profiles.py
engineering/verification/tests/test_server_shutdown.py
engineering/verification/tests/test_tis.py
engineering/verification/campus_ui_qa.py
engineering/verification/tis_channels_qa.py
engineering/verification/tis_live_qa.py
engineering/verification/tis_model_qa.py
README.md
docs/CAMPUS_INTEGRATION.md
docs/CLI.md
docs/FEATURES.md
docs/USAGE.md
engineering/reviews/2026-11-29-campus-final-acceptance.md
engineering/reviews/2026-11-29-campus-model-integration.md
engineering/reviews/2026-11-29-campus-repair.md
engineering/reviews/2026-11-29-campus-status-and-roadmap.md
engineering/reviews/2026-11-29-product-assessment.md
engineering/reviews/2026-11-29-tis-acceptance.md
```

建议提交标题：

```text
feat: complete Blackboard and TIS campus integration
```

建议提交说明：

```text
Unify Blackboard announcement and calendar collection, and add read-only TIS
synchronization for timetables, exams, grades and selected courses. Preserve
source facts and account/semester-isolated snapshots across restarts and
partial failures. Expose separate platform status, semester selection,
explicit grade access and opt-in change notifications through the existing
approval and Outbox flow.

Keep named model connections with independent keys, models and protocols.
Provide source-backed campus queries across Web, CLI, TUI and chat.
Bound HTTP draining at shutdown and continue application lifecycle cleanup
when a Windows connection reset leaves an unfinished request.

Validation: 348 Python tests, production frontend build, synthetic Edge UI
checks, live TIS page comparisons in two semesters, grade pagination,
Web/CLI/TUI consistency, real DeepSeek/OpenAI TIS queries, incremental
failure recovery, bounded HTTP shutdown and process restart persistence. Earlier live Blackboard
and eight general model acceptance groups are recorded separately.

Live TIS exams returned zero records in both checked semesters; nonempty
exam time/location fields have contract and synthetic coverage only.
```

在明确执行提交和推送时，可先复查暂存差异，再创建提交；目标建议沿用已同步的 `codex/navi-edit-approval`：

```powershell
git diff --cached --check
git diff --cached --stat
git commit -m "feat: complete Blackboard and TIS campus integration"
git fetch origin
git push origin HEAD:refs/heads/codex/navi-edit-approval
```

若推送前远端已变化，先正常合并或重放并重新验证，不使用强制推送。当前用户请求为准备推送，本文提供具体提交内容与目标；本轮没有创建提交或更新远端分支。

相关记录：[校园接口说明](../../docs/CAMPUS_INTEGRATION.md)、[双模型联合验收](2026-11-29-campus-model-integration.md)、[功能对照](../../docs/FEATURES.md)。
