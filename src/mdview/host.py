from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

BROWSER_CANDIDATES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "brave",
    "microsoft-edge",
)


def runtime_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(xdg) if xdg else Path(f"/tmp/mdview-{os.getuid()}")
    base.mkdir(parents=True, exist_ok=True)
    return base


def find_chromium_binary() -> str:
    for candidate in BROWSER_CANDIDATES:
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    raise RuntimeError(
        "No Chromium-based browser found in PATH. Install `chromium` or `google-chrome`."
    )


def launch_chromium_app(port: int, token: str, gpu: str = "auto") -> subprocess.Popen[bytes]:
    binary = find_chromium_binary()
    profile_dir = runtime_dir() / "mdview-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    url = f"http://127.0.0.1:{port}/?token={token}"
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
