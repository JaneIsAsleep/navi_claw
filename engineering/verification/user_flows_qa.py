"""Browser actions against an isolated real Gateway with a synthetic model.

No personal runtime, campus session, credentials or paid API is used.
"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from navi.gateway import Gateway
from navi.model import Reply
from navi.server import create_server
from navi.web import create_app


class SyntheticModel:
    async def chat(self, **request):
        text = (json.dumps({"title": "隔离验收话题", "display_abstract": "浏览器操作验收"}, ensure_ascii=False)
                if "display_abstract" in request["system"] else "这是隔离验收回复，未调用真实模型。")
        await request["on_delta"](text)
        return Reply([{"type": "text", "text": text}], 10, 10)


async def main():
    out = ROOT / "data/user-experience-qa"
    out.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="flows-", dir=out))
    g = Gateway(ROOT, directory, SyntheticModel())
    g.settings.api_key = lambda config=None: ""
    g.settings.web_search_key = lambda provider=None: ""
    g.tick = lambda: None  # Exercise explicit actions; daily jobs are covered separately.
    app = create_app(g)

    @app.middleware("http")
    async def ephemeral_port_origin(request, call_next):
        # Test-only adaptation: production serves fixed port 8766. The harness
        # uses an ephemeral port so the user's running instance stays intact.
        current_origin = str(request.base_url).rstrip("/").encode()
        request.scope["headers"] = [(key, b"http://127.0.0.1:8766" if key == b"origin" and value == current_origin else value)
                                    for key, value in request.scope["headers"]]
        return await call_next(request)

    server = create_server(app)
    server.config.port = 0
    server.config.log_level = "error"
    serving = asyncio.create_task(server.serve())
    checks = {}
    try:
        async with asyncio.timeout(15):
            while not server.started:
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="msedge", headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1365, "height": 950}, timezone_id="Asia/Shanghai")
                page.set_default_timeout(15000)
                errors = []
                network_errors = []
                console_errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("requestfailed", lambda request: network_errors.append({"url": request.url, "failure": request.failure}))
                page.on("response", lambda response: network_errors.append({"url": response.url, "status": response.status}) if response.status >= 400 else None)
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)

                await page.goto(base + "/#chat", wait_until="domcontentloaded")
                await expect(page.get_by_role("button", name="联网搜索已关闭", exact=True)).to_be_enabled()
                composer = page.get_by_role("textbox", name="消息内容", exact=True)
                draft = "隔离验收草稿：刷新、切页和请求失败后保留。"
                await composer.fill(draft)
                await page.reload(wait_until="domcontentloaded")
                await expect(composer).to_have_value(draft)
                await page.get_by_role("link", name="设置", exact=True).click()
                await expect(page.get_by_text("Windows 使用 start-windows.cmd 启动、stop-windows.cmd 停止", exact=False)).to_be_visible()
                await page.get_by_role("link", name="对话", exact=True).click()
                await expect(composer).to_have_value(draft)
                checks["draft_survives_reload_and_navigation"] = True

                async def fail_chat(route):
                    await route.fulfill(status=503, json={"detail": "隔离验收：暂时无法发送，请重试。"})

                await page.route("**/api/chat", fail_chat)
                await page.get_by_role("button", name="发送消息", exact=True).click()
                await expect(page.get_by_role("alert")).to_contain_text("暂时无法发送")
                await expect(composer).to_have_value(draft)
                await page.unroute("**/api/chat", fail_chat)
                await page.get_by_role("button", name="发送消息", exact=True).click()
                await expect(page.get_by_text("这是隔离验收回复，未调用真实模型。", exact=True)).to_be_visible()
                await expect(composer).to_have_value("")
                assert len(g.messages(g.main_session()["id"])) == 2
                checks["failed_send_retains_draft_retry_sends_once"] = True

                await page.get_by_role("button", name="关于 Navi", exact=True).click()
                await page.get_by_role("tab", name="身份信息", exact=True).click()
                await expect(page.get_by_text("模型调用会发送当前有效上下文给配置的模型服务。", exact=False)).to_be_visible()
                await page.get_by_role("button", name="记忆", exact=True).click()
                await page.get_by_role("button", name="添加记忆", exact=True).click()
                dialog = page.get_by_role("dialog", name="编辑记忆", exact=True)
                await dialog.get_by_label("标题", exact=True).fill("隔离验收记忆")
                await dialog.get_by_label("内容", exact=False).fill("测试内容，不是真实用户偏好。")
                await dialog.get_by_role("button", name="保存", exact=True).click()
                await expect(dialog).to_have_count(0)
                assert g.db.one("SELECT COUNT(*) n FROM records WHERE kind='memory'")["n"] == 1
                entry = page.locator("article").filter(has=page.get_by_role("heading", name="隔离验收记忆", exact=True))
                await expect(entry).to_be_visible()
                await entry.get_by_role("button", name="停用", exact=True).click()
                await expect(entry).to_contain_text("已停用，不参与后续回答")
                await entry.get_by_role("button", name="编辑", exact=True).click()
                await dialog.get_by_label("内容", exact=False).fill("更新后的隔离验收内容。")
                await dialog.get_by_role("button", name="保存", exact=True).click()
                await expect(entry).to_contain_text("更新后的隔离验收内容")
                await expect(entry).to_contain_text("已停用，不参与后续回答")
                checks["memory_create_disable_edit_retains_disabled"] = True

                await page.get_by_role("tab", name="提醒事项", exact=True).click()
                await page.get_by_role("button", name="设置提醒", exact=True).click()
                dialog = page.get_by_role("dialog", name="编辑提醒", exact=True)
                await dialog.get_by_label("标题", exact=True).fill("隔离验收提醒")
                await dialog.get_by_label("到时提醒什么", exact=True).fill("仅测试管理流程，不触发投递。")
                await dialog.get_by_label("首次或下次时间", exact=False).fill("2035-12-01T10:30")
                await dialog.get_by_role("button", name="保存", exact=True).click()
                reminder = page.locator("article").filter(has=page.get_by_role("heading", name="隔离验收提醒", exact=True))
                await expect(reminder).to_contain_text("单次提醒")
                await reminder.get_by_role("button", name="暂停", exact=True).click()
                await expect(reminder).to_contain_text("已暂停")
                await reminder.get_by_role("button", name="修改时间", exact=True).click()
                await dialog.get_by_label("首次或下次时间", exact=False).fill("2035-12-02T11:45")
                await dialog.get_by_role("button", name="保存", exact=True).click()
                await expect(reminder).to_contain_text("已暂停")
                await reminder.get_by_role("button", name="恢复", exact=True).click()
                await expect(reminder).to_contain_text("12/2")
                await reminder.get_by_role("button", name="取消提醒", exact=True).click()
                await expect(reminder).to_contain_text("已取消")
                await reminder.get_by_role("button", name="从列表移除", exact=True).click()
                await expect(reminder).to_have_count(0)
                checks["reminder_create_pause_edit_resume_cancel_remove"] = True
                await page.get_by_role("button", name="返回原页面", exact=True).click()

                for path in ("chat", "goal", "artifact", "feed", "idea", "settings"):
                    await page.goto(base + "/#" + path, wait_until="domcontentloaded")
                    await expect(page.get_by_role("button", name="关于 Navi", exact=True)).to_be_visible()
                    assert not await page.evaluate("document.documentElement.scrollWidth > innerWidth"), path
                checks["desktop_primary_pages"] = True
                await page.set_viewport_size({"width": 390, "height": 844})
                for path in ("settings", "chat"):
                    await page.goto(base + "/#" + path, wait_until="domcontentloaded")
                    if path == "settings":
                        await expect(page.get_by_role("heading", name="隐私与运行")).to_be_visible()
                    else:
                        await expect(composer).to_be_visible()
                    assert not await page.evaluate("document.documentElement.scrollWidth > innerWidth"), path
                    await page.screenshot(path=str(directory / (path + "-mobile.png")), full_page=True)
                    if path == "settings":
                        await page.get_by_role("heading", name="隐私与运行").scroll_into_view_if_needed()
                        await page.screenshot(path=str(directory / "runtime-guidance-mobile.png"), full_page=True)
                checks["mobile_settings_and_chat_no_overflow"] = True

                async def disconnected(route):
                    await route.abort()

                await page.route("**/api/state?*", disconnected)
                await expect(page.get_by_text("Windows 请运行 start-windows.cmd，macOS/Linux 请运行 start.command。", exact=False)).to_be_visible(timeout=10000)
                await composer.fill("断线时的隔离草稿")
                await expect(page.get_by_role("button", name="发送消息", exact=True)).to_be_disabled()
                await page.unroute("**/api/state?*", disconnected)
                await expect(page.get_by_role("button", name="发送消息", exact=True)).to_be_enabled(timeout=10000)
                await expect(composer).to_have_value("断线时的隔离草稿")
                checks["disconnect_guidance_and_draft_recovery"] = True
                assert not errors, errors
                checks["no_javascript_errors"] = True
            finally:
                if "no_javascript_errors" not in checks:
                    await page.screenshot(path=str(directory / "failure.png"), full_page=True)
                    print(json.dumps({"synthetic_page_excerpt": (await page.locator("body").inner_text())[:1800], "page_errors": errors, "network_errors": network_errors, "console_errors": console_errors}, ensure_ascii=False))
                await browser.close()
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, timeout=15)
        report = {"kind": "isolated-real-gateway-synthetic-model", "checks": checks}
        (directory / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
