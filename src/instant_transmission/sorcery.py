"""Sorcerer shields: spinning orange mandalas on open palms.

- Summon: open BOTH palms toward the camera for ``summon_seconds``.
- Each shield then follows its hand while that palm stays open, and
  collapses when the hand closes. When all are gone, summon again.
- Only active while air writing is off (the caller passes ``enabled``), so
  the open palm never clashes with "hold palm to clear".

Drawing: thin bright lines go into a one-channel intensity layer, a blurred
copy of it is the glow, and both are added onto the frame in two colours
(white-gold core, orange glow) with one ``cv2.transform``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from instant_transmission.gesture import POSE_PALM, DetectedHand, GestureResult

_GROW_S = 0.35  # appear animation
_SHRINK_S = 0.25  # collapse animation
_CLOSED_GRACE_S = 0.15  # palm may read "closed" this long before collapsing
_GLOW_SCALE = 4  # glow is blurred at 1/4 size
# Additive colours (B, G, R) for core lines and glow, per unit intensity.
_CORE = (0.55, 0.85, 1.0)
_GLOW = (0.05, 0.45, 1.0)


def _palm_open(hand: DetectedHand) -> bool:
    return hand.is_open_palm or hand.pose == POSE_PALM


@dataclass
class _Spark:
    x: float
    y: float
    vx: float
    vy: float
    life: float  # seconds left
    max_life: float


@dataclass
class _Shield:
    key: str
    cx: float
    cy: float
    radius: float
    angle: float
    born: float
    level: float = 0.0  # 0..1 size factor (animated)
    closing_since: float | None = None
    dying: bool = False
    died_at: float = 0.0
    sparks: list[_Spark] = field(default_factory=list)
    spawn_acc: float = 0.0


class ShieldEffect:
    def __init__(
        self,
        *,
        summon_seconds: float = 0.4,
        size: float = 1.9,
        sparks_per_second: float = 90.0,
        seed: int | None = None,
    ) -> None:
        self.summon_seconds = max(float(summon_seconds), 0.0)
        # Shield radius as a multiple of the palm size (wrist->finger base).
        self.size = float(size)
        self.sparks_per_second = max(float(sparks_per_second), 0.0)
        self._rng = np.random.default_rng(seed)
        self._shields: dict[str, _Shield] = {}
        self._both_since: float | None = None
        self._last_now: float | None = None
        self._layer: np.ndarray | None = None

    @property
    def active(self) -> bool:
        return bool(self._shields)

    def clear(self) -> None:
        self._shields.clear()
        self._both_since = None

    # -- tracking --------------------------------------------------------------

    @staticmethod
    def _keys(hands: tuple[DetectedHand, ...]) -> list[tuple[str, DetectedHand]]:
        out: list[tuple[str, DetectedHand]] = []
        used: set[str] = set()
        for i, h in enumerate(hands):
            key = h.handedness or f"hand{i}"
            if key in used:
                key = f"{key}{i}"
            used.add(key)
            out.append((key, h))
        return out

    def update(
        self,
        result: GestureResult | None,
        frame_shape: tuple[int, ...],
        now: float,
        *,
        enabled: bool = True,
    ) -> None:
        height, width = frame_shape[:2]
        dt = 0.0 if self._last_now is None else max(now - self._last_now, 0.0)
        self._last_now = now
        hands = self._keys(result.hands) if (result is not None and enabled) else []
        open_hands = [(k, h) for k, h in hands if _palm_open(h)]

        # Summon: both palms open together, held briefly.
        if not any(not s.dying for s in self._shields.values()):
            if len(open_hands) >= 2:
                if self._both_since is None:
                    self._both_since = now
                if now - self._both_since >= self.summon_seconds:
                    for key, h in open_hands[:2]:
                        self._shields[key] = self._new_shield(key, h, width, height, now)
                    self._both_since = None
            else:
                self._both_since = None

        seen = {k: h for k, h in hands}
        for key, sh in list(self._shields.items()):
            h = seen.get(key)
            if sh.dying:
                pass
            elif h is not None and _palm_open(h):
                sh.closing_since = None
                self._follow(sh, h, width, height)
            else:
                if h is not None:
                    self._follow(sh, h, width, height)
                if sh.closing_since is None:
                    sh.closing_since = now
                if now - sh.closing_since >= _CLOSED_GRACE_S or not enabled:
                    sh.dying = True
                    sh.died_at = now
            self._animate(sh, now, dt)
            if sh.dying and sh.level <= 0.0 and not sh.sparks:
                del self._shields[key]

    def _target_radius(self, h: DetectedHand, height: int) -> float:
        return max(h.palm_size * height * self.size, 12.0)

    def _new_shield(self, key, h: DetectedHand, width, height, now) -> _Shield:
        return _Shield(
            key=key,
            cx=h.palm_center[0] * width,
            cy=h.palm_center[1] * height,
            radius=self._target_radius(h, height),
            angle=h.hand_angle,
            born=now,
        )

    def _follow(self, sh: _Shield, h: DetectedHand, width: int, height: int) -> None:
        a = 0.6  # position follows quickly; size a little slower
        sh.cx += a * (h.palm_center[0] * width - sh.cx)
        sh.cy += a * (h.palm_center[1] * height - sh.cy)
        sh.radius += 0.3 * (self._target_radius(h, height) - sh.radius)
        # Shortest way round for the hand angle.
        d = (h.hand_angle - sh.angle + math.pi) % (2 * math.pi) - math.pi
        sh.angle += 0.3 * d

    def _animate(self, sh: _Shield, now: float, dt: float) -> None:
        if sh.dying:
            sh.level = max(0.0, 1.0 - (now - sh.died_at) / _SHRINK_S)
        else:
            t = min((now - sh.born) / _GROW_S, 1.0)
            # Ease out with a small overshoot, like it snaps into place.
            sh.level = 1.0 + 0.12 * math.sin(math.pi * t) - (1.0 - t) ** 3
            sh.level = max(sh.level, 0.0)

        # Sparks: fly off the rim along the spin direction, then fade.
        for sp in sh.sparks:
            sp.x += sp.vx * dt
            sp.y += sp.vy * dt
            sp.vx *= 0.92
            sp.vy = sp.vy * 0.92 + 60.0 * dt  # slight fall
            sp.life -= dt
        sh.sparks = [sp for sp in sh.sparks if sp.life > 0]
        if sh.dying or sh.level <= 0.05:
            return
        sh.spawn_acc += self.sparks_per_second * dt * sh.level
        n = int(sh.spawn_acc)
        sh.spawn_acc -= n
        r = sh.radius * sh.level
        for _ in range(n):
            th = self._rng.uniform(0, 2 * math.pi)
            speed = self._rng.uniform(0.8, 2.2) * r
            # Tangential (spin) plus a little outward push.
            tx, ty = -math.sin(th), math.cos(th)
            ox, oy = math.cos(th), math.sin(th)
            life = self._rng.uniform(0.15, 0.45)
            sh.sparks.append(
                _Spark(
                    x=sh.cx + ox * r,
                    y=sh.cy + oy * r,
                    vx=(tx * 0.9 + ox * 0.35) * speed,
                    vy=(ty * 0.9 + oy * 0.35) * speed,
                    life=life,
                    max_life=life,
                )
            )

    # -- drawing ---------------------------------------------------------------

    def render(self, frame_bgr: np.ndarray, now: float) -> np.ndarray:
        if not self._shields:
            return frame_bgr
        h, w = frame_bgr.shape[:2]
        if self._layer is None or self._layer.shape != (h, w):
            self._layer = np.zeros((h, w), np.uint8)
        layer = self._layer
        layer.fill(0)
        for sh in self._shields.values():
            if sh.level > 0.01:
                self._draw_mandala(layer, sh, now)
            self._draw_sparks(layer, sh)

        small = cv2.resize(layer, (w // _GLOW_SCALE, h // _GLOW_SCALE), interpolation=cv2.INTER_AREA)
        k = max(int(h / 720 * 9) | 1, 3)
        glow = cv2.GaussianBlur(small, (k, k), 0)
        glow = cv2.resize(cv2.multiply(glow, 3), (w, h), interpolation=cv2.INTER_LINEAR)
        stack = cv2.merge([layer, glow])
        m = np.array([[_CORE[i], _GLOW[i]] for i in range(3)], np.float32)
        light = cv2.transform(stack, m)  # 2 channels -> BGR, saturating
        return cv2.add(frame_bgr, light)

    @staticmethod
    def _poly(cx, cy, r, n, rot) -> np.ndarray:
        return np.array(
            [
                [cx + r * math.cos(rot + 2 * math.pi * k / n), cy + r * math.sin(rot + 2 * math.pi * k / n)]
                for k in range(n)
            ],
            np.float32,
        )

    def _draw_mandala(self, layer: np.ndarray, sh: _Shield, now: float) -> None:
        R = sh.radius * sh.level
        if R < 3:
            return
        cx, cy = sh.cx, sh.cy
        t = now - sh.born
        # Spin fast while forming, then settle to a steady turn.
        spin = 1.2 * t + 2.5 * (1 - math.exp(-t * 4))
        a1 = sh.angle + spin  # outer runes
        a2 = sh.angle - 0.8 * spin  # squares, opposite way
        a3 = sh.angle + 1.6 * spin  # inner ring
        th = max(int(round(R / 60)), 1)
        lt = cv2.LINE_AA
        S = 4  # sub-pixel bits
        one = 1 << S

        def circle(r, val=255, thick=th):
            cv2.circle(layer, (int(cx * one), int(cy * one)), int(r * one), val, thick, lt, S)

        def poly(pts, val=255, thick=th):
            cv2.polylines(layer, [np.round(pts * one).astype(np.int32)], True, val, thick, lt, S)

        def line(p, q, val=255, thick=th):
            cv2.line(
                layer, (int(p[0] * one), int(p[1] * one)), (int(q[0] * one), int(q[1] * one)),
                val, thick, lt, S,
            )

        # Outer double ring with a rune band between.
        circle(R, 255, th + 1)
        circle(R * 0.9, 220)
        n = 28
        for k in range(n):
            ang = a1 + 2 * math.pi * k / n
            c, s = math.cos(ang), math.sin(ang)
            if k % 2 == 0:
                line((cx + c * R * 0.915, cy + s * R * 0.915), (cx + c * R * 0.985, cy + s * R * 0.985), 230)
            else:
                cv2.circle(
                    layer, (int((cx + c * R * 0.95) * one), int((cy + s * R * 0.95) * one)),
                    int(max(R * 0.018, 1) * one), 210, th, lt, S,
                )
        # Two crossed squares (an eight-point star) and a circle through them.
        poly(self._poly(cx, cy, R * 0.82, 4, a2), 235)
        poly(self._poly(cx, cy, R * 0.82, 4, a2 + math.pi / 4), 235)
        circle(R * 0.58, 200)
        # Inner tick ring spinning the other way.
        circle(R * 0.42, 220)
        for k in range(16):
            ang = a3 + 2 * math.pi * k / 16
            c, s = math.cos(ang), math.sin(ang)
            line((cx + c * R * 0.42, cy + s * R * 0.42), (cx + c * R * 0.5, cy + s * R * 0.5), 200)
        # Triangle and spokes in the core.
        poly(self._poly(cx, cy, R * 0.4, 3, -a2), 190)
        for k in range(8):
            ang = a3 + 2 * math.pi * k / 8
            line(
                (cx + math.cos(ang) * R * 0.12, cy + math.sin(ang) * R * 0.12),
                (cx + math.cos(ang) * R * 0.3, cy + math.sin(ang) * R * 0.3),
                170,
            )
        circle(R * 0.1, 255, th + 1)

    @staticmethod
    def _draw_sparks(layer: np.ndarray, sh: _Shield) -> None:
        for sp in sh.sparks:
            f = sp.life / sp.max_life
            val = int(255 * min(1.0, 0.4 + f))
            tail = 0.045  # seconds of motion shown as a streak
            p = (int(sp.x), int(sp.y))
            q = (int(sp.x - sp.vx * tail), int(sp.y - sp.vy * tail))
            cv2.line(layer, p, q, val, 1 if f < 0.4 else 2, cv2.LINE_AA)
