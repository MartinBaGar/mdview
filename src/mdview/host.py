from __future__ import annotations

import os
import shutil
import subprocess
import webbrowser
from pathlib import Path

CHROMIUM_CANDIDATES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "brave",
    "microsoft-edge",
)

FIREFOX_CANDIDATES = (
    "firefox",
    "firefox-esr",
    "librewolf",
)


def runtime_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(xdg) if xdg else Path(f"/tmp/mdview-{os.getuid()}")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _find_binary(candidates: tuple[str, ...]) -> str | None:
    for candidate in candidates:
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def _launch_chromium(binary: str, url: str, gpu: str) -> subprocess.Popen[bytes]:
    profile_dir = runtime_dir() / "mdview-chromium-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        binary,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--app-id=mdview",
        "--class=mdview",
        "--ozone-platform-hint=auto",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-sync",
        "--disable-background-networking",
        "--disable-component-update",
    ]

    env = os.environ.copy()
    if gpu == "discrete":
        env["__NV_PRIME_RENDER_OFFLOAD"] = "1"
        env["__GLX_VENDOR_LIBRARY_NAME"] = "nvidia"
    elif gpu == "integrated":
        env.pop("__NV_PRIME_RENDER_OFFLOAD", None)
        env.pop("__GLX_VENDOR_LIBRARY_NAME", None)

    return subprocess.Popen(
        cmd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _launch_firefox(binary: str, url: str) -> subprocess.Popen[bytes]:
    profile_dir = runtime_dir() / "mdview-firefox-profile"
    chrome_dir = profile_dir / "chrome"
    chrome_dir.mkdir(parents=True, exist_ok=True)

    user_js = profile_dir / "user.js"
    if not user_js.exists():
        user_js.write_text(
            'user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);\n'
            'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n',
            encoding="utf-8",
        )

    user_chrome = chrome_dir / "userChrome.css"
    if not user_chrome.exists():
        user_chrome.write_text(
            "#TabsToolbar, #nav-bar { visibility: collapse !important; }\n",
            encoding="utf-8",
        )

    env = os.environ.copy()
    env.setdefault("MOZ_ENABLE_WAYLAND", "1")

    cmd = [
        binary,
        "--profile",
        str(profile_dir),
        "--no-remote",
        "--new-window",
        url,
    ]
    return subprocess.Popen(
        cmd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def launch_viewer_window(
    port: int,
    token: str,
    browser: str = "auto",
    gpu: str = "auto",
) -> subprocess.Popen[bytes] | None:
    url = f"http://127.0.0.1:{port}/?token={token}"

    if browser == "tab":
        webbrowser.open(url)
        return None

    if browser == "chromium":
        binary = _find_binary(CHROMIUM_CANDIDATES)
        if not binary:
            raise RuntimeError("No Chromium-based browser found in PATH.")
        return _launch_chromium(binary, url, gpu)

    if browser == "firefox":
        binary = _find_binary(FIREFOX_CANDIDATES)
        if not binary:
            raise RuntimeError("No Firefox-based browser found in PATH.")
        return _launch_firefox(binary, url)

    # auto: prefer Chromium --app, fall back to isolated Firefox window
    chromium_bin = _find_binary(CHROMIUM_CANDIDATES)
    if chromium_bin:
        return _launch_chromium(chromium_bin, url, gpu)

    firefox_bin = _find_binary(FIREFOX_CANDIDATES)
    if firefox_bin:
        return _launch_firefox(firefox_bin, url)

    raise RuntimeError("No Chromium or Firefox browser found in PATH.")
