"""Command-line entry point for recovering text from an encoded plant video."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import (
    BITS_PER_BYTE,
    DECODED_PAYLOAD_PATH,
    DEFAULT_DECODE_KEY_PATH,
    DEFAULT_DECODE_VIDEO_PATH,
    ENCRYPTED_PAYLOAD_PATH,
    KEY_SIZE,
)
from src.decoder import bits_to_bytes, count_payload_mismatches, decode_text
from src.leaf_classifier import LeafClassifier
from src.leaf_selector import load_plant_layers
from src.leaf_transform import prepare_plant_renderer
from src.video_reader import iter_state_frames


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the decoder command-line parser."""
    parser = argparse.ArgumentParser(description="Recover UTF-8 text from an encoded plant video.")
    parser.add_argument(
        "--video",
        type=Path,
        default=DEFAULT_DECODE_VIDEO_PATH,
        help=f"Encoded video to read (default: {DEFAULT_DECODE_VIDEO_PATH}).",
    )
    parser.add_argument(
        "--key",
        type=Path,
        default=DEFAULT_DECODE_KEY_PATH,
        help=f"Raw AES-256 key file (default: {DEFAULT_DECODE_KEY_PATH}).",
    )
    parser.add_argument(
        "--payload",
        type=Path,
        default=ENCRYPTED_PAYLOAD_PATH,
        help="Optional reference payload used to check recovered bytes.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DECODED_PAYLOAD_PATH,
        help=f"Where to save recovered payload bytes (default: {DECODED_PAYLOAD_PATH}).",
    )
    return parser


def _read_key(key_path: Path) -> bytes:
    """Read the AES key and report missing or incorrectly sized key files."""
    try:
        key = key_path.read_bytes()
    except FileNotFoundError as error:
        raise FileNotFoundError(f"AES key file was not found: {key_path}") from error
    if len(key) != KEY_SIZE:
        raise ValueError(f"AES key file must contain exactly {KEY_SIZE} bytes; found {len(key)}.")
    return key


def decode_video(video_path: Path) -> bytes:
    """Recover all encrypted payload bytes from a video."""
    layers = load_plant_layers()
    renderer = prepare_plant_renderer(layers)
    classifier = LeafClassifier(renderer)
    recovered_bits: list[int] = []
    for byte_index, state_frame in enumerate(iter_state_frames(video_path)):
        bits, _confidences = classifier.classify_state(state_frame, byte_index)
        if len(bits) != BITS_PER_BYTE:
            raise ValueError(f"Decoder returned {len(bits)} bits for byte {byte_index + 1}.")
        recovered_bits.extend(bits)

    return bits_to_bytes(recovered_bits)


def _report_reference_payload(payload: bytes, reference_path: Path) -> None:
    """Compare recovered bytes with the optional original payload file."""
    if not reference_path.is_file():
        return
    expected = reference_path.read_bytes()
    mismatches = count_payload_mismatches(payload, expected)
    if mismatches == 0:
        print("Payload matches the reference.")
    else:
        print(f"Payload differs from the reference in {mismatches} byte(s).")


def main() -> int:
    """Parse arguments, run the modular decoder, and print the recovered text."""
    args = build_argument_parser().parse_args()

    try:
        key = _read_key(args.key)
        payload = decode_video(args.video)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(payload)
        _report_reference_payload(payload, args.payload)
        text = decode_text(key, payload)
    except (OSError, ValueError) as error:
        print(f"Decode error: {error}", file=sys.stderr)
        return 1

    print("Decoded text:")
    print(text)
    print(f"Recovered payload saved to: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
