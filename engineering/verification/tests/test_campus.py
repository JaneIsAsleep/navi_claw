import asyncio
import importlib.util
import json
import os
import time
from types import SimpleNamespace

import httpx
import pytest

from navi.campus import SERVICES, USER_AGENT, CampusAuthError, CampusError, CampusService, CampusSessionExpired, PAGE_CACHE_SECONDS
from navi.web import create_app


CAS_PAGE = '''
<html><body>
<form id="fm1" method="post" action="login">
<input name="username" />
<input name="password" type="password" />
<input type="hidden" name="execution" value="execution-value" />
<input type="hidden" name="_eventId" value="submit" />
</form>
</body></html>
'''


def portal(title, text, link):
    return f'<html><head><title>{title}</title></head><body><p>{text}</p><a href="{link}">课程详情</a></body></html>'


@pytest.mark.asyncio
async def test_cas_login_only_persists_cookies_and_reads_same_origin_pages(tmp_path):
    calls = []

    def handler(request):
        calls.append((request.method, str(request.url)))
        if str(request.url).startswith("https://tis.sustech.edu.cn/cas?ticket="):
            return httpx.Response(302, headers={"location": "https://tis.sustech.edu.cn/", "set-cookie": "TIS=session; Path=/"})
        if str(request.url).startswith("https://tis.sustech.edu.cn/cas"):
            return httpx.Response(302, headers={"location": "https://cas.sustech.edu.cn/cas/login?service=https%3A%2F%2Ftis.sustech.edu.cn%2Fcas"})
        if str(request.url).startswith("https://cas.sustech.edu.cn/cas/login") and request.method == "GET":
            return httpx.Response(200, text=CAS_PAGE, headers={"set-cookie": "CAS_TGC=secret-tgc; Path=/; Secure; HttpOnly"})
        if str(request.url).startswith("https://cas.sustech.edu.cn/cas/login") and request.method == "POST":
            assert b"username=student" in request.content
            assert b"execution=execution-value" in request.content
            return httpx.Response(302, headers={"location": "https://tis.sustech.edu.cn/cas?ticket=ST-1"})
        if str(request.url) == "https://tis.sustech.edu.cn/":
            # The real TIS root is a login-method picker that looks signed out even for a signed-in session.
            return httpx.Response(200, text='<html><body><form action="/authentication/form" method="post"></form>非CAS用户登录 CAS用户登录</body></html>')
        if str(request.url) == "https://tis.sustech.edu.cn/user/me":
            assert request.method == "POST"
            return httpx.Response(200, json={"id": "1", "xm": "student"})
        if str(request.url) == "https://tis.sustech.edu.cn/authentication/main":
            return httpx.Response(200, text=portal("教学平台", "本周课程", "https://tis.sustech.edu.cn/course/1"))
        if str(request.url).startswith("https://bb.sustech.edu.cn/webapps/bb-sso"):
            return httpx.Response(302, headers={"location": "https://bb.sustech.edu.cn/ultra/course", "set-cookie": "BB=session; Path=/"})
        if str(request.url).startswith("https://bb.sustech.edu.cn/"):
            return httpx.Response(200, text=portal("Blackboard", "课程通知", "https://bb.sustech.edu.cn/ultra/course/1"))
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    service = CampusService(tmp_path, transport=httpx.MockTransport(handler))
    result = await service.login("student", "not-persisted")
    assert result["logged_in"] is True
    assert service.status()["logged_in"] is True
    persisted = (tmp_path / ".campus-session").read_bytes()
    assert b"not-persisted" not in persisted
    assert service._read_state()["user_agent"] == USER_AGENT
    overview = await service.overview()
    assert [page["name"] for page in overview["services"]] == ["教学管理与服务平台", "Blackboard 课程平台"]
    assert overview["services"][0]["links"][0]["url"] == "https://tis.sustech.edu.cn/course/1"
    assert overview["services"][1]["links"][0]["url"] == "https://bb.sustech.edu.cn/ultra/course/1"


@pytest.mark.asyncio
async def test_cas_login_reports_failure_only_when_tis_really_has_no_session(tmp_path):
    signed_out = '<html><head><title>南方科技大学教学管理与服务平台</title></head><body>请重新登录</body></html>'

    def handler(request):
        if str(request.url).startswith("https://tis.sustech.edu.cn/cas"):
            return httpx.Response(302, headers={"location": "https://cas.sustech.edu.cn/cas/login?service=https%3A%2F%2Ftis.sustech.edu.cn%2Fcas"})
        if str(request.url).startswith("https://cas.sustech.edu.cn/cas/login") and request.method == "GET":
            return httpx.Response(200, text=CAS_PAGE, headers={"set-cookie": "TGC=secret-tgc; Path=/cas/; Secure; HttpOnly"})
        if str(request.url).startswith("https://cas.sustech.edu.cn/cas/login") and request.method == "POST":
            return httpx.Response(302, headers={"location": "https://tis.sustech.edu.cn/authentication/main"})
        # Without a session TIS redirects /user/me to an HTML page and still answers 200.
        if str(request.url) in {"https://tis.sustech.edu.cn/authentication/main", "https://tis.sustech.edu.cn/user/me", "https://tis.sustech.edu.cn/session/invalid"}:
            return httpx.Response(200, text=signed_out, headers={"location": "https://tis.sustech.edu.cn/session/invalid"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    service = CampusService(tmp_path, transport=httpx.MockTransport(handler))
    with pytest.raises(CampusAuthError, match="教学平台会话建立失败"):
        await service.login("student", "not-persisted")
    assert not (tmp_path / ".campus-session").exists()


@pytest.mark.asyncio
async def test_tis_overview_reads_the_signed_in_landing_page(tmp_path, monkeypatch):
    visited = []

    async def wait_page_content(self, page, campus_service, url):
        visited.append((campus_service, url))
        return "您好"

    class Page:
        url = "https://tis.sustech.edu.cn/authentication/main"

        async def title(self):
            return "南方科技大学教学管理与服务平台"

        @staticmethod
        async def eval_on_selector_all(selector, script):
            return [
                {"title": "课表", "url": "https://tis.sustech.edu.cn/student_index"},
                {"title": "外部", "url": "https://example.com/"},
            ]

    monkeypatch.setattr(CampusService, "_wait_page_content", wait_page_content)
    page = await CampusService(tmp_path)._browser_page(Page(), "tis")
    assert visited == [("tis", "https://tis.sustech.edu.cn/authentication/main")]
    assert page["text"] == "您好"
    assert page["links"] == [{"title": "课表", "url": "https://tis.sustech.edu.cn/student_index"}]


@pytest.mark.asyncio
async def test_campus_page_rejects_external_urls(tmp_path):
    service = CampusService(tmp_path)
    with pytest.raises(ValueError, match="南科大校园平台"):
        await service.read_page("tis", "https://example.com/private")


@pytest.mark.asyncio
async def test_campus_overview_requires_login(tmp_path):
    service = CampusService(tmp_path)
    with pytest.raises(CampusSessionExpired):
        await service.overview()


@pytest.mark.asyncio
async def test_browser_login_starts_as_async_task(tmp_path, monkeypatch):
    service = CampusService(tmp_path)

    async def finish():
        service.browser_login_state = {"status": "succeeded", "error": ""}

    monkeypatch.setattr(service, "_browser_login", finish)
    assert service.start_browser_login()["status"] == "waiting"
    await service.browser_login_task
    assert service.browser_login_status()["status"] == "succeeded"


@pytest.mark.asyncio
async def test_browser_login_is_single_instance(tmp_path, monkeypatch):
    service = CampusService(tmp_path)
    calls = 0

    async def run_login():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.02)
        service.browser_login_state = {"status": "succeeded", "phase": "", "error": ""}

    monkeypatch.setattr(service, "_run_browser_login", run_login)
    monkeypatch.setattr(service, "_profile_logged_in", lambda: calls > 0)
    monkeypatch.setattr(service, "_read_session", lambda: [{"name": "SESSION"}])
    await asyncio.gather(service._browser_login(), service._browser_login())
    assert calls == 1


def test_campus_session_round_trips_cookies_and_storage(tmp_path):
    service = CampusService(tmp_path)
    service._write_session(
        [{"name": "SESSION", "value": "cookie-value", "domain": "tis.sustech.edu.cn", "path": "/"}],
        {"https://tis.sustech.edu.cn": {"local": {"user": "{}"}, "session": {"auth": "token"}}},
    )
    state = service._read_state()
    assert state["cookies"][0]["name"] == "SESSION"
    assert state["storage"]["https://tis.sustech.edu.cn"]["session"]["auth"] == "token"


def test_playwright_storage_state_round_trips(tmp_path):
    service = CampusService(tmp_path)
    storage_state = {
        "cookies": [{"name": "SESSION", "value": "cookie-value", "domain": "tis.sustech.edu.cn", "path": "/"}],
        "origins": [{
            "origin": "https://tis.sustech.edu.cn",
            "localStorage": [{"name": "user", "value": "student"}],
        }],
    }
    service._write_storage_state(
        storage_state,
        {"https://tis.sustech.edu.cn": {"local": {"user": "student"}, "session": {"tab": "1"}}},
    )
    assert service._playwright_storage_state() == storage_state
    assert "sessionStorage.setItem" in service._playwright_storage_script()


def test_page_cache_expires_and_respects_requested_limit(tmp_path):
    service = CampusService(tmp_path)
    url = "https://bb.sustech.edu.cn/"
    service._cache_page("bb", url, {
        "service": "bb",
        "title": "Blackboard",
        "url": url,
        "text": "x" * 100,
        "text_length": 100,
        "truncated": False,
        "links": [],
        "cached": False,
    })
    cached = service._cached_page("bb", url, 20)
    assert cached["cached"] is True
    assert cached["text"] == "x" * 20
    assert cached["truncated"] is True
    service.page_cache[("bb", url)]["cached_at"] = time.time() - PAGE_CACHE_SECONDS - 1
    assert service._cached_page("bb", url, 20) is None


@pytest.mark.asyncio
async def test_page_links_keep_only_unique_campus_pages(tmp_path):
    service = CampusService(tmp_path)

    class Page:
        async def eval_on_selector_all(self, selector, script):
            return [
                {"title": "Blackboard", "url": "https://bb.sustech.edu.cn/webapps/portal"},
                {"title": "Blackboard again", "url": "https://bb.sustech.edu.cn/webapps/portal"},
                {"title": "Logout", "url": "https://bb.sustech.edu.cn/webapps/login/?action=logout"},
                {"title": "External", "url": "https://example.com/private"},
                {"title": "Courses", "url": "https://bb.sustech.edu.cn/webapps/portal/execute/tabs/tabAction?tab_tab_group_id=_2_1"},
            ]

    links = await service._page_links(Page())
    assert [link["title"] for link in links] == ["Blackboard", "Courses"]


@pytest.mark.asyncio
async def test_browser_login_endpoint_starts_without_loop_error(tmp_path, monkeypatch):
    class Gateway:
        root = tmp_path

        def __init__(self):
            self.campus = CampusService(tmp_path)
            self.tis = SimpleNamespace(disconnect=lambda: None)

        @staticmethod
        def clear_campus_dashboard_cache():
            return None

    gateway = Gateway()

    async def finish():
        gateway.campus.browser_login_state = {"status": "succeeded", "phase": "", "error": ""}

    monkeypatch.setattr(gateway.campus, "_browser_login", finish)
    app = create_app(gateway)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as web:
        response = await web.post("/api/campus/browser-login", json={})
    assert response.status_code == 200
    assert response.json()["status"] == "waiting"
    await gateway.campus.browser_login_task


@pytest.mark.asyncio
async def test_browser_overview_keeps_working_service_when_other_platform_expires(tmp_path, monkeypatch):
    service = CampusService(tmp_path)
    service._write_storage_state({
        "cookies": [{"name": "SESSION", "value": "cookie-value", "domain": "tis.sustech.edu.cn", "path": "/"}],
        "origins": [],
    })

    class Page:
        def __init__(self, context):
            self.context = context

        async def close(self):
            return None

    class Context:
        async def new_page(self):
            return Page(self)

        async def storage_state(self):
            return {
                "cookies": [{"name": "BB", "value": "bb-value", "domain": "bb.sustech.edu.cn", "path": "/"}],
                "origins": [],
            }

        async def close(self):
            return None

    class Browser:
        async def close(self):
            return None

    class Playwright:
        async def stop(self):
            return None

    async def read_context():
        return Browser(), Context(), Playwright()

    async def capture_storage(page, storage):
        return None

    async def browser_page(page, campus_service):
        if campus_service == "tis":
            raise CampusSessionExpired("教学管理与服务平台会话已过期，请重新登录 CAS")
        return {
            "id": "bb",
            "service": "bb",
            "name": "Blackboard 课程平台",
            "title": "Blackboard",
            "url": "https://bb.sustech.edu.cn/",
            "text": "课程通知",
            "links": [],
        }

    monkeypatch.setattr(service, "_read_context", read_context)
    monkeypatch.setattr(service, "_capture_storage", capture_storage)
    monkeypatch.setattr(service, "_browser_page", browser_page)
    result = await service._browser_overview()
    assert [item["service"] for item in result["services"]] == ["bb"]
    assert result["errors"][0]["service"] == "tis"
    assert service._read_session()


class FakePlaywright:
    """Offline stand-in for playwright.async_api that records every launch and navigation."""
    def __init__(self):
        self.browsers = []
        self.stopped = False
        self.chromium = self

    async def start(self):
        return self

    async def stop(self):
        self.stopped = True

    async def launch(self, channel, headless, args=None):
        browser = FakeBrowser(headless, args)
        self.browsers.append(browser)
        return browser


class FakeBrowser:
    def __init__(self, headless, args):
        self.headless, self.args, self.contexts, self.closed = headless, args, [], False

    async def new_context(self, **options):
        context = FakeContext(self, options)
        self.contexts.append(context)
        return context

    async def close(self):
        self.closed = True


class FakeContext:
    fail = False

    def __init__(self, browser, options):
        self.browser, self.options, self.pages, self.listeners = browser, options, [], {}
        self.closed = False
        self.tis = {"name": "SESSION", "value": "tis-session", "domain": "tis.sustech.edu.cn", "path": "/"}

    async def new_page(self):
        page = FakePage(self)
        self.pages.append(page)
        return page

    def on(self, event, handler):
        self.listeners[event] = handler

    def remove_listener(self, event, handler):
        self.listeners.pop(event, None)

    async def cookies(self):
        signed_in = self.browser.headless and any("bb-sso" in url for page in self.pages for url in page.visited)
        blackboard = [{"name": "s_session_id", "value": "bb-session", "domain": "bb.sustech.edu.cn", "path": "/"}] if signed_in else []
        return [self.tis, *blackboard]

    async def storage_state(self):
        return {"cookies": await self.cookies(), "origins": [{"origin": "https://tis.sustech.edu.cn", "localStorage": [{"name": "user", "value": "student"}]}]}

    async def add_init_script(self, script):
        self.init_script = script

    async def close(self):
        self.closed = True


class FakePage:
    def __init__(self, context):
        self.context, self.url, self.visited = context, "about:blank", []
        self._closed = context.browser.headless and context.fail

    def is_closed(self):
        return self._closed

    async def goto(self, url, **options):
        self.visited.append(url)
        self.url = {
            "https://tis.sustech.edu.cn/cas": "https://tis.sustech.edu.cn/authentication/main",
            SERVICES["bb"]["login"]: "https://bb.sustech.edu.cn/webapps/portal/execute/tabs/tabAction",
        }[url]

    async def wait_for_load_state(self, state, timeout=None):
        return None

    async def evaluate(self, script):
        # Only the login window is asked for its user agent; page scrapes are overridden per test.
        return "WindowAgent/1.0" if "navigator.userAgent" in script else []

    async def close(self):
        self._closed = True


def fake_browser_login(monkeypatch):
    import playwright.async_api

    async def ready(page):
        return True

    async def page_storage(page):
        return {"local": {"user": "student"}, "session": {"tab": "1"}}

    fake = FakePlaywright()
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: fake)
    monkeypatch.setattr(CampusService, "_tis_ready", staticmethod(ready))
    monkeypatch.setattr(CampusService, "_page_storage", staticmethod(page_storage))
    return fake


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="浏览器登录仅支持 Windows")
async def test_browser_login_closes_window_after_cas_and_signs_into_blackboard_headlessly(tmp_path, monkeypatch):
    fake = fake_browser_login(monkeypatch)
    service = CampusService(tmp_path)
    await service._run_browser_login()

    window, background = fake.browsers
    assert service.browser_login_state["status"] == "succeeded"
    assert (window.headless, background.headless) == (False, True)
    # The person only ever sees CAS; Blackboard is reached from the session the window just obtained.
    assert window.contexts[0].pages[0].visited == ["https://tis.sustech.edu.cn/cas"]
    assert background.contexts[0].pages[0].visited == [SERVICES["bb"]["login"]]
    assert background.contexts[0].options["storage_state"]["cookies"][0]["name"] == "SESSION"
    # CAS only honours the sign-on session for the user agent that created it.
    assert background.contexts[0].options["user_agent"] == "WindowAgent/1.0"
    assert window.closed and window.contexts[0].closed
    assert background.closed and background.contexts[0].closed
    assert fake.stopped
    assert service._live_context() is None
    state = service._read_state()
    assert {cookie["name"] for cookie in state["cookies"]} == {"SESSION", "s_session_id"}
    assert set(state["storage"]) == {"https://tis.sustech.edu.cn", "https://bb.sustech.edu.cn"}
    assert state["user_agent"] == "WindowAgent/1.0"
    assert service._profile_logged_in() is True
    assert not service.browser_login_status()["phase"]


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="浏览器登录仅支持 Windows")
async def test_browser_login_failure_closes_every_browser_and_keeps_no_session(tmp_path, monkeypatch):
    fake = fake_browser_login(monkeypatch)
    monkeypatch.setattr(FakeContext, "fail", True)
    service = CampusService(tmp_path)
    await service._run_browser_login()

    assert service.browser_login_state["status"] == "failed"
    assert "Blackboard 登录完成前关闭" in service.browser_login_state["error"]
    assert [browser.closed for browser in fake.browsers] == [True, True]
    assert fake.stopped
    assert service._live_context() is None
    assert not (tmp_path / ".campus-session").exists()
    assert service.status()["logged_in"] is False


@pytest.mark.asyncio
@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="需要 playwright")
@pytest.mark.parametrize('fail', [False, True])
async def test_page_read_uses_the_saved_user_agent_and_releases_its_browser(tmp_path, monkeypatch, fail):
    import playwright.async_api

    async def wait_page_content(self, page, campus_service, url):
        page.url = url
        page.visited.append(url)
        if fail:
            raise CampusError('synthetic page failure')
        return "Synthetic course content"

    async def title(self):
        return "Course page"

    async def links(page):
        return []

    async def storage(page):
        return {"local": {}, "session": {}}

    fake = FakePlaywright()
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: fake)
    monkeypatch.setattr(CampusService, "_wait_page_content", wait_page_content)
    monkeypatch.setattr(CampusService, "_page_links", staticmethod(links))
    monkeypatch.setattr(CampusService, "_page_storage", staticmethod(storage))
    monkeypatch.setattr(FakePage, "title", title, raising=False)
    service = CampusService(tmp_path, transport=httpx.MockTransport(lambda request: pytest.fail('Expected the dynamic page browser path')))
    service._write_storage_state({"cookies": [{"name": "session_id", "value": "bb", "domain": "bb.sustech.edu.cn", "path": "/"}], "origins": []}, {}, user_agent="WindowAgent/1.0")
    service._mark_logged_in()

    url = "https://bb.sustech.edu.cn/course/1"
    if fail:
        with pytest.raises(CampusError, match='synthetic page failure'):
            await service.read_page("bb", url)
    else:
        result = await service.read_page("bb", url)
        assert result["text"] == "Synthetic course content"
        assert result["url"] == url

    assert fake.browsers[0].headless is True
    assert fake.browsers[0].contexts[0].options["user_agent"] == "WindowAgent/1.0"
    assert fake.browsers[0].closed and fake.browsers[0].contexts[0].closed
    assert fake.browsers[0].contexts[0].pages[0].is_closed()
    assert fake.stopped
    assert service._live_context() is None
    # A read that re-saves the session keeps the agent the sign-on is bound to.
    assert service._read_state()["user_agent"] == "WindowAgent/1.0"
    assert service.status()["logged_in"] is True
