"""Real desktop-browser smoke test. Default CAS/TIS/BB responses are synthetic.

--live-cas checks only the public CAS login page; it never enters credentials.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlparse
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from navi import campus_session
from navi.campus import CampusService


async def login_page(service):
    for _ in range(120):
        if service.browser_login_page is not None:
            return service.browser_login_page
        if service.browser_login_state["status"] == "failed":
            raise AssertionError(service.browser_login_state["error"])
        await asyncio.sleep(0.25)
    raise AssertionError("Visible login window did not open")


async def main(live=False):
    with tempfile.TemporaryDirectory(prefix="navi-campus-platform-") as folder:
        directory = Path(folder)
        service = CampusService(directory / "session")
        reloaded = None
        launches = []
        requests = []
        agents = []

        async def route(request):
            url = urlparse(request.request.url)
            requests.append((url.hostname, url.path))
            if url.hostname == "tis.sustech.edu.cn" and url.path == "/cas":
                # A new navigation is intercepted independently; Playwright may
                # follow a fulfilled HTTP redirect without routing its target.
                await request.fulfill(content_type="text/html", body='<script>location.href="https://cas.sustech.edu.cn/cas/login"</script>')
            elif url.hostname == "cas.sustech.edu.cn" and url.path == "/cas/login":
                await request.fulfill(content_type="text/html", headers={"set-cookie": "TGC=synthetic-cas; Path=/; Secure; HttpOnly"},
                                      body='<html><title>Synthetic CAS</title><h1>Synthetic CAS login</h1><a href="https://tis.sustech.edu.cn/authentication/main">Complete synthetic login</a></html>')
            elif url.hostname == "tis.sustech.edu.cn" and url.path == "/authentication/main":
                agents.append(request.request.headers["user-agent"])
                await request.fulfill(content_type="text/html", headers={"set-cookie": "SESSION=synthetic-tis; Path=/; Secure; HttpOnly"},
                                      body='<html><script>localStorage.setItem("user", "synthetic"); sessionStorage.setItem("tab", "synthetic")</script><h1>Synthetic TIS</h1></html>')
            elif url.hostname == "bb.sustech.edu.cn" and "bb-sso" in url.path:
                assert request.request.headers["user-agent"] == agents[0]
                await request.fulfill(content_type="text/html", headers={"set-cookie": "s_session_id=synthetic-bb; Path=/; Secure; HttpOnly"},
                                      body='<script>location.href="https://bb.sustech.edu.cn/portal"</script>')
            elif url.hostname == "bb.sustech.edu.cn":
                assert "synthetic-bb" in request.request.headers.get("cookie", "")
                await request.fulfill(content_type="text/html", body='<html><title>Synthetic Blackboard</title><script>localStorage.setItem("course", "synthetic")</script><body><h1>Synthetic Blackboard</h1><p>' + "Synthetic course content. " * 12 + '</p></body></html>')
            else:
                await request.abort()

        def wire(target):
            original = target._browser_context

            async def context(playwright, headless, *args, **kwargs):
                browser, result = await original(playwright, headless, *args, **kwargs)
                launches.append((headless, browser))
                await result.route("**/*", route)
                return browser, result

            target._browser_context = context

        try:
            with patch.object(campus_session, "user_key_directory", lambda: directory / "keys"):
                if not live:
                    wire(service)
                assert service.status()["browser_login_supported"], service.status()["browser_login_error"]
                service.start_browser_login()
                page = await login_page(service)
                await page.wait_for_url("https://cas.sustech.edu.cn/**", timeout=45000)
                await page.wait_for_load_state("domcontentloaded")
                if live:
                    # Only report public-page reachability, never body, cookies or query parameters.
                    assert await page.locator('input[type="password"]').count() > 0
                    print(json.dumps({"platform": sys.platform, "live_cas_page_reached": True,
                                      "password_form_present": True, "authenticated_login_tested": False}), flush=True)
                    return
                out = ROOT / "data/campus-platform-qa"
                out.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=str(out / f"{sys.platform}-synthetic-cas.png"))
                await page.get_by_role("link", name="Complete synthetic login").click()
                await asyncio.wait_for(service.browser_login_task, timeout=45)
                assert service.browser_login_state["status"] == "succeeded", service.browser_login_state
                assert [headless for headless, _ in launches] == [False, True]
                assert all(not browser.is_connected() for _, browser in launches)
                payload = service.session_path.read_bytes()
                assert b"synthetic-tis" not in payload and b"synthetic-bb" not in payload
                if os.name != "nt":
                    assert payload.startswith(campus_session.PREFIX)
                reloaded = CampusService(service.directory)
                wire(reloaded)
                assert reloaded.status()["logged_in"]
                result = await reloaded.read_page("bb", "https://bb.sustech.edu.cn/course/synthetic")
                assert "Synthetic course content" in result["text"]
                assert all(not browser.is_connected() for _, browser in launches)
                await reloaded.logout()
                assert not reloaded.status()["logged_in"]
                assert not service.session_path.exists()
                reloaded.start_browser_login()
                page = await login_page(reloaded)
                await page.wait_for_url("https://cas.sustech.edu.cn/**")
                await page.close()
                await asyncio.wait_for(reloaded.browser_login_task, timeout=10)
                assert reloaded.browser_login_state["status"] == "failed"
                assert all(not browser.is_connected() for _, browser in launches)
                print(json.dumps({"platform": sys.platform, "synthetic_service_responses": True,
                                  "real_browser": True, "visible_login_and_background_sso": "passed",
                                  "encrypted_session_reload_and_page_read": "passed",
                                  "logout_and_user_closed_window": "passed", "browser_launches": len(launches)}), flush=True)
        finally:
            await service.close()
            if reloaded is not None:
                await reloaded.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-cas", action="store_true")
    asyncio.run(main(parser.parse_args().live_cas))
