"""Classify stable plant frames by comparing cached leaf render templates."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import cv2
import numpy as np

from config.settings import (
    BGR_CHANNEL_COUNT,
    LEAF_COUNT,
    LOW_CONFIDENCE_THRESHOLD,
    TEMPLATE_DIFFERENCE_THRESHOLD,
)
from src.encoder import angle_for_bit
from src.leaf_transform import PlantRenderer, render_single_leaf_hypothesis


LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class LeafTemplate:
    """Store both bit hypotheses and the comparison region for one leaf."""

    leaf_id: int
    bounds: tuple[int, int, int, int]
    mask: np.ndarray
    counterclockwise: np.ndarray
    clockwise: np.ndarray


class LeafClassifier:
    """Precompute per-leaf templates and classify each leaf independently."""

    def __init__(
        self,
        renderer: PlantRenderer,
        confidence_threshold: float = LOW_CONFIDENCE_THRESHOLD,
    ) -> None:
        """Create cached clockwise/counter-clockwise templates for all leaves."""
        if len(renderer.leaves) != LEAF_COUNT:
            raise ValueError(f"Exactly {LEAF_COUNT} leaf layers are required for classification.")
        if not 0.0 <= confidence_threshold <= 1.0:
            raise ValueError("Confidence threshold must be between 0 and 1.")

        self.renderer = renderer
        self.confidence_threshold = confidence_threshold
        self.templates = tuple(self._build_template(index) for index in range(LEAF_COUNT))

    def _build_template(self, leaf_index: int) -> LeafTemplate:
        """Render and cache the two angle hypotheses for one leaf."""
        counterclockwise, ccw_alpha = render_single_leaf_hypothesis(
            self.renderer,
            leaf_index,
            angle_for_bit(0),
        )
        clockwise, cw_alpha = render_single_leaf_hypothesis(
            self.renderer,
            leaf_index,
            angle_for_bit(1),
        )

        difference = np.abs(counterclockwise.astype(np.int16) - clockwise.astype(np.int16))
        changed_pixels = np.any(difference > TEMPLATE_DIFFERENCE_THRESHOLD, axis=2)
        comparison_mask = (ccw_alpha | cw_alpha) & changed_pixels
        points = cv2.findNonZero(comparison_mask.astype(np.uint8))
        if points is None:
            raise ValueError(f"Leaf {leaf_index + 1} has no distinguishable direction templates.")

        x, y, width, height = cv2.boundingRect(points)
        bounds = (x, y, x + width, y + height)
        crop = np.s_[y : y + height, x : x + width]
        return LeafTemplate(
            leaf_id=leaf_index + 1,
            bounds=bounds,
            mask=comparison_mask[crop],
            counterclockwise=counterclockwise[crop],
            clockwise=clockwise[crop],
        )

    def classify_state(
        self,
        state_frame: np.ndarray,
        byte_index: int | None = None,
    ) -> tuple[tuple[int, ...], tuple[float, ...]]:
        """Return MSB-ordered leaf bits and per-leaf confidence values."""
        expected_shape = self.renderer.background.shape[:2]
        encoded_shape = (
            expected_shape[0] - expected_shape[0] % 2,
            expected_shape[1] - expected_shape[1] % 2,
        )
        if (
            state_frame.ndim != 3
            or state_frame.shape[2] != BGR_CHANNEL_COUNT
            or state_frame.shape[:2] not in (expected_shape, encoded_shape)
        ):
            raise ValueError(
                f"State frame must be a BGR image with dimensions {expected_shape[1]}x{expected_shape[0]} "
                f"or the even dimensions retained by the video codec ({encoded_shape[1]}x{encoded_shape[0]})."
            )

        frame_height, frame_width = state_frame.shape[:2]
        bits = []
        confidences = []
        for template in self.templates:
            left, top, right, bottom = template.bounds
            clipped_right = min(right, frame_width)
            clipped_bottom = min(bottom, frame_height)
            width = clipped_right - left
            height = clipped_bottom - top
            if width <= 0 or height <= 0:
                raise ValueError(f"Leaf {template.leaf_id} template falls outside the video frame.")
            region_mask = template.mask[:height, :width]
            observed = state_frame[top:clipped_bottom, left:clipped_right].astype(np.int32)[region_mask]
            counterclockwise = template.counterclockwise[:height, :width].astype(np.int32)[region_mask]
            clockwise = template.clockwise[:height, :width].astype(np.int32)[region_mask]

            error_zero = float(np.square(observed - counterclockwise).mean())
            error_one = float(np.square(observed - clockwise).mean())
            bit = 0 if error_zero <= error_one else 1
            confidence = abs(error_zero - error_one) / max(
                error_zero,
                error_one,
                np.finfo(np.float64).eps,
            )
            bits.append(bit)
            confidences.append(confidence)

            if confidence < self.confidence_threshold:
                state_label = f"byte {byte_index + 1}" if byte_index is not None else "state"
                LOGGER.warning(
                    "Low-confidence classification for %s, leaf %d (confidence %.3f, "
                    "counter-clockwise error %.2f, clockwise error %.2f).",
                    state_label,
                    template.leaf_id,
                    confidence,
                    error_zero,
                    error_one,
                )

        return tuple(bits), tuple(confidences)
