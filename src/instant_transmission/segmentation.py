"""Person segmentation with the MediaPipe selfie segmenter.

Returns a float mask in [0, 1] per frame, where 1 means "person". The model
is downloaded once into ``~/.cache/shunkan-ido`` like the gesture models.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import cv2
import numpy as np

from instant_transmission.gesture import _cached_model

_SEGMENTER_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/image_segmenter/"
    "selfie_segmenter/float16/latest/selfie_segmenter.tflite"
)


class PersonSegmenter:
    def __init__(self, should_stop: Callable[[], bool] | None = None) -> None:
        self._should_stop = should_stop
        self._segmenter = None
        self._timestamp_ms = 0

    def _ensure_loaded(self) -> None:
        if self._segmenter is not None:
            return
        if self._should_stop is not None and self._should_stop():
            raise RuntimeError("download cancelled")
        import mediapipe as mp
        from mediapipe.tasks.python.core.base_options import BaseOptions
        from mediapipe.tasks.python.vision import ImageSegmenter, ImageSegmenterOptions
        from mediapipe.tasks.python.vision.core.vision_task_running_mode import (
            VisionTaskRunningMode,
        )

        path = _cached_model(
            _SEGMENTER_MODEL_URL, "selfie_segmenter.tflite", should_stop=self._should_stop
        )
        self._mp = mp
        self._segmenter = ImageSegmenter.create_from_options(
            ImageSegmenterOptions(
                base_options=BaseOptions(model_asset_path=str(path)),
                running_mode=VisionTaskRunningMode.VIDEO,
                output_confidence_masks=True,
                output_category_mask=False,
            )
        )

    def _next_timestamp_ms(self) -> int:
        now = int(time.monotonic() * 1000)
        if now <= self._timestamp_ms:
            now = self._timestamp_ms + 1
        self._timestamp_ms = now
        return now

    def warmup(self, width: int = 1280, height: int = 720) -> None:
        if width <= 0 or height <= 0:
            width, height = 1280, 720
        self.process(np.zeros((height, width, 3), dtype=np.uint8))

    def process(self, frame_bgr: np.ndarray) -> np.ndarray:
        """Return an HxW float32 person probability mask for this BGR frame."""
        self._ensure_loaded()
        rgb = np.ascontiguousarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self._segmenter.segment_for_video(image, self._next_timestamp_ms())
        masks = result.confidence_masks
        if not masks:
            return np.zeros(frame_bgr.shape[:2], dtype=np.float32)
        mask = masks[-1].numpy_view()
        if mask.ndim == 3:
            mask = mask[..., 0]
        mask = np.asarray(mask, dtype=np.float32)
        h, w = frame_bgr.shape[:2]
        if mask.shape != (h, w):
            mask = cv2.resize(mask, (w, h), interpolation=cv2.INTER_LINEAR)
        return np.clip(mask, 0.0, 1.0)

    def close(self) -> None:
        if self._segmenter is not None:
            self._segmenter.close()
            self._segmenter = None
