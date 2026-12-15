"""Learn the room behind the person while they are in frame (no calibration).

Approach A + B:

A. Every frame, pixels the segmenter calls "not person" are blended into a
   running background, and marked as seen.
B. When the person must be erased, pixels behind them that were never seen
   are filled with ``cv2.inpaint``.
"""

from __future__ import annotations

import cv2
import numpy as np

_PERSON_THRESHOLD = 0.5


class AutoBackground:
    def __init__(
        self,
        learn_rate: float = 0.15,
        dilate_px: int = 25,
        feather_px: int = 21,
        inpaint_scale: float = 0.25,
        refresh_every: int = 15,
    ) -> None:
        self.learn_rate = float(np.clip(learn_rate, 0.0, 1.0))
        self.dilate_px = max(int(dilate_px), 0)
        self.feather_px = max(int(feather_px) | 1, 1)  # odd kernel
        self.inpaint_scale = float(np.clip(inpaint_scale, 0.1, 1.0))
        self.refresh_every = max(int(refresh_every), 1)
        self.reset()

    def reset(self) -> None:
        self._bg: np.ndarray | None = None  # float32 HxWx3
        self._seen: np.ndarray | None = None  # bool HxW
        self._filled: np.ndarray | None = None  # cached inpainted background
        self._since_fill = 0

    @property
    def coverage(self) -> float:
        """Fraction of the frame whose background has been seen at least once."""
        if self._seen is None:
            return 0.0
        return float(self._seen.mean())

    def _person_region(self, mask: np.ndarray) -> np.ndarray:
        """uint8 0/1 person mask, grown so hair and edges are not left behind.

        Dilation runs at quarter size: a 50 px kernel at 720p is slow.
        """
        hard = (mask >= _PERSON_THRESHOLD).astype(np.uint8)
        if self.dilate_px <= 0:
            return hard
        h, w = hard.shape
        scale = 4 if min(h, w) >= 64 else 1
        small = cv2.resize(hard, (w // scale, h // scale), interpolation=cv2.INTER_AREA) \
            if scale > 1 else hard
        k = 2 * max(self.dilate_px // scale, 1) + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        small = cv2.dilate((small > 0).astype(np.uint8), kernel)
        if scale > 1:
            small = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
        return small

    def update(self, frame: np.ndarray, person_mask: np.ndarray) -> None:
        """Blend the visible (non-person) part of ``frame`` into the background."""
        if self._bg is None or self._bg.shape != frame.shape:
            self._bg = frame.astype(np.float32)
            self._seen = np.zeros(frame.shape[:2], dtype=bool)
            self._filled = None
        assert self._seen is not None
        visible = self._person_region(person_mask) == 0
        first = visible & ~self._seen
        if first.any():
            np.copyto(self._bg, frame, where=first[..., None], casting="unsafe")
        cv2.accumulateWeighted(
            frame, self._bg, self.learn_rate, mask=visible.view(np.uint8)
        )
        self._seen |= visible

    def _filled_background(self) -> np.ndarray:
        """The learned background with never-seen holes inpainted."""
        assert self._bg is not None and self._seen is not None
        bg = self._bg.clip(0, 255).astype(np.uint8)
        holes = (~self._seen).astype(np.uint8)
        if not holes.any():
            return bg
        if self._seen.any():
            # Inpaint at reduced size: big holes are slow at full resolution.
            h, w = bg.shape[:2]
            s = self.inpaint_scale
            small = cv2.resize(bg, (max(int(w * s), 1), max(int(h * s), 1)))
            small_holes = cv2.resize(
                holes, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST
            )
            filled = cv2.inpaint(small, small_holes, 5, cv2.INPAINT_TELEA)
            filled = cv2.resize(filled, (w, h), interpolation=cv2.INTER_LINEAR)
            bg = np.where(holes[..., None].astype(bool), filled, bg)
        return bg

    def erase(self, frame: np.ndarray, person_mask: np.ndarray) -> np.ndarray:
        """Return ``frame`` with the person replaced by the learned background.

        Everything outside the person stays live, so the room keeps moving.
        """
        if self._bg is None or self._bg.shape != frame.shape:
            return frame
        # Inpainting big holes costs ~100+ ms, so reuse it for a few frames.
        if self._filled is None or self._since_fill >= self.refresh_every:
            self._filled = self._filled_background()
            self._since_fill = 0
        self._since_fill += 1
        bg = self._filled
        region = self._person_region(person_mask) * np.uint8(255)
        alpha = cv2.GaussianBlur(region, (self.feather_px, self.feather_px), 0)
        if not alpha.any():
            return frame
        a = cv2.merge([alpha, alpha, alpha])
        fg = cv2.multiply(frame, cv2.bitwise_not(a), scale=1 / 255)
        return cv2.add(fg, cv2.multiply(bg, a, scale=1 / 255))
