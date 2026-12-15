"""Air writing: hold an invisible pen and write on the video.

Controls (right hand preferred when both are up):

- OK sign held ~0.5 s        -> turn air writing on / off (starts off).
- Pinch (thumb on the side of the index finger, like holding a pen)
                             -> pen down: writes. Open the thumb to lift.
- Open palm held ~1 s        -> clear everything.
- Thumbs-down held ~0.5 s    -> undo the last stroke (or press Z).
- Colours: rest the lifted pen on a swatch (top right of the preview) for
  half a second, press 1-6, or press C to cycle.
- ``D`` key in the preview   -> same as the OK sign.

While off, nothing is drawn and existing strokes are hidden (not deleted);
they come back when writing is turned on again.

Paper feel:

- Every stroke is kept as timed points. When the pen lifts, the last
  ``tail_trim_seconds`` of the stroke are dropped: that is the moment the
  hand was letting go, which otherwise leaves a hook (P turning into R).
- Strokes are drawn as smooth curves (Catmull-Rom) with pen-like width:
  thinner when moving fast, tapered at both ends.

Strokes go to everyone (``render_strokes``). The cursor, progress rings,
palette, and hint text are only on the local preview (``render_overlay``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from instant_transmission.gesture import POSE_PALM, DetectedHand, GestureResult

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
_SHIFT = 4  # sub-pixel bits for cv2.circle
_ONE = 1 << _SHIFT
_MIN_TRIM_S = 0.02  # always drop the very last sample of a stroke
_TURN_COS = math.cos(math.radians(50))  # sharper turn than this = let-go flick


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


@dataclass
class Stroke:
    color: tuple[int, int, int]
    # (x, y, t, width_px) per sample; width already includes the speed effect.
    points: list[tuple[float, float, float, float]] = field(default_factory=list)


def _catmull_rom(p0, p1, p2, p3, n: int):
    """``n`` samples from p1 (inclusive) toward p2 (exclusive)."""
    for k in range(n):
        t = k / n
        t2, t3 = t * t, t * t * t
        yield tuple(
            0.5
            * (
                2 * b
                + (-a + c) * t
                + (2 * a - 5 * b + 4 * c - d) * t2
                + (-a + 3 * b - 3 * c + d) * t3
            )
            for a, b, c, d in zip(p0, p1, p2, p3)
        )


def _taper(i: int, n: int) -> float:
    """Width factor for sample i of n: soft start and end like a real nib."""
    ramp = (0.55, 0.8)
    if i < len(ramp):
        f = ramp[i]
    else:
        f = 1.0
    j = n - 1 - i
    if j < len(ramp):
        f = min(f, ramp[j])
    return f


class DrawingBoard:
    def __init__(
        self,
        *,
        enabled: bool = False,
        stroke_thickness: int = 3,
        color: int = 0,
        smoothing: float = 0.5,
        pen_down_frames: int = 2,
        pinch_on: float = 0.28,
        pinch_off: float = 0.42,
        tail_trim_seconds: float = 0.12,
        clear_hold_seconds: float = 1.0,
        undo_hold_seconds: float = 0.5,
        toggle_hold_seconds: float = 0.5,
        swatch_dwell_seconds: float = 0.5,
        max_jump_ratio: float = 0.15,
        lost_grace_seconds: float = 0.25,
        debug: bool = False,
    ) -> None:
        self.enabled = enabled
        self.stroke_thickness = max(float(stroke_thickness), 1.0)
        self.color = int(color) % len(COLORS)
        # Weight of the newest nib sample (1 = no smoothing).
        self.smoothing = float(np.clip(smoothing, 0.05, 1.0))
        self.pen_down_frames = max(int(pen_down_frames), 1)
        # Hysteresis: touch below pinch_on, release above pinch_off.
        self.pinch_on = float(pinch_on)
        self.pinch_off = max(float(pinch_off), self.pinch_on)
        self.tail_trim_seconds = max(float(tail_trim_seconds), 0.0)
        self.clear_hold_seconds = max(float(clear_hold_seconds), 0.0)
        self.undo_hold_seconds = max(float(undo_hold_seconds), 0.0)
        self.toggle_hold_seconds = max(float(toggle_hold_seconds), 0.0)
        self.swatch_dwell_seconds = max(float(swatch_dwell_seconds), 0.0)
        self.max_jump_ratio = float(np.clip(max_jump_ratio, 0.02, 1.0))
        # Motion blur can make the tracker drop the hand for a few frames;
        # a stroke survives a gap this long and joins up when it is back.
        self.lost_grace_seconds = max(float(lost_grace_seconds), 0.0)
        self.debug = debug
        self._last_seen: float | None = None
        self._dbg: str = "no hand"
        self._fps_t: list[float] = []

        self.strokes: list[Stroke] = []
        self._active: Stroke | None = None
        self._frame_hw: tuple[int, int] = (0, 0)
        self._canvas: np.ndarray | None = None  # committed strokes, colour
        self._mask: np.ndarray | None = None  # committed strokes, alpha
        self._a_canvas: np.ndarray | None = None  # active stroke layers
        self._a_mask: np.ndarray | None = None
        self._a_drawn = 0  # active samples already rasterized

        self._cursor: np.ndarray | None = None  # smoothed nib, float px
        self._pinched = False
        self._pinch_streak = 0
        self._pending: list[tuple[float, float, float]] = []
        self._last_width: float | None = None
        self._pose: str | None = None
        self._holds: dict[str, float | None] = {"clear": None, "undo": None, "toggle": None}
        self._fired: dict[str, bool] = {"clear": False, "undo": False, "toggle": False}
        self._toggle_progress = 0.0
        self._clear_progress = 0.0
        self._undo_progress = 0.0
        self._swatch_hover: int | None = None
        self._swatch_since = 0.0
        self._banner = ""
        self._banner_until = 0.0

    # -- public state ----------------------------------------------------------

    @property
    def pen_down(self) -> bool:
        return self._active is not None

    @property
    def stroke_color(self) -> tuple[int, int, int]:
        return COLORS[self.color][1]

    @property
    def has_strokes(self) -> bool:
        return bool(self.strokes) or (self._active is not None and len(self._active.points) > 0)

    def set_color(self, index: int) -> None:
        self.color = int(index) % len(COLORS)

    def next_color(self) -> str:
        self.set_color(self.color + 1)
        return COLORS[self.color][0]

    def toggle(self) -> bool:
        """Turn writing on/off. Strokes are hidden while off, not deleted."""
        self._lift(commit=True)
        self.enabled = not self.enabled
        self._cursor = None
        return self.enabled

    def clear(self) -> None:
        self.strokes.clear()
        self._active = None
        self._reset_layers()

    def undo(self) -> bool:
        """Remove the most recent stroke. Returns False if there was none."""
        if self._active is not None:
            self._active = None
            self._reset_active_layer()
            return True
        if not self.strokes:
            return False
        self.strokes.pop()
        self._rebuild()
        return True

    # -- layers ----------------------------------------------------------------

    def _ensure_layers(self, height: int, width: int) -> None:
        if self._canvas is None or self._canvas.shape[:2] != (height, width):
            self._frame_hw = (height, width)
            self._canvas = np.zeros((height, width, 3), np.uint8)
            self._mask = np.zeros((height, width), np.uint8)
            self._a_canvas = np.zeros((height, width, 3), np.uint8)
            self._a_mask = np.zeros((height, width), np.uint8)
            self._a_drawn = 0
            self._rebuild()

    def _reset_layers(self) -> None:
        if self._canvas is not None:
            self._canvas.fill(0)
            self._mask.fill(0)
        self._reset_active_layer()

    def _reset_active_layer(self) -> None:
        if self._a_canvas is not None:
            self._a_canvas.fill(0)
            self._a_mask.fill(0)
        self._a_drawn = 0

    def _rebuild(self) -> None:
        if self._canvas is None:
            return
        self._canvas.fill(0)
        self._mask.fill(0)
        for stroke in self.strokes:
            self._raster(stroke, self._canvas, self._mask, 0, final=True)
        self._reset_active_layer()
        if self._active is not None:
            self._a_drawn = self._raster(
                self._active, self._a_canvas, self._a_mask, 0, final=False
            )

    def _stamp(self, canvas, mask, x: float, y: float, r: float, color) -> None:
        cx, cy = int(round(x * _ONE)), int(round(y * _ONE))
        # Colour layer solid and slightly larger; only the alpha is smoothed,
        # so edges are not darkened twice when blended.
        cv2.circle(canvas, (cx, cy), int(round((r + 1.0) * _ONE)), color, -1, cv2.LINE_8, _SHIFT)
        cv2.circle(mask, (cx, cy), int(round(r * _ONE)), 255, -1, cv2.LINE_AA, _SHIFT)

    def _raster(self, stroke: Stroke, canvas, mask, start: int, *, final: bool) -> int:
        """Draw curve segments of ``stroke`` from sample ``start``.

        While a stroke is live, the newest segment waits for one more sample
        (the curve needs it). Returns the index drawn up to.
        """
        pts = stroke.points
        n = len(pts)
        if n == 0:
            return 0
        if n == 1:
            if final:
                x, y, _, w = pts[0]
                self._stamp(canvas, mask, x, y, max(w * 0.9, 1.0), stroke.color)
            return 1 if final else 0
        last = n - 1 if final else n - 2  # segments i -> i+1 for i < last
        for i in range(start, max(last, 0)):
            p0 = pts[max(i - 1, 0)]
            p1, p2 = pts[i], pts[i + 1]
            p3 = pts[min(i + 2, n - 1)]
            w1 = p1[3] * (_taper(i, n) if final else _taper(i, 10**6))
            w2 = p2[3] * (_taper(i + 1, n) if final else _taper(i + 1, 10**6))
            seg = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            r_min = max(min(w1, w2) / 2, 0.5)
            steps = max(int(seg / max(r_min * 0.5, 0.5)), 1)
            for k, (x, y) in enumerate(
                _catmull_rom(p0[:2], p1[:2], p2[:2], p3[:2], steps)
            ):
                w = w1 + (w2 - w1) * (k / steps)
                self._stamp(canvas, mask, x, y, max(w / 2, 0.5), stroke.color)
        if final:
            x, y, _, w = pts[-1]
            self._stamp(canvas, mask, x, y, max(w * _taper(n - 1, n) / 2, 0.5), stroke.color)
        return max(last, start)

    # -- pen -------------------------------------------------------------------

    def _width_for(self, speed_px_s: float, height: int) -> float:
        """Pen width in px: thinner when fast, like ink that has less time to spread."""
        scale = height / _BASE_HEIGHT
        v = speed_px_s / max(scale, 1e-6)  # speed at 720p
        factor = float(np.clip(1.25 - v / 1600.0, 0.55, 1.25))
        w = self.stroke_thickness * scale * factor
        if self._last_width is not None:
            w = self._last_width + 0.35 * (w - self._last_width)
        self._last_width = w
        return w

    def _lift(self, *, commit: bool) -> None:
        """End the live stroke, trimming the let-go tail before keeping it."""
        stroke = self._active
        self._active = None
        self._pinched = False
        self._pinch_streak = 0
        self._pending.clear()
        self._last_width = None
        if stroke is None:
            return
        self._reset_active_layer()
        if not commit or not stroke.points:
            return
        stroke.points = self._trim_tail(stroke.points)
        self.strokes.append(stroke)
        if self._canvas is not None:
            self._raster(stroke, self._canvas, self._mask, 0, final=True)

    def _trim_tail(self, pts: list) -> list:
        """Drop the let-go flick at the end of a stroke.

        Within the last ``tail_trim_seconds``, look for a sharp turn away
        from the direction the stroke was heading: that is the hand letting
        go, so cut there. With no turn (a clean stop), only the final
        ``_MIN_TRIM_S`` is dropped, so stems and lines keep their length.
        At most half the stroke goes, so a quick dot survives.
        """
        if len(pts) < 2 or self.tail_trim_seconds <= 0:
            return pts
        t_start, t_end = pts[0][2], pts[-1][2]
        window = min(self.tail_trim_seconds, (t_end - t_start) / 2)
        w0 = t_end - window
        first = next((i for i, p in enumerate(pts) if p[2] > w0), len(pts))
        cut_t = t_end - min(_MIN_TRIM_S, window)
        if first >= 2:
            # Heading just before the window.
            ref = (pts[first - 1][0] - pts[max(first - 3, 0)][0],
                   pts[first - 1][1] - pts[max(first - 3, 0)][1])
            ref_len = math.hypot(*ref)
            for i in range(first, len(pts)):
                d = (pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
                d_len = math.hypot(*d)
                if ref_len < 1e-6 or d_len < 2.0:  # ignore jitter-sized steps
                    continue
                cos = (ref[0] * d[0] + ref[1] * d[1]) / (ref_len * d_len)
                if cos < _TURN_COS:
                    cut_t = pts[i - 1][2]
                    break
                ref, ref_len = d, d_len
        return [p for p in pts if p[2] <= cut_t] or pts[:1]

    # -- swatches --------------------------------------------------------------

    def _swatch_rects(self) -> list[tuple[int, int, int, int]]:
        """(x0, y0, x1, y1) per colour, top-right of the frame."""
        h, w = self._frame_hw
        sc = h / _BASE_HEIGHT if h else 1.0
        size, gap, margin = int(_SWATCH * sc), int(_SWATCH_GAP * sc), int(_SWATCH_MARGIN * sc)
        n = len(COLORS)
        x = w - margin - n * size - (n - 1) * gap
        return [
            (x + i * (size + gap), margin, x + i * (size + gap) + size, margin + size)
            for i in range(n)
        ]

    def _swatch_at(self, point: np.ndarray) -> int | None:
        px, py = float(point[0]), float(point[1])
        for i, (x0, y0, x1, y1) in enumerate(self._swatch_rects()):
            if x0 <= px <= x1 and y0 <= py <= y1:
                return i
        return None

    def _update_swatch(self, now: float) -> None:
        """A lifted pen resting on a swatch for a moment picks that colour."""
        idx = self._swatch_at(self._cursor) if self._cursor is not None else None
        if idx is None:
            self._swatch_hover = None
            return
        if idx != self._swatch_hover:
            self._swatch_hover = idx
            self._swatch_since = now
        elif now - self._swatch_since >= self.swatch_dwell_seconds:
            self.set_color(idx)

    def _hold(self, name: str, active: bool, seconds: float, now: float) -> tuple[float, bool]:
        """Track a held gesture. Returns (progress 0..1, fired this frame)."""
        if not active:
            self._holds[name] = None
            self._fired[name] = False
            return 0.0, False
        if self._holds[name] is None:
            self._holds[name] = now
        held = now - self._holds[name]
        progress = 1.0 if seconds <= 0 else min(held / seconds, 1.0)
        if progress >= 1.0 and not self._fired[name]:
            self._fired[name] = True
            return progress, True
        return progress, False

    def _flash(self, text: str, now: float) -> None:
        self._banner = text
        self._banner_until = now + 1.0

    # -- per frame -------------------------------------------------------------

    def update(self, result: GestureResult, frame_shape: tuple[int, ...], now: float) -> None:
        height, width = frame_shape[:2]
        self._ensure_layers(height, width)
        self._fps_t = [t for t in self._fps_t if now - t < 1.0] + [now]
        seen = _pick_hand(result)

        # OK sign held: toggle on/off. Checked even while off. Must be
        # released before it can toggle again.
        ok = seen is not None and seen.ok_sign
        self._toggle_progress, do_toggle = self._hold(
            "toggle", ok, self.toggle_hold_seconds, now
        )
        if ok:
            # Forming the OK ring brings thumb to index, which can look like
            # a pinch for a frame or two: drop a stroke that only just began.
            active = self._active
            short = active is not None and (
                len(active.points) < 2 or now - active.points[0][2] < 0.3
            )
            self._lift(commit=not short)
            if seen is not None:
                self._cursor = np.array(
                    [seen.pen_point[0] * width, seen.pen_point[1] * height], np.float32
                )
            self._dbg = "OK sign"
            if do_toggle:
                on = self.toggle()
                self._cursor = np.array(
                    [seen.pen_point[0] * width, seen.pen_point[1] * height], np.float32
                )
                self._flash("Air writing ON" if on else "Air writing OFF", now)
            return

        hand = seen if self.enabled else None
        if hand is None:
            self._dbg = "no hand"
            if (
                self.enabled
                and self._active is not None
                and self._last_seen is not None
                and now - self._last_seen <= self.lost_grace_seconds
            ):
                self._dbg = "hand lost (holding stroke)"
                return  # keep the stroke open; it joins up when the hand is back
            self._last_seen = None
            self._lift(commit=True)
            self._cursor = None
            self._pose = None
            self._hold("clear", False, 0, now)
            self._hold("undo", False, 0, now)
            self._clear_progress = self._undo_progress = 0.0
            self._swatch_hover = None
            return

        raw = np.array(
            [
                np.clip(hand.pen_point[0] * width, 0, width - 1),
                np.clip(hand.pen_point[1] * height, 0, height - 1),
            ],
            dtype=np.float32,
        )
        # Allow a bigger move after a gap (lost frames / slow frame):
        # the limit is per 1/30 s of elapsed time.
        gap = 0.0 if self._last_seen is None else max(now - self._last_seen, 0.0)
        self._last_seen = now
        max_jump = (
            self.max_jump_ratio * float(np.hypot(width, height)) * max(1.0, gap * 30.0)
        )
        jumped = self._cursor is not None and float(np.hypot(*(raw - self._cursor))) > max_jump
        if self._cursor is None or jumped:
            self._cursor = raw
        else:
            self._cursor += self.smoothing * (raw - self._cursor)
        self._pose = hand.pose

        # Held gestures: open palm clears, thumbs-down undoes.
        palm = hand.pose == POSE_PALM
        self._clear_progress, do_clear = self._hold(
            "clear", palm, self.clear_hold_seconds, now
        )
        self._undo_progress, do_undo = self._hold(
            "undo", hand.thumbs_down and not palm, self.undo_hold_seconds, now
        )
        if palm or hand.thumbs_down:
            self._lift(commit=True)
            if do_clear:
                self.clear()
                self._flash("Cleared", now)
            if do_undo and self.undo():
                self._flash("Undo", now)
            return

        # Pinch with hysteresis decides pen down / up. A fist is rejected
        # only when starting: mid-stroke a curled pen grip can look like one.
        if self._pinched:
            self._pinched = hand.pinch < self.pinch_off
        else:
            self._pinched = hand.pinch < self.pinch_on and not hand.fist
        self._dbg = (
            f"pinch {hand.pinch:.2f} (on<{self.pinch_on:.2f} off>{self.pinch_off:.2f})"
            f"{' fist' if hand.fist else ''} pose={hand.pose} "
            f"{'PEN DOWN' if self._pinched else 'pen up'}"
        )
        self._pinch_streak = self._pinch_streak + 1 if self._pinched else 0

        if not self._pinched or jumped:
            self._lift(commit=True)
            if not self._pinched:
                self._update_swatch(now)
            return
        self._swatch_hover = None
        if self._pinch_streak == 1:
            # Nib touches down: start exactly at the fingers, not where the
            # smoothed cursor is still catching up from.
            self._cursor = raw
        x, y = float(self._cursor[0]), float(self._cursor[1])
        if self._pinch_streak < self.pen_down_frames:
            # Not confirmed yet: remember where the nib was, so the stroke
            # keeps its true start once the pinch holds.
            self._pending.append((x, y, now))
            return

        if self._active is None:
            self._active = Stroke(color=self.stroke_color)
            for qx, qy, qt in self._pending:
                self._add_point(qx, qy, qt, height)
            self._pending.clear()
        self._add_point(x, y, now, height)
        self._a_drawn = self._raster(
            self._active, self._a_canvas, self._a_mask, self._a_drawn, final=False
        )

    def _add_point(self, x: float, y: float, now: float, height: int) -> None:
        assert self._active is not None
        pts = self._active.points
        speed = 0.0
        if pts:
            px, py, pt, _ = pts[-1]
            step = math.hypot(x - px, y - py)
            if step < 0.4:
                return  # still: no new sample, avoids blobs
            speed = step / max(now - pt, 1e-3)
        pts.append((x, y, now, self._width_for(speed, height)))

    # -- rendering -------------------------------------------------------------

    @staticmethod
    def _composite(frame: np.ndarray, canvas: np.ndarray, mask: np.ndarray) -> np.ndarray:
        a = cv2.merge([mask, mask, mask])
        fg = cv2.multiply(canvas, a, scale=1 / 255)
        bg = cv2.multiply(frame, cv2.bitwise_not(a), scale=1 / 255)
        return cv2.add(bg, fg)

    def render_strokes(self, frame_bgr: np.ndarray) -> np.ndarray:
        """Frame with the writing on it. This is what the meeting sees."""
        if self._canvas is None or self._canvas.shape[:2] != frame_bgr.shape[:2]:
            return frame_bgr
        if not self.enabled:
            return frame_bgr  # hidden while off
        out = frame_bgr
        if self.strokes:
            out = self._composite(out, self._canvas, self._mask)
        if self._active is not None and self._a_drawn > 0:
            out = self._composite(out, self._a_canvas, self._a_mask)
        return out

    def render_overlay(self, frame_bgr: np.ndarray, now: float) -> np.ndarray:
        """Preview-only extras: cursor, hold rings, palette, and hint text."""
        show_banner = now < self._banner_until
        toggling = self._toggle_progress > 0
        if not self.enabled and not show_banner and not self.debug and not toggling:
            return frame_bgr
        out = frame_bgr.copy()
        scale = out.shape[0] / _BASE_HEIGHT

        if self.enabled:
            self._draw_palette(out, now)

        if (self.enabled or toggling) and self._cursor is not None:
            c = (int(round(self._cursor[0])), int(round(self._cursor[1])))
            r = max(int(7 * scale), 3)
            progress = max(self._clear_progress, self._undo_progress, self._toggle_progress)
            if progress > 0:
                ring = max(int(34 * scale), 12)
                cv2.circle(out, c, ring, (0, 0, 0), 4, cv2.LINE_AA)
                cv2.ellipse(
                    out, c, (ring, ring), -90, 0, 360 * progress,
                    (255, 255, 255), 3, cv2.LINE_AA,
                )
            elif self.pen_down:
                cv2.circle(out, c, max(r // 2, 2), self.stroke_color, -1, cv2.LINE_AA)
            else:  # lifted pen: hollow ring in the pen colour
                cv2.circle(out, c, r, (0, 0, 0), 3, cv2.LINE_AA)
                cv2.circle(out, c, r, self.stroke_color, 1, cv2.LINE_AA)

        if self.debug:
            fps = len(self._fps_t)
            line = f"[debug] {fps} fps | {self._dbg}"
            org = (int(20 * scale), int(40 * scale))
            for color, th in (((0, 0, 0), 3), ((0, 255, 255), 1)):
                cv2.putText(
                    out, line, org, cv2.FONT_HERSHEY_SIMPLEX, 0.55 * scale, color, th, cv2.LINE_AA
                )

        if show_banner:
            text = self._banner
        elif self.enabled:
            text = "Write: pinch | Clear: hold palm | Undo: thumbs down / Z | Colour: 1-6/C | Off: OK sign"
        else:
            text = ""
        if text:
            fs = 0.55 * scale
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
