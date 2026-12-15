"""Air drawing with the index fingertip.

Controls (any hand, right hand preferred when both are up):

- Index finger only up      -> pen down: draws.
- Index + middle up / fist  -> pen up: move without drawing.
- Open palm held ~1 s       -> clear the drawing.
- ``D`` key in the preview  -> turn drawing on/off.

Strokes go to everyone (``render_strokes``). The cursor, the clear progress
ring, and status text are drawn only on the local preview
(``render_overlay``), so meeting viewers never see them.
"""

from __future__ import annotations

import cv2
import numpy as np

from instant_transmission.gesture import (
    POSE_DRAW,
    POSE_PALM,
    DetectedHand,
    GestureResult,
)

_DEFAULT_STROKE_COLOR = (255, 220, 0)  # BGR: bright cyan
_BASE_HEIGHT = 720.0


def _pick_hand(result: GestureResult) -> DetectedHand | None:
    for hand in result.hands:
        if hand.handedness == "Right":
            return hand
    return result.hands[0] if result.hands else None


class DrawingBoard:
    def __init__(
        self,
        *,
        enabled: bool = True,
        stroke_thickness: int = 6,
        stroke_color: tuple[int, int, int] = _DEFAULT_STROKE_COLOR,
        smoothing: float = 0.45,
        pen_down_frames: int = 2,
        clear_hold_seconds: float = 1.0,
        max_jump_ratio: float = 0.15,
    ) -> None:
        self.enabled = enabled
        self.stroke_thickness = max(int(stroke_thickness), 1)
        self.stroke_color = stroke_color
        # Weight of the newest fingertip sample (1 = no smoothing).
        self.smoothing = float(np.clip(smoothing, 0.05, 1.0))
        self.pen_down_frames = max(int(pen_down_frames), 1)
        self.clear_hold_seconds = max(float(clear_hold_seconds), 0.0)
        self.max_jump_ratio = float(np.clip(max_jump_ratio, 0.02, 1.0))

        self._canvas: np.ndarray | None = None
        self._mask: np.ndarray | None = None
        self._cursor: np.ndarray | None = None  # smoothed fingertip, float px
        self._prev: tuple[int, int] | None = None  # last drawn point
        self._draw_streak = 0
        self._pose: str | None = None
        self._palm_since: float | None = None
        self._palm_fired = False
        self._clear_progress = 0.0
        self._cleared_banner_until = 0.0

    # -- state ---------------------------------------------------------------

    @property
    def pen_down(self) -> bool:
        return self._draw_streak >= self.pen_down_frames

    @property
    def has_strokes(self) -> bool:
        return self._mask is not None and bool(self._mask.any())

    def toggle(self) -> bool:
        """Turn drawing on/off. Strokes stay on screen until cleared."""
        self.enabled = not self.enabled
        self._lift()
        return self.enabled

    def clear(self) -> None:
        if self._canvas is not None:
            self._canvas.fill(0)
        if self._mask is not None:
            self._mask.fill(0)
        self._prev = None

    def _lift(self) -> None:
        """Pen up and forget the cursor (hand lost or drawing off)."""
        self._cursor = None
        self._prev = None
        self._draw_streak = 0
        self._pose = None
        self._palm_since = None
        self._palm_fired = False
        self._clear_progress = 0.0

    def _ensure_canvas(self, height: int, width: int) -> None:
        if self._canvas is None or self._canvas.shape[:2] != (height, width):
            self._canvas = np.zeros((height, width, 3), dtype=np.uint8)
            self._mask = np.zeros((height, width), dtype=np.uint8)
            self._prev = None

    # -- per frame -----------------------------------------------------------

    def update(self, result: GestureResult, frame_shape: tuple[int, ...], now: float) -> None:
        height, width = frame_shape[:2]
        self._ensure_canvas(height, width)
        if not self.enabled:
            self._lift()
            return
        hand = _pick_hand(result)
        if hand is None:
            self._lift()
            return

        raw = np.array(
            [
                np.clip(hand.index_tip[0] * width, 0, width - 1),
                np.clip(hand.index_tip[1] * height, 0, height - 1),
            ],
            dtype=np.float32,
        )
        max_jump = self.max_jump_ratio * float(np.hypot(width, height))
        if self._cursor is None or float(np.hypot(*(raw - self._cursor))) > max_jump:
            # New hand or tracking jump: snap, and break the stroke.
            self._cursor = raw
            self._prev = None
        else:
            self._cursor += self.smoothing * (raw - self._cursor)
        self._pose = hand.pose

        # Open palm: hold to clear, pen up meanwhile.
        if hand.pose == POSE_PALM:
            self._draw_streak = 0
            self._prev = None
            if self._palm_since is None:
                self._palm_since = now
            held = now - self._palm_since
            self._clear_progress = (
                1.0 if self.clear_hold_seconds <= 0 else min(held / self.clear_hold_seconds, 1.0)
            )
            if self._clear_progress >= 1.0 and not self._palm_fired:
                self.clear()
                self._palm_fired = True
                self._cleared_banner_until = now + 1.0
            return
        self._palm_since = None
        self._palm_fired = False
        self._clear_progress = 0.0

        # Index only: pen down after a short streak, so a one-frame blip
        # of the pose does not leave a dot.
        if hand.pose == POSE_DRAW:
            self._draw_streak += 1
        else:
            self._draw_streak = 0
            self._prev = None
            return
        if not self.pen_down:
            return

        point = (int(round(self._cursor[0])), int(round(self._cursor[1])))
        if self._prev is not None:
            assert self._canvas is not None and self._mask is not None
            thickness = max(int(round(self.stroke_thickness * height / _BASE_HEIGHT)), 1)
            cv2.line(self._canvas, self._prev, point, self.stroke_color, thickness, cv2.LINE_AA)
            cv2.line(self._mask, self._prev, point, 255, thickness, cv2.LINE_AA)
        self._prev = point

    # -- drawing -------------------------------------------------------------

    def render_strokes(self, frame_bgr: np.ndarray) -> np.ndarray:
        """Frame with the drawing on it. This is what the meeting sees."""
        if not self.has_strokes:
            return frame_bgr
        assert self._canvas is not None and self._mask is not None
        if self._canvas.shape[:2] != frame_bgr.shape[:2]:
            return frame_bgr
        # Use the anti-aliased mask as alpha so stroke edges stay smooth.
        a = cv2.merge([self._mask, self._mask, self._mask])
        fg = cv2.multiply(self._canvas, a, scale=1 / 255)
        bg = cv2.multiply(frame_bgr, cv2.bitwise_not(a), scale=1 / 255)
        return cv2.add(bg, fg)

    def render_overlay(self, frame_bgr: np.ndarray, now: float) -> np.ndarray:
        """Preview-only extras: cursor, clear progress, and status text."""
        show_banner = now < self._cleared_banner_until
        if not self.enabled and not show_banner:
            return frame_bgr
        out = frame_bgr.copy()
        scale = out.shape[0] / _BASE_HEIGHT

        if self.enabled and self._cursor is not None:
            c = (int(round(self._cursor[0])), int(round(self._cursor[1])))
            r = max(int(10 * scale), 4)
            if self._clear_progress > 0:
                ring = max(int(34 * scale), 12)
                cv2.circle(out, c, ring, (0, 0, 0), 4, cv2.LINE_AA)
                cv2.ellipse(
                    out, c, (ring, ring), -90, 0, 360 * self._clear_progress,
                    (255, 255, 255), 3, cv2.LINE_AA,
                )
            elif self.pen_down:
                cv2.circle(out, c, r, (0, 0, 0), 3, cv2.LINE_AA)
                cv2.circle(out, c, r, self.stroke_color, -1, cv2.LINE_AA)
            else:  # pen up (two fingers, fist, ...): hollow ring
                cv2.circle(out, c, r, (0, 0, 0), 3, cv2.LINE_AA)
                cv2.circle(out, c, r, (255, 255, 255), 2, cv2.LINE_AA)

        if show_banner:
            text = "Drawing cleared"
        elif self.enabled:
            text = "Draw: index finger | Move: 2 fingers | Clear: hold palm | D: off"
        else:
            text = ""
        if text:
            fs = 0.6 * scale
            org = (int(20 * scale), int(out.shape[0] - 24 * scale))
            cv2.putText(out, text, org, cv2.FONT_HERSHEY_SIMPLEX, fs, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(
                out, text, org, cv2.FONT_HERSHEY_SIMPLEX, fs, (255, 255, 255), 1, cv2.LINE_AA
            )
        return out
