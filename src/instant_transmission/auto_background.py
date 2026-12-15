"""Learn the room behind the person while they are in frame (no calibration).

Approach A + B:

A. Every frame, pixels the segmenter calls "not person" are blended into a
   running background, and marked as seen.
B. When the person must be erased, pixels behind them that were never seen
   are filled with ``cv2.inpaint``.

Quality guards:

- The mask grows instantly but shrinks slowly over time, so one bad
  segmentation frame cannot expose part of the person at the edge.
- Frames are learned a couple of frames late, and only where the pixel read
  "not person" in every frame since. A one-frame segmentation miss is then
  caught by the frames after it, so ghosts of the person are not baked in.
- Inpainting runs on a worker thread, so refreshing it never stalls a frame.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor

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
        stable_frames: int = 3,
        mask_decay: float = 0.6,
    ) -> None:
        self.learn_rate = float(np.clip(learn_rate, 0.0, 1.0))
        self.dilate_px = max(int(dilate_px), 0)
        self.feather_px = max(int(feather_px) | 1, 1)  # odd kernel
        self.inpaint_scale = float(np.clip(inpaint_scale, 0.1, 1.0))
        self.refresh_every = max(int(refresh_every), 1)
        self.stable_frames = int(np.clip(stable_frames, 1, 255))
        self.mask_decay = float(np.clip(mask_decay, 0.0, 0.99))
        self._pool: ThreadPoolExecutor | None = None
        self.reset()

    def reset(self) -> None:
        self._bg: np.ndarray | None = None  # float32 HxWx3
        self._seen: np.ndarray | None = None  # bool HxW
        self._clear: np.ndarray | None = None  # uint8 HxW clear frames in a row
        self._mask_ema: np.ndarray | None = None  # float32 HxW smoothed mask
        self._region: np.ndarray | None = None  # last update's person region
        self._region_src: np.ndarray | None = None  # mask that region came from
        self._recent: deque[np.ndarray] = deque(maxlen=self.stable_frames)
        self._filled: np.ndarray | None = None  # cached inpainted background
        self._filled_seen = -1  # seen-pixel count that fill was built from
        self._since_fill = 0
        self._job: Future | None = None

    @property
    def coverage(self) -> float:
        """Fraction of the frame whose background has been seen at least once."""
        if self._seen is None:
            return 0.0
        return float(self._seen.mean())

    # -- masks ---------------------------------------------------------------

    def _smooth(self, mask: np.ndarray) -> np.ndarray:
        """Grow instantly, shrink slowly: max(mask, decayed previous mask)."""
        mask = mask.astype(np.float32, copy=False)
        if self._mask_ema is None or self._mask_ema.shape != mask.shape:
            self._mask_ema = mask.copy()
        else:
            self._mask_ema *= self.mask_decay
            np.maximum(self._mask_ema, mask, out=self._mask_ema)
        return self._mask_ema

    def _person_region(self, mask: np.ndarray) -> np.ndarray:
        """uint8 0/1 person mask, grown so hair and edges are not left behind.

        Dilation runs at quarter size: a 50 px kernel at 720p is slow.
        """
        hard = (mask >= _PERSON_THRESHOLD).astype(np.uint8)
        if self.dilate_px <= 0:
            return hard
        h, w = hard.shape
        scale = 4 if min(h, w) >= 64 else 1
        small = (
            cv2.resize(hard, (w // scale, h // scale), interpolation=cv2.INTER_AREA)
            if scale > 1
            else hard
        )
        k = 2 * max(self.dilate_px // scale, 1) + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        small = cv2.dilate((small > 0).astype(np.uint8), kernel)
        if scale > 1:
            small = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
        return small

    # -- learning ------------------------------------------------------------

    def update(self, frame: np.ndarray, person_mask: np.ndarray) -> None:
        """Blend the stably visible (non-person) part of ``frame`` into the background."""
        if self._bg is None or self._bg.shape != frame.shape:
            self._bg = frame.astype(np.float32)
            self._seen = np.zeros(frame.shape[:2], dtype=bool)
            self._clear = np.zeros(frame.shape[:2], dtype=np.uint8)
            self._filled = None
            self._filled_seen = -1
            self._recent.clear()
        assert self._seen is not None and self._clear is not None
        region = self._person_region(self._smooth(person_mask))
        self._region = region
        self._region_src = person_mask
        self._recent.append(frame)
        visible = region == 0
        # Consecutive clear frames per pixel (saturating); reset under the person.
        np.add(self._clear, 1, out=self._clear, where=visible & (self._clear < 255))
        self._clear[~visible] = 0
        if len(self._recent) < self.stable_frames:
            return
        # Learn the oldest buffered frame, where the pixel was clear in it and
        # in every frame after it.
        candidate = self._recent[0]
        stable = self._clear >= self.stable_frames
        first = stable & ~self._seen
        if first.any():
            np.copyto(self._bg, candidate, where=first[..., None], casting="unsafe")
        cv2.accumulateWeighted(
            candidate, self._bg, self.learn_rate, mask=stable.view(np.uint8)
        )
        self._seen |= stable

    # -- filling -------------------------------------------------------------

    @staticmethod
    def _inpaint(bg: np.ndarray, seen: np.ndarray, scale: float) -> np.ndarray:
        """``bg`` (uint8) with pixels not in ``seen`` inpainted. Thread-safe."""
        holes = (~seen).astype(np.uint8)
        if not holes.any() or not seen.any():
            return bg
        # Inpaint at reduced size: big holes are slow at full resolution.
        h, w = bg.shape[:2]
        small = cv2.resize(bg, (max(int(w * scale), 1), max(int(h * scale), 1)))
        small_holes = cv2.resize(
            holes, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST
        )
        filled = cv2.inpaint(small, small_holes, 5, cv2.INPAINT_TELEA)
        filled = cv2.resize(filled, (w, h), interpolation=cv2.INTER_LINEAR)
        return np.where(holes[..., None].astype(bool), filled, bg)

    def _snapshot(self) -> tuple[np.ndarray, np.ndarray]:
        assert self._bg is not None and self._seen is not None
        return self._bg.clip(0, 255).astype(np.uint8), self._seen.copy()

    def _refresh_fill(self) -> None:
        """Keep ``self._filled`` current without blocking the frame loop.

        The first fill is built inline (there is nothing to show yet). After
        that, a stale fill is rebuilt on a worker thread and swapped in when
        ready, and skipped if no new pixels were seen since the last build.
        """
        if self._job is not None and self._job.done():
            self._filled, self._filled_seen = self._job.result()
            self._job = None
            self._since_fill = 0
        if self._filled is None:
            bg, seen = self._snapshot()
            self._filled = self._inpaint(bg, seen, self.inpaint_scale)
            self._filled_seen = int(seen.sum())
            self._since_fill = 0
            return
        self._since_fill += 1
        if self._job is not None or self._since_fill < self.refresh_every:
            return
        bg, seen = self._snapshot()
        n_seen = int(seen.sum())
        if n_seen == self._filled_seen:
            # No new pixels: just refresh the seen ones (lighting) inline-cheap.
            holes = ~seen
            self._filled = np.where(holes[..., None], self._filled, bg)
            self._since_fill = 0
            return
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inpaint")
        scale = self.inpaint_scale
        self._job = self._pool.submit(lambda: (self._inpaint(bg, seen, scale), n_seen))

    def erase(self, frame: np.ndarray, person_mask: np.ndarray) -> np.ndarray:
        """Return ``frame`` with the person replaced by the learned background.

        Everything outside the person stays live, so the room keeps moving.
        Pass the same mask object given to ``update`` to reuse its smoothed
        region; any other mask is used as is.
        """
        if self._bg is None or self._bg.shape != frame.shape:
            return frame
        self._refresh_fill()
        bg = self._filled
        assert bg is not None
        region = self._region
        if person_mask is not self._region_src or region is None:
            region = self._person_region(person_mask)
        alpha = cv2.GaussianBlur(region * np.uint8(255), (self.feather_px, self.feather_px), 0)
        if not alpha.any():
            return frame
        a = cv2.merge([alpha, alpha, alpha])
        fg = cv2.multiply(frame, cv2.bitwise_not(a), scale=1 / 255)
        return cv2.add(fg, cv2.multiply(bg, a, scale=1 / 255))

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
        self._job = None
