from __future__ import annotations

import math
import struct
from typing import Any, Mapping

MAX_ATTACH_BYTES = 512 * 1024 * 1024
MSG_TYPE_FRAME = 1

FRAME_HEADER_STRUCT = struct.Struct("<IId9f")
FRAME_HEADER_BYTES = FRAME_HEADER_STRUCT.size

RPC_METHODS = frozenset(
    {
        "ping",
        "status",
        "load",
        "frame",
        "play",
        "pause",
        "pbc",
        "align",
        "quit",
    }
)


class ProtocolError(ValueError):
    """Raised when a protocol message or parameter is invalid."""


def frame_payload_bytes(n_atoms: int) -> int:
    if not isinstance(n_atoms, int) or n_atoms < 0:
        raise ProtocolError("n_atoms must be a non-negative integer")
    return FRAME_HEADER_BYTES + n_atoms * 3 * 4


def validate_frame_index(frame_idx: Any, n_frames: int) -> int:
    if not isinstance(n_frames, int) or n_frames <= 0:
        raise ProtocolError("n_frames must be a positive integer")

    if isinstance(frame_idx, bool):
        raise ProtocolError("frame_idx must be an integer")

    try:
        value = int(frame_idx)
    except (TypeError, ValueError) as exc:
        raise ProtocolError("frame_idx must be an integer") from exc

    return max(0, min(value, n_frames - 1))


def validate_fps(value: Any, default: float = 30.0) -> float:
    if value is None:
        value = default

    if isinstance(value, bool):
        raise ProtocolError("fps must be a number")

    try:
        fps = float(value)
    except (TypeError, ValueError) as exc:
        raise ProtocolError("fps must be a number") from exc

    if not math.isfinite(fps) or fps <= 0.0:
        raise ProtocolError("fps must be finite and greater than zero")

    if fps > 1000.0:
        raise ProtocolError("fps must not exceed 1000")

    return fps


def validate_rpc_request(request: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    if not isinstance(request, Mapping):
        raise ProtocolError("RPC request must be an object")

    method = request.get("method")
    if not isinstance(method, str) or not method:
        raise ProtocolError("RPC request requires a method")

    if method not in RPC_METHODS:
        raise ProtocolError(f"Unknown RPC method: {method}")

    params = request.get("params", {})
    if params is None:
        params = {}

    if not isinstance(params, dict):
        raise ProtocolError("RPC params must be an object")

    return method, params
