"""Browser preparation and desktop availability shared by setup and campus login."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def login_problem():
    if sys.platform not in {"win32", "darwin", "linux"}:
        return "校园浏览器登录支持 Windows、macOS 和桌面 Linux。"
    if sys.platform == "linux" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "校园登录需要图形桌面。请在 Linux 桌面或启用 WSLg 的 WSL2 中启动 Navi，再完成 CAS 验证。"
    return ""


def browser_channels():
    # Use the same full browser for visible login and background SSO, including
    # Playwright's new headless mode, so their browser versions stay identical.
    return ("msedge", "chrome", "chromium") if sys.platform == "win32" else ("chrome", "msedge", "chromium")


def launch_arguments(headless, args=None):
    result = list(args or [])
    if not headless and sys.platform == "linux" and not os.environ.get("DISPLAY") and os.environ.get("WAYLAND_DISPLAY"):
        result.append("--ozone-platform=wayland")
    return result


def launch_failure(errors):
    if sys.platform == "linux" and any(
        marker in str(error).lower() for error in errors
        for marker in ("missing dependencies", "error while loading shared libraries", "libglib", "libnss3")
    ):
        return "校园浏览器缺少 Linux 系统库。请在项目目录执行 .venv/bin/python -m playwright install-deps chromium，然后重试。"
    setup = "setup-windows.cmd" if sys.platform == "win32" else "./setup"
    return f"无法启动校园浏览器。请运行 {setup} 准备 Chromium，或安装 Chrome / Edge 后重试。Linux 需要可用的图形桌面。"


def system_browser_installed():
    if sys.platform == "darwin":
        return any((root / app / "Contents/MacOS" / binary).is_file()
                   for root in (Path("/Applications"),)
                   for app, binary in (("Google Chrome.app", "Google Chrome"), ("Microsoft Edge.app", "Microsoft Edge")))
    if sys.platform == "win32":
        return any((Path(root) / relative).is_file()
                   for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
                   if (root := os.environ.get(name))
                   for relative in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"))
    return any(Path(path).is_file() for path in ("/opt/google/chrome/chrome", "/opt/microsoft/msedge/msedge"))


def prepare():
    if system_browser_installed():
        return
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        if Path(playwright.chromium.executable_path).is_file():
            return
    print("正在准备校园登录使用的 Chromium 浏览器...", flush=True)
    subprocess.run([sys.executable, "-m", "playwright", "install", "--no-shell", "chromium"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", required=True)
    parser.parse_args()
    prepare()
