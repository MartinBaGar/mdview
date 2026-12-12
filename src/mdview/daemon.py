from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import struct
from collections import OrderedDict
from pathlib import Path
from typing import Any

import MDAnalysis as mda
import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from mdview.host import runtime_dir

MSG_TYPE_FRAME = 1
HEADER_STRUCT = struct.Struct("<IId9f")  # msg_type(u32), frame_idx(u32), time_ps(f64), box(9*f32)
STATIC_DIR = Path(__file__).resolve().parent / "static"


class FrameCache:
    """Memory-bounded LRU cache for packed SoA binary trajectory frames."""

    def __init__(self, max_bytes: int = 512 * 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        self._store: OrderedDict[int, bytes] = OrderedDict()
        self._current_bytes = 0

    def get(self, frame_idx: int) -> bytes | None:
        payload = self._store.get(frame_idx)
        if payload is not None:
            self._store.move_to_end(frame_idx)
        return payload

    def put(self, frame_idx: int, payload: bytes) -> None:
        if frame_idx in self._store:
            self._current_bytes -= len(self._store.pop(frame_idx))
        while self._current_bytes + len(payload) > self.max_bytes and self._store:
            _, evicted = self._store.popitem(last=False)
            self._current_bytes -= len(evicted)
        self._store[frame_idx] = payload
        self._current_bytes += len(payload)

    def clear(self) -> None:
        self._store.clear()
        self._current_bytes = 0


def _universe_to_mmcif(atoms: mda.AtomGroup, title: str) -> str:
    """Serialize frame-0 coordinates and topology metadata as mmCIF without PDB column limits."""
    n = len(atoms)
    positions = np.asarray(atoms.positions, dtype=np.float32)

    if hasattr(atoms, "elements") and len(atoms.elements) == n:
        elements = [el.strip().upper() or "C" for el in atoms.elements]
    else:
        elements = [name.strip()[0].upper() if name.strip() else "C" for name in atoms.names]

    names = [name.strip() or "CA" for name in atoms.names]
    resnames = [res.strip() or "UNK" for res in atoms.resnames]
    resids = atoms.resids
    segids = [seg.strip() or "A" for seg in atoms.segids]

    lines = [
        f"data_{title.replace(' ', '_')}",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_seq_id",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
    ]
    append = lines.append
    for i in range(n):
        x, y, z = positions[i]
        append(
            f"ATOM {i + 1} {elements[i]} {names[i]} {resnames[i]} "
            f"{segids[i]} {int(resids[i])} {x:.3f} {y:.3f} {z:.3f} 1.00 0.00"
        )
    return "\n".join(lines) + "\n"


class SimulationState:
    def __init__(self) -> None:
        self.universe: mda.Universe | None = None
        self.atoms: mda.AtomGroup | None = None
        self.title: str = "empty"
        self.selection: str = "all"
        self.topology_cif: str = ""
        self.current_frame: int = 0
        self.playing: bool = False
        self.fps: float = 30.0
        self.cache = FrameCache()
        self.clients: set[WebSocket] = set()
        self.in_flight: dict[WebSocket, int] = {}
        self.lock = asyncio.Lock()

    def load(self, top_path: str, traj_path: str | None = None, selection: str = "all") -> dict[str, Any]:
        top = str(Path(top_path).resolve())
        if traj_path:
            traj = str(Path(traj_path).resolve())
            u = mda.Universe(top, traj)
            title = f"{Path(top).name} + {Path(traj).name}"
        else:
            u = mda.Universe(top)
            title = Path(top).name

        ag = u.select_atoms(selection) if selection and selection != "all" else u.atoms
        if len(ag) == 0:
            raise ValueError(f"Selection '{selection}' matched 0 atoms.")

        u.trajectory[0]
        self.universe = u
        self.atoms = ag
        self.title = title
        self.selection = selection
        self.current_frame = 0
        self.playing = False
        self.cache.clear()
        self.topology_cif = _universe_to_mmcif(ag, Path(top).stem)
        return self.status()

    def pack_frame(self, frame_idx: int) -> bytes:
        if self.universe is None or self.atoms is None:
            raise RuntimeError("No structure loaded.")

        n_frames = len(self.universe.trajectory)
        idx = max(0, min(frame_idx, n_frames - 1))
        cached = self.cache.get(idx)
        if cached is not None:
            self.current_frame = idx
            return cached

        ts = self.universe.trajectory[idx]
        self.current_frame = idx
        time_ps = float(getattr(ts, "time", idx * getattr(ts, "dt", 1.0)))

        if ts.triclinic_dimensions is not None:
            box = np.asarray(ts.triclinic_dimensions, dtype=np.float32).reshape(9)
        else:
            box = np.zeros(9, dtype=np.float32)

        pos = np.asarray(self.atoms.positions, dtype=np.float32)
        soa = np.ascontiguousarray(pos.T, dtype=np.float32)

        header = HEADER_STRUCT.pack(MSG_TYPE_FRAME, idx, time_ps, *box.tolist())
        payload = header + soa.tobytes()
        self.cache.put(idx, payload)
        return payload

    def status(self) -> dict[str, Any]:
        if self.universe is None or self.atoms is None:
            return {"loaded": False}
        return {
            "loaded": True,
            "title": self.title,
            "n_atoms": len(self.atoms),
            "n_frames": len(self.universe.trajectory),
            "current_frame": self.current_frame,
            "playing": self.playing,
            "fps": self.fps,
            "selection": self.selection,
        }

    async def broadcast_frame(self, frame_idx: int, force: bool = False) -> None:
        if self.universe is None:
            return
        async with self.lock:
            payload = self.pack_frame(frame_idx)

        stale: list[WebSocket] = []
        for ws in list(self.clients):
            pending = self.in_flight.get(ws, 0)
            if pending >= 3 and not force:
                continue
            try:
                await ws.send_bytes(payload)
                self.in_flight[ws] = pending + 1
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.clients.discard(ws)
            self.in_flight.pop(ws, None)

    async def broadcast_json(self, msg: dict[str, Any]) -> None:
        text = json.dumps(msg)
        stale: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.clients.discard(ws)
            self.in_flight.pop(ws, None)


def create_app(
    state: SimulationState,
    expected_token: str,
    port: int,
    offline: bool,
    stop_event: asyncio.Event,
) -> FastAPI:
    app = FastAPI(title="mdview daemon")
    expected_origin = f"http://127.0.0.1:{port}"

    def verify_token(provided: str) -> None:
        if not secrets.compare_digest(provided, expected_token):
            raise HTTPException(status_code=403, detail="Invalid session token")

    @app.get("/api/topology")
    async def get_topology(token: str = Query(...)) -> JSONResponse:
        verify_token(token)
        if state.universe is None or state.atoms is None:
            raise HTTPException(status_code=404, detail="No topology loaded")
        dt_ps = float(getattr(state.universe.trajectory, "dt", 1.0))
        return JSONResponse(
            {
                "n_atoms": len(state.atoms),
                "n_frames": len(state.universe.trajectory),
                "dt_ps": dt_ps,
                "title": state.title,
                "cif": state.topology_cif,
            }
        )

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket, token: str = Query(...)) -> None:
        origin = ws.headers.get("origin")
        if origin is not None and origin != expected_origin:
            await ws.close(code=1008)
            return
        if not secrets.compare_digest(token, expected_token):
            await ws.close(code=1008)
            return

        await ws.accept()
        state.clients.add(ws)
        state.in_flight[ws] = 0

        try:
            if state.universe is not None:
                await state.broadcast_frame(state.current_frame, force=True)

            while True:
                raw = await ws.receive_text()
                msg = json.loads(raw)
                mtype = msg.get("type")
                if mtype == "ack":
                    state.in_flight[ws] = max(0, state.in_flight.get(ws, 1) - 1)
                elif mtype == "seek":
                    state.playing = False
                    state.in_flight[ws] = 0
                    await state.broadcast_frame(int(msg.get("frame_idx", 0)), force=True)
                    await state.broadcast_json({"type": "state", "playing": False})
                elif mtype == "play":
                    state.fps = float(msg.get("fps", state.fps))
                    state.playing = True
                    await state.broadcast_json({"type": "state", "playing": True})
                elif mtype == "pause":
                    state.playing = False
                    await state.broadcast_json({"type": "state", "playing": False})
        except WebSocketDisconnect:
            pass
        finally:
            state.clients.discard(ws)
            state.in_flight.pop(ws, None)

    if STATIC_DIR.exists():
        assets_dir = STATIC_DIR / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        @app.get("/")
        async def index() -> FileResponse:
            resp = FileResponse(STATIC_DIR / "index.html")
            if offline:
                resp.headers["Content-Security-Policy"] = (
                    "default-src 'self'; "
                    f"connect-src 'self' ws://127.0.0.1:{port}; "
                    "img-src 'self' data: blob:; "
                    "style-src 'self' 'unsafe-inline'; "
                    "script-src 'self';"
                )
            return resp

    return app


async def handle_rpc_command(
    state: SimulationState, cmd: dict[str, Any], stop_event: asyncio.Event
) -> dict[str, Any]:
    method = cmd.get("method")
    params = cmd.get("params", {})

    if method == "ping":
        return {"ok": True, "pid": os.getpid()}
    if method == "status":
        return {"ok": True, "result": state.status()}
    if method == "load":
        info = state.load(
            top_path=params["top"],
            traj_path=params.get("traj"),
            selection=params.get("selection", "all"),
        )
        await state.broadcast_json({"type": "reload"})
        return {"ok": True, "result": info}
    if method == "frame":
        state.playing = False
        idx = int(params["frame_idx"])
        await state.broadcast_frame(idx, force=True)
        await state.broadcast_json({"type": "state", "playing": False})
        return {"ok": True, "result": state.status()}
    if method == "play":
        state.fps = float(params.get("fps", state.fps))
        state.playing = True
        await state.broadcast_json({"type": "state", "playing": True})
        return {"ok": True, "result": state.status()}
    if method == "pause":
        state.playing = False
        await state.broadcast_json({"type": "state", "playing": False})
        return {"ok": True, "result": state.status()}
    if method == "quit":
        stop_event.set()
        return {"ok": True}

    return {"ok": False, "error": f"Unknown RPC method: {method}"}


async def run_unix_rpc_server(
    sock_path: Path, state: SimulationState, stop_event: asyncio.Event
) -> asyncio.AbstractServer:
    if sock_path.exists():
        sock_path.unlink()

    async def client_cb(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await reader.readline()
            if not line:
                return
            req = json.loads(line.decode("utf-8"))
            resp = await handle_rpc_command(state, req, stop_event)
            writer.write((json.dumps(resp) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            err = {"ok": False, "error": str(exc)}
            writer.write((json.dumps(err) + "\n").encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_unix_server(client_cb, path=str(sock_path))
    os.chmod(sock_path, 0o600)
    return server


async def playback_loop(state: SimulationState, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        if state.playing and state.universe is not None and len(state.universe.trajectory) > 1:
            n_frames = len(state.universe.trajectory)
            next_idx = (state.current_frame + 1) % n_frames
            await state.broadcast_frame(next_idx, force=False)
            await asyncio.sleep(1.0 / max(1.0, state.fps))
        else:
            await asyncio.sleep(0.03)


async def run_daemon(
    top_path: str,
    traj_path: str | None,
    selection: str,
    offline: bool = False,
) -> None:
    rdir = runtime_dir()
    sock_path = rdir / "mdview.sock"
    meta_path = rdir / "mdview.json"
    token = secrets.token_urlsafe(24)

    state = SimulationState()
    state.load(top_path, traj_path, selection=selection)

    # Bind ephemeral loopback port before constructing FastAPI routes
    tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_sock.bind(("127.0.0.1", 0))
    tcp_sock.listen(128)
    port = tcp_sock.getsockname()[1]

    stop_event = asyncio.Event()
    app = create_app(state, token, port, offline, stop_event)
    rpc_server = await run_unix_rpc_server(sock_path, state, stop_event)

    meta_payload = json.dumps(
        {
            "pid": os.getpid(),
            "port": port,
            "token": token,
            "sock": str(sock_path),
        }
    )
    meta_path.write_text(meta_payload, encoding="utf-8")
    os.chmod(meta_path, 0o600)

    config = uvicorn.Config(app, log_level="warning", loop="asyncio")
    uv_server = uvicorn.Server(config)

    async def serve_http() -> None:
        await uv_server.serve(sockets=[tcp_sock])

    http_task = asyncio.create_task(serve_http())
    play_task = asyncio.create_task(playback_loop(state, stop_event))

    try:
        await stop_event.wait()
    finally:
        uv_server.should_exit = True
        play_task.cancel()
        rpc_server.close()
        await rpc_server.wait_closed()
        await http_task
        sock_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
