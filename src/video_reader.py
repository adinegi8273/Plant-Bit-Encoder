"""Read stable per-byte states from encoded plant videos."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import cv2
import numpy as np

from config.settings import FPS, HOLD_FRAMES, MIN_PAYLOAD_SIZE, VIDEO_FPS_TOLERANCE


class VideoReadError(ValueError):
    """Base error for invalid or unreadable encoded videos."""


class VideoOpenError(VideoReadError):
    """Raised when OpenCV cannot open the requested video."""


class VideoFrameCountError(VideoReadError):
    """Raised when a video does not contain a valid whole number of bytes."""


class VideoFPSMismatchError(VideoReadError):
    """Raised when the video frame rate differs from the encoder setting."""


class VideoFrameDecodeError(VideoReadError):
    """Raised when the video ends before its advertised frame count."""


def iter_state_frames(video_path: Path) -> Iterator[np.ndarray]:
    """Yield one median-combined stable frame for every encoded payload byte."""
    video_path = Path(video_path)
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise VideoOpenError(f"Unable to open video: {video_path}")

    try:
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        video_fps = capture.get(cv2.CAP_PROP_FPS)
        if frame_count <= 0 or frame_count % FPS:
            raise VideoFrameCountError(
                f"Video has {frame_count} frames; frame count must be a positive multiple of "
                f"FPS ({FPS}) so each byte has one complete second."
            )
        byte_count = frame_count // FPS
        if byte_count < MIN_PAYLOAD_SIZE:
            raise VideoFrameCountError(
                f"Video contains {byte_count} byte states; at least {MIN_PAYLOAD_SIZE} are required "
                f"for the AES-GCM nonce and authentication tag."
            )
        if abs(video_fps - FPS) > VIDEO_FPS_TOLERANCE:
            raise VideoFPSMismatchError(
                f"Video is {video_fps:g} FPS; this encoder's byte timing requires {FPS} FPS."
            )
        if not 0 < HOLD_FRAMES <= FPS:
            raise ValueError(f"HOLD_FRAMES must be between 1 and FPS ({FPS}).")

        first_hold_frame = FPS - HOLD_FRAMES
        for byte_index in range(byte_count):
            hold_frames = []
            for frame_index in range(FPS):
                success, frame = capture.read()
                if not success or frame is None:
                    raise VideoFrameDecodeError(
                        f"Video ended while reading byte {byte_index + 1}, frame "
                        f"{frame_index + 1} of {FPS}."
                    )
                if frame_index >= first_hold_frame:
                    hold_frames.append(frame)

            # The median suppresses isolated frame noise while sampling only stable hold frames.
            yield np.median(np.stack(hold_frames, axis=0), axis=0).astype(np.uint8)
    finally:
        capture.release()
