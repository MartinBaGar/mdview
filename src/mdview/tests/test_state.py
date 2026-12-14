from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

import numpy as np

from mdview.daemon import FrameCache, SimulationState, handle_rpc_command
from mdview.protocol import (
    FRAME_HEADER_BYTES,
    FRAME_HEADER_STRUCT,
    MSG_TYPE_FRAME,
    frame_payload_bytes,
)
from mdview.sources import StructureSource


class FakeSource(StructureSource):
    """Small deterministic source used to test daemon state without real files."""

    def __init__(
        self,
        title: str = "fake",
        n_atoms: int = 3,
        n_frames: int = 4,
        selection: str = "all",
    ) -> None:
        self.title = title
        self.selection = selection
        self.unwrap = False
        self.align_selection = None
        self._n_atoms = n_atoms
        self._n_frames = n_frames
        self._calls: list[int] = []

    @property
    def n_atoms(self) -> int:
        return self._n_atoms

    @property
    def n_frames(self) -> int:
        return self._n_frames

    @property
    def dt_ps(self) -> float:
        return 2.5

    @property
    def n_bonds(self) -> int:
        return 1

    @property
    def calls(self) -> list[int]:
        return self._calls

    def to_mmcif(self) -> str:
        return "data_fake\n"

    def get_frame(self, frame_idx: int) -> tuple[float, np.ndarray, np.ndarray]:
        idx = max(0, min(int(frame_idx), self.n_frames - 1))
        self._calls.append(idx)
        positions = np.arange(self.n_atoms * 3, dtype=np.float32).reshape(
            self.n_atoms, 3
        )
        positions += idx
        box = np.diag([10.0, 11.0, 12.0]).astype(np.float32)
        return idx * self.dt_ps, box, positions

    def set_unwrap(self, enabled: bool) -> None:
        self.unwrap = bool(enabled)

    def set_align(self, selection: str | None) -> None:
        self.align_selection = selection


class FrameCacheTests(unittest.TestCase):
    def test_get_refreshes_lru_order(self) -> None:
        cache = FrameCache(max_bytes=2)
        cache.put(1, b"a")
        cache.put(2, b"b")
        self.assertEqual(cache.get(1), b"a")
        cache.put(3, b"c")
        self.assertIsNotNone(cache.get(1))
        self.assertIsNone(cache.get(2))
        self.assertEqual(cache.get(3), b"c")

    def test_clear_removes_all_payloads(self) -> None:
        cache = FrameCache(max_bytes=100)
        cache.put(1, b"payload")
        cache.clear()
        self.assertIsNone(cache.get(1))


class SimulationStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = SimulationState()
        self.source = FakeSource()
        self.state.source = self.source
        self.state.topology_cif = self.source.to_mmcif()

    def test_initial_status_without_source(self) -> None:
        state = SimulationState()
        self.assertEqual(state.status(), {"loaded": False})

    def test_status_contains_source_and_transform_state(self) -> None:
        self.source.unwrap = True
        self.source.align_selection = "name CA"

        status = self.state.status()

        self.assertTrue(status["loaded"])
        self.assertEqual(status["n_atoms"], 3)
        self.assertEqual(status["n_frames"], 4)
        self.assertEqual(status["current_frame"], 0)
        self.assertTrue(status["unwrap"])
        self.assertEqual(status["align"], "name CA")

    def test_pack_frame_clamps_and_encodes_soa_payload(self) -> None:
        payload = self.state.pack_frame(999)

        n_atoms = self.source.n_atoms

        # Validate total packet size.
        self.assertEqual(len(payload), frame_payload_bytes(n_atoms))
        self.assertEqual(len(payload), FRAME_HEADER_BYTES + n_atoms * 12)

        # Validate frame clamping.
        self.assertEqual(self.state.current_frame, 3)

        # Decode and validate the binary header.
        message_type, frame_idx, time_ps, *box = (
            FRAME_HEADER_STRUCT.unpack_from(payload)
        )

        self.assertEqual(message_type, MSG_TYPE_FRAME)
        self.assertEqual(frame_idx, 3)
        self.assertAlmostEqual(time_ps, 7.5)

        # Validate the simulation box.
        np.testing.assert_array_equal(
            np.asarray(box).reshape(3, 3),
            np.diag([10.0, 11.0, 12.0]),
        )

        # Decode the little-endian Float32 coordinate payload.
        coordinates = np.frombuffer(
            payload,
            dtype="<f4",
            offset=FRAME_HEADER_BYTES,
        )

        self.assertEqual(coordinates.size, n_atoms * 3)

        # Validate structure-of-arrays (SoA) layout.
        x = coordinates[:n_atoms]
        y = coordinates[n_atoms : 2 * n_atoms]
        z = coordinates[2 * n_atoms : 3 * n_atoms]

        np.testing.assert_array_equal(x, [3.0, 6.0, 9.0])
        np.testing.assert_array_equal(y, [4.0, 7.0, 10.0])
        np.testing.assert_array_equal(z, [5.0, 8.0, 11.0])
        
    def test_pack_frame_uses_cache(self) -> None:
        first = self.state.pack_frame(1)
        second = self.state.pack_frame(1)

        self.assertEqual(first, second)
        self.assertEqual(self.source.calls, [1])

    def test_negative_frame_clamps_to_zero(self) -> None:
        self.state.pack_frame(-50)
        self.assertEqual(self.state.current_frame, 0)
        self.assertEqual(self.source.calls, [0])

    def test_load_resets_state_and_rebuilds_topology(self) -> None:
        replacement = FakeSource(title="replacement", selection="name CA")
        self.state.current_frame = 3
        self.state.playing = True
        self.state.cache.put(99, b"old")

        with patch("mdview.daemon.open_structure_source", return_value=replacement) as opener:
            result = self.state.load(
                "topology.gro",
                "trajectory.xtc",
                selection="name CA",
                backend="mda",
            )

        opener.assert_called_once_with(
            "topology.gro",
            traj_path="trajectory.xtc",
            selection="name CA",
            backend="mda",
        )
        self.assertEqual(result["current_frame"], 0)
        self.assertFalse(result["playing"])
        self.assertEqual(self.state.source, replacement)
        self.assertEqual(self.state.topology_cif, "data_fake\n")
        self.assertIsNone(self.state.cache.get(99))

    def test_broadcast_frame_without_clients_updates_current_frame(self) -> None:
        asyncio.run(self.state.broadcast_frame(2))
        self.assertEqual(self.state.current_frame, 2)
        self.assertEqual(self.source.calls, [2])


class RpcStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_play_accepts_valid_fps(self) -> None:
        state = SimulationState()
        state.source = FakeSource()
        stop_event = asyncio.Event()

        response = await handle_rpc_command(
            state,
            {"method": "play", "params": {"fps": 24}},
            stop_event,
        )

        self.assertTrue(response["ok"])
        self.assertTrue(state.playing)
        self.assertEqual(state.fps, 24.0)

    async def test_play_rejects_invalid_fps_without_starting(self) -> None:
        state = SimulationState()
        state.source = FakeSource()
        stop_event = asyncio.Event()

        response = await handle_rpc_command(
            state,
            {"method": "play", "params": {"fps": 0}},
            stop_event,
        )

        self.assertFalse(response["ok"])
        self.assertFalse(state.playing)
        self.assertEqual(state.fps, 30.0)

    async def test_pause_stops_playback(self) -> None:
        state = SimulationState()
        state.source = FakeSource()
        state.playing = True
        stop_event = asyncio.Event()

        response = await handle_rpc_command(
            state,
            {"method": "pause"},
            stop_event,
        )

        self.assertTrue(response["ok"])
        self.assertFalse(state.playing)

    async def test_quit_sets_stop_event(self) -> None:
        state = SimulationState()
        stop_event = asyncio.Event()

        response = await handle_rpc_command(
            state,
            {"method": "quit"},
            stop_event,
        )

        self.assertTrue(response["ok"])
        self.assertTrue(stop_event.is_set())

    async def test_frame_command_clamps_to_last_frame(self) -> None:
        state = SimulationState()
        state.source = FakeSource(n_frames=4)
        stop_event = asyncio.Event()

        response = await handle_rpc_command(
            state,
            {"method": "frame", "params": {"frame_idx": 999}},
            stop_event,
        )

        self.assertTrue(response["ok"])
        self.assertEqual(state.current_frame, 3)
        self.assertFalse(state.playing)

    async def test_pbc_command_updates_source(self) -> None:
        state = SimulationState()
        source = FakeSource()
        state.source = source
        stop_event = asyncio.Event()

        response = await handle_rpc_command(
            state,
            {"method": "pbc", "params": {"mode": "unwrap"}},
            stop_event,
        )

        self.assertTrue(response["ok"])
        self.assertTrue(source.unwrap)

    async def test_align_command_updates_source(self) -> None:
        state = SimulationState()
        source = FakeSource()
        state.source = source
        stop_event = asyncio.Event()

        response = await handle_rpc_command(
            state,
            {"method": "align", "params": {"selection": "name CA"}},
            stop_event,
        )

        self.assertTrue(response["ok"])
        self.assertEqual(source.align_selection, "name CA")


if __name__ == "__main__":
    unittest.main()
