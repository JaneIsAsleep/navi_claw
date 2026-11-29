import json
import os
import stat
from types import SimpleNamespace

import pytest

from navi import campus_browser, campus_session
from navi.campus import CampusService


@pytest.mark.parametrize("platform,display,wayland,supported", [
    ("win32", "", "", True), ("darwin", "", "", True),
    ("linux", ":0", "", True), ("linux", "", "wayland-0", True),
    ("linux", "", "", False), ("freebsd", "", "", False),
])
def test_desktop_capability_and_explanation(tmp_path, monkeypatch, platform, display, wayland, supported):
    monkeypatch.setattr(campus_browser.sys, "platform", platform)
    monkeypatch.setenv("DISPLAY", display)
    monkeypatch.setenv("WAYLAND_DISPLAY", wayland)
    status = CampusService(tmp_path).status()
    assert status["browser_login_supported"] is supported
    assert bool(status["browser_login_error"]) is not supported
    assert ("--ozone-platform=wayland" in campus_browser.launch_arguments(False)) == (platform == "linux" and not display and bool(wayland))
    assert campus_browser.launch_arguments(True) == []


@pytest.mark.asyncio
async def test_headless_linux_login_fails_before_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(campus_browser.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    service = CampusService(tmp_path)
    await service._run_browser_login()
    assert service.browser_login_state["status"] == "failed"
    assert "图形桌面" in service.browser_login_state["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
async def test_missing_system_browsers_fall_back_to_bundled_chromium(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(campus_browser.sys, "platform", platform)
    calls = []
    sentinel = object()

    async def launch(**options):
        calls.append(options)
        if options["channel"] != "chromium":
            raise RuntimeError("Browser is not installed")
        return sentinel

    fake = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    assert await CampusService(tmp_path)._launch_browser(fake, True) is sentinel
    assert [call["channel"] for call in calls] == list(campus_browser.browser_channels())
    assert all(call["headless"] for call in calls)


def test_missing_linux_libraries_give_an_actionable_install_command(monkeypatch):
    monkeypatch.setattr(campus_browser.sys, "platform", "linux")
    assert "install-deps chromium" in campus_browser.launch_failure([RuntimeError("error while loading shared libraries: libnss3.so")])


def test_posix_session_is_encrypted_and_survives_a_new_service(tmp_path):
    service = CampusService(tmp_path)
    raw = json.dumps({"cookies": [{"name": "SESSION", "value": "synthetic-cookie", "domain": "tis.sustech.edu.cn"}]}).encode()
    payload = campus_session.protect(raw)
    assert b"synthetic-cookie" not in payload
    assert campus_session.unprotect(payload) == raw
    service.session_path.write_bytes(payload)
    assert CampusService(tmp_path)._read_session()[0]["value"] == "synthetic-cookie"
    if os.name != "nt":
        key = campus_session.user_key_directory() / "campus-session.key"
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
        assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("damage", ["corrupt", "missing_key", "invalid_key"])
def test_unreadable_session_does_not_leave_a_false_logged_in_marker(tmp_path, damage):
    service = CampusService(tmp_path)
    payload = campus_session.protect(b'{"cookies":[{"name":"SESSION","value":"synthetic"}]}')
    service.session_path.write_bytes(payload)
    service._mark_logged_in()
    key = campus_session.user_key_directory() / "campus-session.key"
    if damage == "corrupt":
        service.session_path.write_bytes(payload[:-8] + b"tampered")
    elif damage == "missing_key":
        key.unlink()
    else:
        key.write_bytes(b"invalid key")
    assert service.status()["logged_in"] is False
    if damage == "missing_key":
        assert not key.exists()


def test_legacy_plaintext_session_is_migrated(tmp_path):
    service = CampusService(tmp_path)
    service.session_path.write_text('[{"name":"SESSION","value":"legacy-secret"}]', encoding="utf-8")
    assert service._read_session()[0]["value"] == "legacy-secret"
    assert b"legacy-secret" not in service.session_path.read_bytes()
    assert CampusService(tmp_path)._read_session()[0]["value"] == "legacy-secret"


@pytest.mark.asyncio
async def test_context_failure_closes_launched_browser(tmp_path, monkeypatch):
    closed = []

    async def new_context(**options):
        raise RuntimeError("context failure")

    async def close():
        closed.append(True)

    async def launch(*args):
        return SimpleNamespace(new_context=new_context, close=close)

    service = CampusService(tmp_path)
    monkeypatch.setattr(service, "_launch_browser", launch)
    with pytest.raises(RuntimeError, match="context failure"):
        await service._browser_context(None, True)
    assert closed == [True]
