from __future__ import annotations

import argparse
import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from mdview.daemon import run_daemon
from mdview.host import launch_viewer_window, runtime_dir

RPC_SUBCOMMANDS = {"frame", "play", "pause", "pbc", "align", "status", "quit"}

def send_rpc(
    sock_path: Path,
    method: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not sock_path.exists():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2.0)
            client.connect(str(sock_path))
            req = json.dumps({"method": method, "params": params or {}}) + "\n"
            client.sendall(req.encode("utf-8"))
            data = b""
            while not data.endswith(b"\n"):
                chunk = client.recv(4096)
                if not chunk:
                    break
                data += chunk
            return json.loads(data.decode("utf-8")) if data else None
    except OSError:
        sock_path.unlink(missing_ok=True)
        return None


def wait_for_daemon(
    proc: subprocess.Popen[bytes],
    sock_path: Path,
    meta_path: Path,
    log_path: Path,
    timeout: float = 30.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            details = log_path.read_text(encoding="utf-8", errors="replace").strip()
            raise RuntimeError(f"mdview daemon exited early (code {proc.returncode}):\n{details}")
        if meta_path.exists() and send_rpc(sock_path, "ping") is not None:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        time.sleep(0.05)
    raise TimeoutError("Timed out waiting for mdview daemon to start.")

def remove_stale_runtime_files(sock_path: Path, meta_path: Path) -> None:
    """Remove runtime metadata only after confirming no daemon is responding."""
    if send_rpc(sock_path, "ping") is None:
        sock_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)

def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    rdir = runtime_dir()
    sock_path = rdir / "mdview.sock"
    meta_path = rdir / "mdview.json"
    log_path = rdir / "mdview-daemon.log"

    # Internal daemon mode
    if args and args[0] == "--daemon":
        parser = argparse.ArgumentParser(prog="mdview --daemon")
        parser.add_argument("--daemon", action="store_true")
        parser.add_argument("--top", required=True)
        parser.add_argument("--traj", default=None)
        parser.add_argument("--select", default="all")
        parser.add_argument("--offline", action="store_true")
        parser.add_argument(
            "--backend",
            choices=("auto", "mda", "biotite"),
            default="auto",
            help="Structure/trajectory I/O backend (default: auto)",
        )
        ns = parser.parse_args(args)
        asyncio.run(
            run_daemon(
                ns.top,
                ns.traj,
                ns.select,
                offline=ns.offline,
                backend=ns.backend,
            )
        )
        return

    # RPC control subcommands
    if args and args[0] in RPC_SUBCOMMANDS:
        sub = args[0]
        if sub == "frame":
            if len(args) < 2:
                sys.exit("Usage: mdview frame <index>")
            resp = send_rpc(sock_path, "frame", {"frame_idx": int(args[1])})
        elif sub == "play":
            fps = float(args[1]) if len(args) > 1 else 30.0
            resp = send_rpc(sock_path, "play", {"fps": fps})
        elif sub == "pbc":
            mode = args[1] if len(args) > 1 else "unwrap"
            resp = send_rpc(sock_path, "pbc", {"mode": mode})
        elif sub == "align":
            if len(args) < 2:
                sys.exit('Usage: mdview align "<selection>" | off')
            resp = send_rpc(sock_path, "align", {"selection": args[1]})
        else:
            resp = send_rpc(sock_path, sub)

        if resp is None:
            sys.exit("No active mdview daemon running.")
        print(json.dumps(resp, indent=2))
        return

    # Primary viewer launch: `mdview <top> [traj]`
    parser = argparse.ArgumentParser(
        prog="mdview",
        description="Local-first Mol* molecular dynamics visualization studio",
    )
    parser.add_argument("top", help="Topology/structure file (.gro, .pdb, .tpr, .psf, .cif)")
    parser.add_argument("traj", nargs="?", default=None, help="Trajectory file (.xtc, .trr, .dcd)")
    parser.add_argument("--select", default="all", help="MDAnalysis selection string (default: all)")
    parser.add_argument(
        "--browser",
        choices=("auto", "chromium", "firefox", "tab"),
        default="auto",
        help="Browser host mode (default: auto)",
    )
    parser.add_argument(
        "--gpu",
        choices=("auto", "discrete", "integrated"),
        default="auto",
        help="GPU selection on hybrid PRIME systems",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Block outbound browser fetches (RCSB/AlphaFold/Zenodo) via CSP",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "mda", "biotite"),
        default="auto",
        help="Structure/trajectory I/O backend (default: auto)",
    )
    parser.add_argument("--no-browser", action="store_true", help="Start daemon without opening window")
    ns = parser.parse_args(args)

    top_abs = str(Path(ns.top).resolve())
    traj_abs = str(Path(ns.traj).resolve()) if ns.traj else None

    # Reuse running daemon + window if already active
    if send_rpc(sock_path, "ping") is not None:
        resp = send_rpc(
            sock_path,
            "load",
            {
                "top": top_abs,
                "traj": traj_abs,
                "selection": ns.select,
                "backend": ns.backend,
            },
        )
        if resp and resp.get("ok"):
            print(f"Loaded into active mdview session: {resp['result']['title']}")
            return

    remove_stale_runtime_files(sock_path, meta_path)

    cmd = [sys.executable, "-m", "mdview.cli", "--daemon", "--top", top_abs, "--select", ns.select]
    if traj_abs:
        cmd.extend(["--traj", traj_abs])
    cmd.extend(["--backend", ns.backend])
    if ns.offline:
        cmd.append("--offline")

    with open(log_path, "wb") as log_file:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=log_file,
            start_new_session=True,
        )

    meta = wait_for_daemon(proc, sock_path, meta_path, log_path)
    if not ns.no_browser:
        launch_viewer_window(port=meta["port"], token=meta["token"], browser=ns.browser, gpu=ns.gpu)
    print(f"mdview running on http://127.0.0.1:{meta['port']} (PID {meta['pid']})")


if __name__ == "__main__":
    main()
