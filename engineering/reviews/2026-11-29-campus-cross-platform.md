# 校园登录跨平台适配与验收

日期：2026-11-29。初轮适配基于 `codex/campus-blackboard-tis-integration` 的 `bcf7119`，发布分支为 `codex/campus-cross-platform`。后续完整回归与真人登录结果见[发布验收](2026-11-29-campus-cross-platform-release.md)。

校园浏览器登录现已适配 Windows、macOS 和桌面 Linux / WSLg。Linux 的实际验证环境为 Ubuntu 24.04.3、WSL2、Python 3.12.3、Playwright 1.65.2 与 Chromium 159.0.8154.6；Windows 使用 Python 3.12 和现有 Edge。macOS 没有真机环境，仅完成代码适配及平台选择分支测试。初轮验证真实 CAS 公共页面，后续发布验收已由用户完成 Linux 真人登录，并通过真实 TIS 与 Blackboard 读取及会话恢复。

实现包括：移除 Windows 专属登录判断；为 Linux 的无图形桌面环境提供禁用原因；支持 DISPLAY/X11 及仅 WAYLAND_DISPLAY 的启动；Windows 优先 Edge、macOS/Linux 优先 Chrome，随后尝试另一系统浏览器和 Playwright Chromium。启动和 setup 入口在缺少系统浏览器时下载 Chromium，依赖安装失败不会被当作已准备完成。Linux 缺少系统共享库时提供 Playwright `install-deps chromium` 命令。

Windows 原有 DPAPI 会话继续可读。macOS/Linux 使用 Fernet 认证加密，密钥存放在用户目录中，目录 0700、密钥与会话 0600；密钥独立于仓库和 `data/`。这保护单独导出的会话文件，同一系统用户仍可读取密钥。旧明文会话读取后迁移，缺少密钥、损坏的密文或不可解密的 Windows 文件都返回未登录，不会因残留标记误报成功。浏览器上下文创建失败时也会关闭已启动的浏览器。

| 验证 | 结果与范围 |
|---|---|
| Windows 全量回归 | 375 passed；按正式 Windows 启动环境设置 `PYTHONUTF8=1` |
| Ubuntu 全量回归 | 374 passed、1 skipped；跳过的用例是 Windows PowerShell setup 专用测试 |
| Ubuntu 正式 setup | 锁定依赖安装、首次 Chromium 下载、TypeScript 与 Vite 7.3.7 生产构建通过；再次运行复用产物 |
| Windows 正式 setup | 依赖及系统浏览器检查通过，复用已验证前端产物 |
| Linux 真浏览器，合成站点 | X11 与仅 Wayland 两种环境均通过可见 CAS 窗口、关闭窗口后后台 BB SSO、User-Agent 继承、加密会话重新加载、动态页面读取、退出和用户提前关窗清理 |
| Windows 真浏览器，合成站点 | 同一套浏览器登录、后台 SSO、DPAPI 会话恢复及清理检查通过 |
| Linux 真实 CAS 公共页面 | 经真实 TIS 登录入口跳转到南科大 CAS，确认密码输入框存在；没有输入账号密码或通过滑块，不代表真实授权登录成功 |
| Linux 真实账号，发布前补验 | 用户完成 CAS 登录；后台 BB SSO、真实公告与 DDL、TIS 当前学期四类数据、重复同步、加密会话恢复及退出清理均通过；详细范围见发布验收 |
| Linux 浏览器界面检查 | 无桌面提示与禁用、有桌面登录按钮、公告、DDL、TIS 查询、成绩显式展开、失败恢复、提醒开关与 390px 界面通过，无页面错误或横向溢出；使用合成数据 |
| Linux 后台入口 | 在隔离临时数据目录执行 `start.command --no-browser`、`status.command`、重复启动和 `stop.command`，确认启动命令退出后服务可用、重复启动复用 PID、校园 API 支持登录、停止后进程退出 |

Ubuntu 的精简 WSL 环境起初没有中文字形，截图显示方框；安装 `fonts-noto-cjk` 后重新运行界面检查并查看截图，中文显示正常。Windows 首次直接调用 pytest 时没有设置 UTF-8，已有 CLI 用例出现文本解码及捕获错误；按正式入口的 UTF-8 环境重跑，全量通过。两端全量回归各有一个既有 Starlette/httpx 弃用提示。

复现命令，在项目目录执行：

```sh
./setup
./test -q
.venv/bin/python engineering/verification/campus_platform_qa.py
env -u DISPLAY .venv/bin/python engineering/verification/campus_platform_qa.py
.venv/bin/python engineering/verification/campus_platform_qa.py --live-cas
.venv/bin/python engineering/verification/campus_ui_qa.py
```

`env -u DISPLAY` 一项只适用于已配置 Wayland 的桌面或 WSLg。合成浏览器测试实际启动浏览器，但站点响应由测试路由提供；真实 CAS 公共页面测试单独启用。测试会话和密钥放在临时目录，结束后清理；合成截图留在受忽略的 `data/campus-platform-qa/` 和 `data/campus-repair-qa/`，不纳入共享提交。

```powershell
$env:PYTHONUTF8 = '1'
.\.venv-win\Scripts\python.exe -m pytest -q
.\.venv-win\Scripts\python.exe engineering/verification/campus_platform_qa.py
powershell.exe -NoProfile -ExecutionPolicy Bypass -File windows/navi-windows.ps1 setup
```

macOS 后续验收需要在真实机器上运行 setup，验证系统浏览器与 Chromium、首次 CAS 验证、后台 BB SSO、重启后会话恢复和退出。Linux 真实账号验收已完成，日常首次登录仍需用户在独立窗口中输入账号密码并完成验证码。纯无桌面服务器无法交互完成首次 CAS 验证；已有有效会话时 HTTP 同步不要求显示环境。
