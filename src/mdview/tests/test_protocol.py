import unittest

from mdview.protocol import (
    FRAME_HEADER_BYTES,
    ProtocolError,
    frame_payload_bytes,
    validate_fps,
    validate_frame_index,
    validate_rpc_request,
)


class ProtocolTests(unittest.TestCase):
    def test_frame_payload_size(self) -> None:
        self.assertEqual(
            frame_payload_bytes(10),
            FRAME_HEADER_BYTES + 10 * 3 * 4,
        )

    def test_frame_index_is_clamped(self) -> None:
        self.assertEqual(validate_frame_index(-10, 100), 0)
        self.assertEqual(validate_frame_index(10, 100), 10)
        self.assertEqual(validate_frame_index(1000, 100), 99)

    def test_invalid_frame_count(self) -> None:
        with self.assertRaises(ProtocolError):
            validate_frame_index(0, 0)

    def test_fps_validation(self) -> None:
        self.assertEqual(validate_fps(30), 30.0)
        with self.assertRaises(ProtocolError):
            validate_fps(0)
        with self.assertRaises(ProtocolError):
            validate_fps(float("nan"))

    def test_rpc_validation(self) -> None:
        method, params = validate_rpc_request(
            {
                "method": "frame",
                "params": {"frame_idx": 4},
            }
        )
        self.assertEqual(method, "frame")
        self.assertEqual(params["frame_idx"], 4)

    def test_unknown_rpc_method(self) -> None:
        with self.assertRaises(ProtocolError):
            validate_rpc_request({"method": "does_not_exist"})


if __name__ == "__main__":
    unittest.main()
