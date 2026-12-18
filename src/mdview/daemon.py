from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import socket
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi import WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from mdview.host import runtime_dir
from mdview.sources import StructureSource, open_structure_source
from mdview.protocol import (
    FRAME_HEADER_STRUCT,
    MAX_ATTACH_BYTES,
    MSG_TYPE_FRAME,
    ProtocolError,
    validate_fps,
    validate_frame_index,
    validate_rpc_request,
)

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


@dataclass
class AttachedSource:
    source_id: str
    filename: str
    path: Path
    source: StructureSource


class SimulationState:
    def __init__(self) -> None:
        self.source: StructureSource | None = None
        self.topology_cif: str = ""
        self.current_frame: int = 0
        self.playing: bool = False
        self.fps: float = 30.0
        self.cache = FrameCache()
        self.clients: set[WebSocket] = set()
        self.in_flight: dict[WebSocket, int] = {}
        self.lock = asyncio.Lock()
        self.attachments: OrderedDict[str, AttachedSource] = OrderedDict()
        self.attachment_dir: Path | None = None

    def load(
        self,
        top_path: str,
        traj_path: str | None = None,
        selection: str = "all",
        backend: str = "auto",
    ) -> dict[str, Any]:
        src = open_structure_source(
            top_path,
            traj_path=traj_path,
            selection=selection,
            backend=backend,
        )
        self.source = src
        self.current_frame = 0
        self.playing = False
        self.cache.clear()
        self.topology_cif = src.to_mmcif()
        return self.status()

    def attach_mmcif(self, filename: str, data: bytes) -> dict[str, Any]:
        if not data:
            raise ValueError("The attached mmCIF document is empty")
        if len(data) > MAX_ATTACH_BYTES:
            raise ValueError(
                f"The attached document exceeds {MAX_ATTACH_BYTES} bytes"
            )

        safe_name = Path(filename or "attached.mmcif").name
        if not safe_name or safe_name in {".", ".."}:
            safe_name = "attached.mmcif"
        if not safe_name.lower().endswith((".cif", ".mmcif")):
            safe_name = f"{safe_name}.mmcif"

        if self.attachment_dir is None:
            self.attachment_dir = (
                runtime_dir() / f"mdview-attachments-{os.getpid()}"
            )
            self.attachment_dir.mkdir(
                mode=0o700,
                parents=True,
                exist_ok=True,
            )

        source_id = f"attach-{secrets.token_hex(8)}"
        path = self.attachment_dir / f"{source_id}.mmcif"
        path.write_bytes(data)

        try:
            source = open_structure_source(
                str(path),
                selection="all",
                backend="mda",
            )
            source.title = safe_name
        except Exception as exc:
            path.unlink(missing_ok=True)
            raise ValueError(f"Could not parse attached mmCIF: {exc}") from exc

        attached = AttachedSource(
            source_id=source_id,
            filename=safe_name,
            path=path,
            source=source,
        )
        self.attachments[source_id] = attached
        return self._attachment_status(attached)

    @staticmethod
    def _attachment_status(attached: AttachedSource) -> dict[str, Any]:
        source = attached.source
        return {
            "source_id": attached.source_id,
            "filename": attached.filename,
            "title": source.title,
            "n_atoms": source.n_atoms,
            "n_frames": source.n_frames,
            "n_bonds": source.n_bonds,
            "current_frame": 0,
            "selection": source.selection,
        }

    def close_attachments(self) -> None:
        self.attachments.clear()
        if self.attachment_dir is None:
            return

        with contextlib.suppress(OSError):
            for path in self.attachment_dir.glob("*"):
                path.unlink()
        with contextlib.suppress(OSError):
            self.attachment_dir.rmdir()
        self.attachment_dir = None

    def pack_frame(self, frame_idx: int) -> bytes:
        if self.source is None:
            raise RuntimeError("No structure loaded.")

        idx = max(0, min(frame_idx, self.source.n_frames - 1))
        cached = self.cache.get(idx)
        if cached is not None:
            self.current_frame = idx
            return cached

        time_ps, box_3x3, pos = self.source.get_frame(idx)
        self.current_frame = idx

        box_flat = np.asarray(box_3x3, dtype=np.float32).reshape(9)
        soa = np.ascontiguousarray(pos.T, dtype=np.float32)
        header = FRAME_HEADER_STRUCT.pack(
            MSG_TYPE_FRAME,
            idx,
            time_ps,
            *box_flat.tolist(),
        )

        payload = header + soa.tobytes()
        self.cache.put(idx, payload)
        return payload

    def status(self) -> dict[str, Any]:
        attachments = [
            self._attachment_status(item)
            for item in self.attachments.values()
        ]

        if self.source is None:
            if not attachments:
                return {"loaded": False}
            return {
                "loaded": False,
                "managed_sources": len(attachments),
                "attachments": attachments,
            }

        return {
            "loaded": True,
            "managed_sources": 1 + len(attachments),
            "title": self.source.title,
            "n_atoms": self.source.n_atoms,
            "n_frames": self.source.n_frames,
            "n_bonds": self.source.n_bonds,
            "current_frame": self.current_frame,
            "playing": self.playing,
            "fps": self.fps,
            "selection": self.source.selection,
            "unwrap": self.source.unwrap,
            "align": self.source.align_selection,
            "attachments": attachments,
        }

    async def broadcast_frame(self, frame_idx: int, force: bool = False) -> None:
        async with self.lock:
            if self.source is None:
                return
            payload = await asyncio.to_thread(self.pack_frame, frame_idx)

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

    async def close_clients(self) -> None:
        clients = list(self.clients)
        self.clients.clear()
        self.in_flight.clear()

        for ws in clients:
            with contextlib.suppress(Exception):
                await ws.close(code=1001, reason="mdview daemon shutting down")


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
        if state.source is None:
            raise HTTPException(status_code=404, detail="No topology loaded")
        return JSONResponse(
            {
                "n_atoms": state.source.n_atoms,
                "n_frames": state.source.n_frames,
                "dt_ps": state.source.dt_ps,
                "title": state.source.title,
                "cif": state.topology_cif,
            }
        )

    @app.get("/api/status")
    async def get_status(token: str = Query(...)) -> JSONResponse:
        verify_token(token)
        return JSONResponse(state.status())

    @app.post("/api/attach")
    async def attach_structure(
        request: Request,
        token: str = Query(...),
        filename: str | None = Header(
            default=None,
            alias="X-Mdview-Filename",
        ),
    ) -> JSONResponse:
        verify_token(token)

        origin = request.headers.get("origin")
        if origin is not None and origin != expected_origin:
            raise HTTPException(
                status_code=403,
                detail="Origin is not allowed",
            )

        data = await request.body()
        try:
            result = await asyncio.to_thread(
                state.attach_mmcif,
                filename or "attached.mmcif",
                data,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return JSONResponse({"ok": True, "result": result})

    @app.websocket("/ws")
    async def websocket_endpoint(
        ws: WebSocket,
        token: str = Query(...),
    ) -> None:
        origin = ws.headers.get("origin")
        if origin != expected_origin:
            await ws.close(code=1008)
            return
        if not secrets.compare_digest(token, expected_token):
            await ws.close(code=1008)
            return

        await ws.accept()
        state.clients.add(ws)
        state.in_flight[ws] = 0

        try:
            async with state.lock:
                if state.source is not None:
                    payload = await asyncio.to_thread(
                        state.pack_frame,
                        state.current_frame,
                    )
                else:
                    payload = None

            if payload is not None:
                await ws.send_bytes(payload)
                state.in_flight[ws] = 1

            while True:
                raw = await ws.receive_text()
                msg = json.loads(raw)
                mtype = msg.get("type")

                if mtype == "ack":
                    state.in_flight[ws] = max(
                        0,
                        state.in_flight.get(ws, 1) - 1,
                    )
                elif mtype == "seek":
                    if state.source is None:
                        continue
                    try:
                        frame_idx = validate_frame_index(
                            msg.get("frame_idx"),
                            state.source.n_frames,
                        )
                    except ProtocolError:
                        await ws.send_json(
                            {
                                "type": "error",
                                "error": "Invalid frame index",
                            }
                        )
                        continue

                    state.playing = False
                    state.in_flight[ws] = 0
                    await state.broadcast_frame(frame_idx, force=True)
                    await state.broadcast_json(
                        {"type": "state", "playing": False}
                    )
                elif mtype == "play":
                    try:
                        state.fps = validate_fps(
                            msg.get("fps"),
                            state.fps,
                        )
                    except ProtocolError:
                        await ws.send_json(
                            {
                                "type": "error",
                                "error": "Invalid playback speed",
                            }
                        )
                        continue

                    state.playing = True
                    await state.broadcast_json(
                        {
                            "type": "state",
                            "playing": True,
                            "fps": state.fps,
                        }
                    )
                elif mtype == "pause":
                    state.playing = False
                    await state.broadcast_json(
                        {"type": "state", "playing": False}
                    )
        except WebSocketDisconnect:
            return
        except Exception as exc:
            print(f"[mdview] websocket error: {exc}", flush=True)
        finally:
            state.clients.discard(ws)
            state.in_flight.pop(ws, None)

    if STATIC_DIR.exists():
        @app.middleware("http")
        async def security_headers(request, call_next):
            response = await call_next(request)
            if offline:
                response.headers["Content-Security-Policy"] = (
                    "default-src 'self'; "
                    f"connect-src 'self' ws://127.0.0.1:{port}; "
                    "img-src 'self' data: blob:; "
                    "style-src 'self' 'unsafe-inline'; "
                    "script-src 'self';"
                )
            return response

        app.mount(
            "/",
            StaticFiles(directory=STATIC_DIR, html=True),
            name="static",
        )

    return app


async def handle_rpc_command(
    state: SimulationState,
    cmd: dict[str, Any],
    stop_event: asyncio.Event,
) -> dict[str, Any]:
    try:
        method, params = validate_rpc_request(cmd)
    except ProtocolError as exc:
        return {"ok": False, "error": str(exc)}

    if method == "ping":
        return {"ok": True, "pid": os.getpid()}

    if method == "status":
        return {"ok": True, "result": state.status()}

    if method == "load":
        info = state.load(
            top_path=params["top"],
            traj_path=params.get("traj"),
            selection=params.get("selection", "all"),
            backend=params.get("backend", "auto"),
        )
        await state.broadcast_json({"type": "reload"})
        return {"ok": True, "result": info}

    if method == "pbc":
        if state.source is None:
            return {"ok": False, "error": "No structure loaded"}
        mode = str(params.get("mode", "unwrap")).lower()
        if mode not in ("unwrap", "off"):
            return {
                "ok": False,
                "error": f"Invalid pbc mode: {mode} (use 'unwrap' or 'off')",
            }
        async with state.lock:
            state.source.set_unwrap(mode == "unwrap")
            state.cache.clear()
        await state.broadcast_json({"type": "clear_cache"})
        await state.broadcast_frame(state.current_frame, force=True)
        return {"ok": True, "result": state.status()}

    if method == "align":
        if state.source is None:
            return {"ok": False, "error": "No structure loaded"}
        sel = params.get("selection")
        async with state.lock:
            state.source.set_align(sel)
            state.cache.clear()
        await state.broadcast_json({"type": "clear_cache"})
        await state.broadcast_frame(state.current_frame, force=True)
        return {"ok": True, "result": state.status()}

    if method == "frame":
        if state.source is None:
            return {"ok": False, "error": "No structure loaded"}
        state.playing = False
        idx = validate_frame_index(
            params.get("frame_idx"),
            state.source.n_frames,
        )
        await state.broadcast_frame(idx, force=True)
        await state.broadcast_json({"type": "state", "playing": False})
        return {"ok": True, "result": state.status()}

    if method == "play":
        try:
            fps = validate_fps(params.get("fps"), state.fps)
        except ProtocolError as exc:
            return {"ok": False, "error": str(exc)}

        state.fps = fps
        state.playing = True
        await state.broadcast_json(
            {
                "type": "state",
                "playing": True,
                "fps": state.fps,
            }
        )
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
    sock_path: Path,
    state: SimulationState,
    stop_event: asyncio.Event,
) -> asyncio.AbstractServer:
    if sock_path.exists():
        sock_path.unlink()

    async def client_cb(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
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

    server = await asyncio.start_unix_server(
        client_cb,
        path=str(sock_path),
    )
    os.chmod(sock_path, 0o600)
    return server


async def playback_loop(
    state: SimulationState,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            if (
                state.playing
                and state.source is not None
                and state.source.n_frames > 1
            ):
                n_frames = state.source.n_frames
                next_idx = (state.current_frame + 1) % n_frames
                await state.broadcast_frame(next_idx, force=False)
                await asyncio.sleep(1.0 / max(1.0, state.fps))
            else:
                await asyncio.sleep(0.03)
        except Exception as exc:
            print(f"[mdview] playback error: {exc}", flush=True)
            state.playing = False
            await asyncio.sleep(0.1)


async def run_daemon(
    top_path: str,
    traj_path: str | None,
    selection: str,
    offline: bool = False,
    backend: str = "auto",
) -> None:
    rdir = runtime_dir()
    sock_path = rdir / "mdview.sock"
    meta_path = rdir / "mdview.json"
    token = secrets.token_urlsafe(24)

    state = SimulationState()
    state.load(
        top_path,
        traj_path,
        selection=selection,
        backend=backend,
    )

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
        state.playing = False
        uv_server.should_exit = True
        play_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await play_task
        await state.close_clients()
        state.close_attachments()
        rpc_server.close()
        await rpc_server.wait_closed()
        await http_task
        tcp_sock.close()
        sock_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
