"""Tests for bit recovery, video sampling, and AES-GCM decoding."""

from __future__ import annotations

import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from config.settings import FPS, LEAF_COUNT, MIN_PAYLOAD_SIZE, VIDEO_FOURCC
from src import decode as decode_cli
from src.decoder import (
    AuthenticationError,
    bits_to_bytes,
    count_payload_mismatches,
    decode_text,
    split_payload,
)
from src.encoder import bits_to_byte_groups, bytes_to_bits, encrypt_text
from src.leaf_classifier import LeafClassifier
from src.leaf_selector import load_plant_layers
from src.leaf_transform import angles_for_bits, prepare_plant_renderer, render_plant_frame
from src.video_reader import VideoFrameCountError, iter_state_frames


class DecoderTests(unittest.TestCase):
    """Verify pure decoding helpers and full video-to-text recovery."""

    @classmethod
    def setUpClass(cls) -> None:
        """Prepare the real plant renderer and one cached classifier."""
        layers = load_plant_layers()
        cls.renderer = prepare_plant_renderer(layers)
        cls.classifier = LeafClassifier(cls.renderer)

    def test_bits_and_byte_groups_use_most_significant_bit_first_order(self) -> None:
        """Confirm the first leaf is the byte's most-significant bit."""
        self.assertEqual(bits_to_bytes([1, 0, 1, 0, 0, 1, 0, 1]), b"\xa5")
        self.assertEqual(
            bits_to_bytes(bytes_to_bits(b"\x00\x01\x80\xff")),
            b"\x00\x01\x80\xff",
        )
        self.assertEqual(len(bits_to_byte_groups(bytes_to_bits(b"\xa5"))[0]), LEAF_COUNT)

    def test_bit_conversion_rejects_incomplete_or_invalid_input(self) -> None:
        """Reject bit sequences that cannot represent complete payload bytes."""
        with self.assertRaisesRegex(ValueError, "multiple of 8"):
            bits_to_bytes([1, 0, 1])
        with self.assertRaisesRegex(ValueError, "only 0 and 1"):
            bits_to_bytes([0, 0, 0, 0, 0, 0, 0, 2])

    def test_payload_is_split_into_nonce_and_ciphertext_with_tag(self) -> None:
        """Keep the AES-GCM nonce prefix separate from its authenticated body."""
        nonce = bytes(range(12))
        ciphertext_and_tag = bytes(range(24))
        self.assertEqual(split_payload(nonce + ciphertext_and_tag), (nonce, ciphertext_and_tag))
        with self.assertRaisesRegex(ValueError, "at least"):
            split_payload(b"short")

    def test_all_256_byte_values_round_trip_through_leaf_templates(self) -> None:
        """Render and classify every possible byte using the production renderer."""
        for value in range(256):
            bits = [(value >> shift) & 1 for shift in range(7, -1, -1)]
            frame = render_plant_frame(self.renderer, angles_for_bits(bits))
            decoded_bits, confidences = self.classifier.classify_state(frame, value)
            self.assertEqual(len(confidences), LEAF_COUNT)
            self.assertEqual(bits_to_bytes(decoded_bits), bytes([value]), f"Byte {value:#04x} failed.")

    def test_classifier_recovers_state_with_mild_gaussian_noise(self) -> None:
        """Ensure template classification tolerates small, independent pixel noise."""
        bits = [1, 0, 1, 1, 0, 0, 1, 0]
        frame = render_plant_frame(self.renderer, angles_for_bits(bits)).astype(np.int16)
        noise = np.random.default_rng(2026).normal(0.0, 4.0, frame.shape)
        noisy_frame = np.clip(frame + noise, 0, 255).astype(np.uint8)
        decoded_bits, _confidences = self.classifier.classify_state(noisy_frame)
        self.assertEqual(decoded_bits, tuple(bits))

    def test_wrong_key_and_tampered_payload_raise_authentication_error(self) -> None:
        """Report wrong keys and changed ciphertext/tag as AES authentication errors."""
        key, nonce, ciphertext_and_tag = encrypt_text("HI")
        payload = nonce + ciphertext_and_tag
        wrong_key = bytes([key[0] ^ 1]) + key[1:]
        with self.assertRaises(AuthenticationError):
            decode_text(wrong_key, payload)

        tampered_payload = payload[:-1] + bytes([payload[-1] ^ 1])
        with self.assertRaises(AuthenticationError):
            decode_text(key, tampered_payload)

    def test_video_with_non_multiple_frame_count_has_clear_error(self) -> None:
        """Reject videos that do not contain complete FPS-sized byte blocks."""
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "incomplete.avi"
            writer = cv2.VideoWriter(
                str(path),
                cv2.VideoWriter_fourcc(*VIDEO_FOURCC),
                FPS,
                (32, 32),
            )
            self.assertTrue(writer.isOpened())
            for frame_index in range(FPS + 1):
                writer.write(np.full((32, 32, 3), frame_index, dtype=np.uint8))
            writer.release()

            with self.assertRaisesRegex(VideoFrameCountError, "positive multiple"):
                list(iter_state_frames(path))

    def test_video_with_fewer_than_minimum_payload_bytes_is_rejected(self) -> None:
        """Require enough byte states to hold the nonce and GCM tag."""
        capture = Mock()
        capture.isOpened.return_value = True
        capture.get.side_effect = lambda prop: {
            cv2.CAP_PROP_FRAME_COUNT: (MIN_PAYLOAD_SIZE - 1) * FPS,
            cv2.CAP_PROP_FPS: FPS,
        }[prop]
        with patch("src.video_reader.cv2.VideoCapture", return_value=capture):
            with self.assertRaisesRegex(VideoFrameCountError, "at least 28"):
                list(iter_state_frames(Path("unused.avi")))

    def test_cli_reports_authentication_failure_without_traceback(self) -> None:
        """Print a concise authentication error instead of exposing a traceback."""
        error = AuthenticationError("AES-GCM authentication failed.")
        stderr = StringIO()
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "decoded.bin"
            reference_path = Path(temp_dir) / "missing-reference.bin"
            arguments = [
                "decode.py",
                "--output",
                str(output_path),
                "--payload",
                str(reference_path),
            ]
            with patch("sys.argv", arguments), patch.object(
                decode_cli,
                "_read_key",
                return_value=bytes(32),
            ), patch.object(
                decode_cli,
                "decode_video",
                return_value=bytes(range(MIN_PAYLOAD_SIZE)),
            ), patch.object(
                decode_cli,
                "decode_text",
                side_effect=error,
            ), redirect_stderr(stderr):
                exit_code = decode_cli.main()
            self.assertEqual(output_path.read_bytes(), bytes(range(MIN_PAYLOAD_SIZE)))
        self.assertEqual(exit_code, 1)
        self.assertIn("AES-GCM authentication failed.", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_end_to_end_video_recovers_short_encrypted_text(self) -> None:
        """Decode an AVI made from valid, stable encoder states in a temporary directory."""
        message = "HI"
        key, nonce, ciphertext_and_tag = encrypt_text(message)
        payload = nonce + ciphertext_and_tag
        groups = bits_to_byte_groups(bytes_to_bits(payload))

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "round-trip.avi"
            writer = cv2.VideoWriter(
                str(path),
                cv2.VideoWriter_fourcc(*VIDEO_FOURCC),
                FPS,
                (self.renderer.width, self.renderer.height),
            )
            self.assertTrue(writer.isOpened())
            for group in groups:
                stable_frame = render_plant_frame(self.renderer, angles_for_bits(group))
                for _ in range(FPS):
                    writer.write(stable_frame)
            writer.release()

            recovered_bits = []
            for byte_index, state_frame in enumerate(iter_state_frames(path)):
                bits, _confidences = self.classifier.classify_state(state_frame, byte_index)
                recovered_bits.extend(bits)

            recovered_payload = bits_to_bytes(recovered_bits)
            self.assertEqual(recovered_payload, payload)
            self.assertEqual(decode_text(key, recovered_payload), message)

    def test_reference_payload_comparison_counts_changed_and_missing_bytes(self) -> None:
        """Count differing bytes, including a payload length mismatch."""
        self.assertEqual(count_payload_mismatches(b"\x01\x02\x03", b"\x01\xff"), 2)


if __name__ == "__main__":
    unittest.main()
