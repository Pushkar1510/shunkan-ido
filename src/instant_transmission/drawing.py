"""Air drawing with the index fingertip.

Controls (any hand, right hand preferred when both are up):

- Index finger pointing    -> pen down: draws (tilting the finger is fine).
- Index + middle up / fist -> pen up: move without drawing.
- Open palm held ~1 s      -> clear the drawing.
- Colours: hover the pen-up cursor over a swatch (top right of the preview)
  for half a second, press 1-6, or press C to cycle.
- ``D`` key in the preview -> turn drawing on/off.

Strokes go to everyone (``render_strokes``). The cursor, the clear progress
ring, and status text are drawn only on the local preview
(``render_overlay``), so meeting viewers never see them.
"""

from __future__ import annotations

import cv2
import numpy as np

from instant_transmission.gesture import (
    POSE_DRAW,
    POSE_OTHER,
    POSE_PALM,
    DetectedHand,
    GestureResult,
)

# (name, BGR). Keys 1-6 pick these in order.
COLORS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("cyan", (255, 220, 0)),
    ("yellow", (0, 230, 255)),
    ("pink", (180, 60, 255)),
    ("green", (80, 230, 60)),
    ("red", (40, 40, 240)),
    ("white", (255, 255, 255)),
)
_BASE_HEIGHT = 720.0
_SWATCH = 38  # px at 720p
_SWATCH_GAP = 10
_SWATCH_MARGIN = 16


def color_index(name: str) -> int:
    """Index of a colour by name (case-insensitive); ValueError if unknown."""
    names = [n for n, _ in COLORS]
    try:
        return names.index(name.strip().lower())
    except ValueError:
        raise ValueError(f"unknown colour {name!r}; choose from {', '.join(names)}") from None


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
        stroke_thickness: int = 3,
        color: int = 0,
        smoothing: float = 0.45,
        pen_down_frames: int = 2,
        pen_up_grace_frames: int = 4,
        swatch_dwell_seconds: float = 0.5,
        clear_hold_seconds: float = 1.0,
        max_jump_ratio: float = 0.15,
    ) -> None:
        self.enabled = enabled
        self.stroke_thickness = max(int(stroke_thickness), 1)
        self.color = int(color) % len(COLORS)
        # Unclear poses (not a clear pen-up sign) keep the pen down this long,
        # so a finger that tilts or blurs mid-stroke does not break the line.
        self.pen_up_grace_frames = max(int(pen_up_grace_frames), 0)
        self.swatch_dwell_seconds = max(float(swatch_dwell_seconds), 0.0)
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
        self._grace = 0
        self._swatch_hover: int | None = None
        self._swatch_since = 0.0
        self._frame_hw: tuple[int, int] = (0, 0)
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
    def stroke_color(self) -> tuple[int, int, int]:
        return COLORS[self.color][1]

    def set_color(self, index: int) -> None:
        self.color = int(index) % len(COLORS)

    def next_color(self) -> str:
        self.set_color(self.color + 1)
        return COLORS[self.color][0]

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
        self._grace = 0
        self._swatch_hover = None
        self._pose = None
        self._palm_since = None
        self._palm_fired = False
        self._clear_progress = 0.0

    def _ensure_canvas(self, height: int, width: int) -> None:
        if self._canvas is None or self._canvas.shape[:2] != (height, width):
            self._canvas = np.zeros((height, width, 3), dtype=np.uint8)
            self._mask = np.zeros((height, width), dtype=np.uint8)
            self._prev = None

    def _swatch_rects(self) -> list[tuple[int, int, int, int]]:
        """(x0, y0, x1, y1) per colour, top-right of the frame."""
        h, w = self._frame_hw
        sc = h / _BASE_HEIGHT if h else 1.0
        size, gap, margin = int(_SWATCH * sc), int(_SWATCH_GAP * sc), int(_SWATCH_MARGIN * sc)
        n = len(COLORS)
        x = w - margin - n * size - (n - 1) * gap
        rects = []
        for i in range(n):
            x0 = x + i * (size + gap)
            rects.append((x0, margin, x0 + size, margin + size))
        return rects

    def _swatch_at(self, point: np.ndarray) -> int | None:
        px, py = float(point[0]), float(point[1])
        for i, (x0, y0, x1, y1) in enumerate(self._swatch_rects()):
            if x0 <= px <= x1 and y0 <= py <= y1:
                return i
        return None

    # -- per frame -----------------------------------------------------------

    def update(self, result: GestureResult, frame_shape: tuple[int, ...], now: float) -> None:
        height, width = frame_shape[:2]
        self._frame_hw = (height, width)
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

        # Index pointing: pen down after a short streak, so a one-frame blip
        # of the pose does not leave a dot. While down, an unclear pose
        # ("other") is tolerated for a few frames; a clear sign (two fingers,
        # palm) lifts at once.
        if hand.pose == POSE_DRAW:
            self._draw_streak += 1
            self._grace = 0
        elif hand.pose == POSE_OTHER and self.pen_down and self._grace < self.pen_up_grace_frames:
            self._grace += 1
        else:
            self._draw_streak = 0
            self._grace = 0
            self._prev = None
            self._update_swatch(now)
            return
        self._swatch_hover = None
        if not self.pen_down:
            return

        point = (int(round(self._cursor[0])), int(round(self._cursor[1])))
        if self._prev is not None:
            assert self._canvas is not None and self._mask is not None
            thickness = max(int(round(self.stroke_thickness * height / _BASE_HEIGHT)), 1)
            # Colour layer is solid and a bit wider; only the mask is
            # anti-aliased, so edges are not darkened twice when blended.
            cv2.line(self._canvas, self._prev, point, self.stroke_color, thickness + 2, cv2.LINE_8)
            cv2.line(self._mask, self._prev, point, 255, thickness, cv2.LINE_AA)
        self._prev = point

    def _update_swatch(self, now: float) -> None:
        """Pen-up cursor resting on a swatch for a moment picks that colour."""
        assert self._cursor is not None
        idx = self._swatch_at(self._cursor)
        if idx is None:
            self._swatch_hover = None
            return
        if idx != self._swatch_hover:
            self._swatch_hover = idx
            self._swatch_since = now
        elif now - self._swatch_since >= self.swatch_dwell_seconds:
            self.set_color(idx)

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

        if self.enabled:
            self._draw_palette(out, now)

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
            text = "Draw: point | Move: 2 fingers | Clear: hold palm | Colour: 1-6/C | D: off"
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

    def _draw_palette(self, out: np.ndarray, now: float) -> None:
        for i, (x0, y0, x1, y1) in enumerate(self._swatch_rects()):
            cv2.rectangle(out, (x0, y0), (x1, y1), COLORS[i][1], -1)
            selected = i == self.color
            cv2.rectangle(
                out, (x0, y0), (x1, y1),
                (255, 255, 255) if selected else (0, 0, 0), 3 if selected else 1,
            )
            if i == self._swatch_hover and i != self.color and self.swatch_dwell_seconds > 0:
                frac = min((now - self._swatch_since) / self.swatch_dwell_seconds, 1.0)
                cv2.rectangle(
                    out, (x0, y1 + 3), (x0 + int((x1 - x0) * frac), y1 + 7), (255, 255, 255), -1
                )
