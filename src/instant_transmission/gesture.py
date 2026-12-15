# src/instant_transmission/gesture.py
"""Instant Transmission pose from hand and face landmarks.

Finger extension is a ratio, so it does not depend on frame size.
``FOREHEAD_RADIUS`` and ``FINGER_TOGETHER_DIST`` are pixels on a 1280×720
frame. Those two comparisons are mapped back onto that baseline, so the same
normalized landmarks match at other resolutions. ``image_size`` is
``(width, height)``.

Values below were checked against ``tests/test_gesture.py`` on a 1280×720
frame:

- index tip sits about 7 px from forehead landmark 10; middle tip about 27 px
- index and middle tips sit about 26 px apart
- the far-from-forehead fixture is more than 500 px from that landmark
- extended index/middle project about 1.8 times the wrist→PIP segment
- folded ring/pinky project about 0.65–0.72 times that same segment
"""

from __future__ import annotations

import math
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

# Both index and middle tips must fall inside this radius of the forehead.
# Pixels on a 1280×720 frame; scaled to the current frame before compare.
FOREHEAD_RADIUS = 90.0
# Index tip and middle tip must be at least this close (fingers together).
# Pixels on a 1280×720 frame; scaled to the current frame before compare.
FINGER_TOGETHER_DIST = 70.0
_BASELINE_WIDTH = 1280.0
_BASELINE_HEIGHT = 720.0
# Tip projection onto the wrist→PIP axis, divided by that segment's length.
# Above EXTENDED_REACH the fingertip is past the PIP (finger extended).
# Below FOLDED_REACH the fingertip is short of the PIP (finger folded).
EXTENDED_REACH = 1.25
FOLDED_REACH = 0.90

# MediaPipe Hands landmark indices.
_WRIST = 0
_THUMB_MCP = 2
_THUMB_IP = 3
_THUMB_TIP = 4
_INDEX_MCP = 5
_INDEX_PIP = 6
_INDEX_DIP = 7
_INDEX_TIP = 8
_MIDDLE_MCP = 9
_MIDDLE_PIP = 10
_MIDDLE_TIP = 12
_RING_MCP = 13
_RING_PIP = 14
_RING_TIP = 16
_PINKY_MCP = 17
_PINKY_PIP = 18
_PINKY_TIP = 20
_PALM_INDICES = (_WRIST, _INDEX_MCP, _MIDDLE_MCP, _RING_MCP, _PINKY_MCP)
# MediaPipe Face Mesh / Face Landmarker forehead landmark.
_FOREHEAD = 10

_MODEL_DIR = Path.home() / ".cache" / "shunkan-ido"
_HAND_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
    "hand_landmarker/float16/1/hand_landmarker.task"
)
_FACE_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)
# Per-read socket timeout so stop callbacks are polled every few seconds.
_READ_TIMEOUT_S = 3.0


class _Landmark(Protocol):
    x: float
    y: float


def _pixel(landmark: _Landmark, width: int, height: int) -> tuple[float, float]:
    return (landmark.x * width, landmark.y * height)


def _baseline_distance(
    a: tuple[float, float],
    b: tuple[float, float],
    width: int,
    height: int,
) -> float:
    """Distance in 1280×720 pixels, independent of the current frame size.

    ``a`` and ``b`` are pixels in the current frame. Scaling each axis by the
    baseline over the frame size keeps a normalized landmark gap on the same
    threshold at 720p and at other resolutions.
    """
    sx = _BASELINE_WIDTH / width
    sy = _BASELINE_HEIGHT / height
    return math.hypot((a[0] - b[0]) * sx, (a[1] - b[1]) * sy)


def _axis_reach(
    tip: tuple[float, float],
    pip: tuple[float, float],
    wrist: tuple[float, float],
) -> float:
    """How far the tip lies along the wrist→PIP axis, in units of that segment.

    ``1`` is exactly at the PIP. Larger values are beyond it (extended);
    smaller values are closer to the wrist (folded).
    """
    axis_x = pip[0] - wrist[0]
    axis_y = pip[1] - wrist[1]
    length_sq = axis_x * axis_x + axis_y * axis_y
    if length_sq < 1e-6:
        return 0.0
    tip_x = tip[0] - wrist[0]
    tip_y = tip[1] - wrist[1]
    return (tip_x * axis_x + tip_y * axis_y) / length_sq


def _it_fingers(hand_landmarks: list[_Landmark], image_size: tuple[int, int]) -> bool:
    """Index and middle extended, ring and pinky folded (pose without the face)."""
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_TIP:
        return False
    width, height = image_size
    if width <= 0 or height <= 0:
        return False
    wrist = _pixel(hand_landmarks[_WRIST], width, height)

    def reach(pip: int, tip: int) -> float:
        return _axis_reach(
            _pixel(hand_landmarks[tip], width, height),
            _pixel(hand_landmarks[pip], width, height),
            wrist,
        )

    return (
        reach(_INDEX_PIP, _INDEX_TIP) >= EXTENDED_REACH
        and reach(_MIDDLE_PIP, _MIDDLE_TIP) >= EXTENDED_REACH
        and reach(_RING_PIP, _RING_TIP) <= FOLDED_REACH
        and reach(_PINKY_PIP, _PINKY_TIP) <= FOLDED_REACH
    )


def is_instant_transmission(
    hand_landmarks: list[_Landmark],
    face_landmarks: list[_Landmark],
    image_size: tuple[int, int],
) -> bool:
    """Return True when the hand matches the Instant Transmission pose.

    Index and middle are extended and together, near the forehead. Ring and
    pinky are folded. ``image_size`` is ``(width, height)``.
    """
    if not hand_landmarks or not face_landmarks:
        return False
    if len(hand_landmarks) <= _PINKY_TIP or len(face_landmarks) <= _FOREHEAD:
        return False
    width, height = image_size
    if width <= 0 or height <= 0:
        return False

    wrist = _pixel(hand_landmarks[_WRIST], width, height)
    index_pip = _pixel(hand_landmarks[_INDEX_PIP], width, height)
    index_tip = _pixel(hand_landmarks[_INDEX_TIP], width, height)
    middle_pip = _pixel(hand_landmarks[_MIDDLE_PIP], width, height)
    middle_tip = _pixel(hand_landmarks[_MIDDLE_TIP], width, height)
    ring_pip = _pixel(hand_landmarks[_RING_PIP], width, height)
    ring_tip = _pixel(hand_landmarks[_RING_TIP], width, height)
    pinky_pip = _pixel(hand_landmarks[_PINKY_PIP], width, height)
    pinky_tip = _pixel(hand_landmarks[_PINKY_TIP], width, height)
    forehead = _pixel(face_landmarks[_FOREHEAD], width, height)

    if _axis_reach(index_tip, index_pip, wrist) < EXTENDED_REACH:
        return False
    if _axis_reach(middle_tip, middle_pip, wrist) < EXTENDED_REACH:
        return False
    if _axis_reach(ring_tip, ring_pip, wrist) > FOLDED_REACH:
        return False
    if _axis_reach(pinky_tip, pinky_pip, wrist) > FOLDED_REACH:
        return False
    if _baseline_distance(index_tip, forehead, width, height) > FOREHEAD_RADIUS:
        return False
    if _baseline_distance(middle_tip, forehead, width, height) > FOREHEAD_RADIUS:
        return False
    if _baseline_distance(index_tip, middle_tip, width, height) > FINGER_TOGETHER_DIST:
        return False
    return True


def is_open_palm(hand_landmarks: list[_Landmark], image_size: tuple[int, int]) -> bool:
    """Return True when index, middle, ring, and pinky fingers are all extended."""
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_TIP:
        return False
    width, height = image_size
    if width <= 0 or height <= 0:
        return False
    wrist = _pixel(hand_landmarks[_WRIST], width, height)
    fingers = (
        (_INDEX_PIP, _INDEX_TIP),
        (_MIDDLE_PIP, _MIDDLE_TIP),
        (_RING_PIP, _RING_TIP),
        (_PINKY_PIP, _PINKY_TIP),
    )
    return all(
        _axis_reach(
            _pixel(hand_landmarks[tip], width, height),
            _pixel(hand_landmarks[pip], width, height),
            wrist,
        )
        >= EXTENDED_REACH
        for pip, tip in fingers
    )


POSE_DRAW = "draw"  # only the index finger up: pen down
POSE_HOVER = "hover"  # index + middle up: pen up, cursor still follows
POSE_PALM = "palm"  # all four fingers up: hold to clear
POSE_OTHER = "other"  # fist or anything else: pen up


# Finger length tests for air drawing, in 3D (MediaPipe z is roughly on the
# x scale). Ratio = |wrist->tip| / |wrist->PIP|. A straight finger is about
# 1.6-1.9, a folded one under 1.0. 3D keeps a finger tilted toward the camera
# (a natural writing angle) from looking short.
_UP_RATIO = 1.35  # clearly extended
_PEN_RATIO = 1.15  # index is "pointing" enough to draw (lenient, allows tilt)
_PEN_REACH = 1.05  # 2D fallback: index tip just past its PIP


def _ratio_3d(hand: list[_Landmark], pip: int, tip: int, width: int, height: int) -> float:
    def p(i: int) -> tuple[float, float, float]:
        lm = hand[i]
        return (lm.x * width, lm.y * height, getattr(lm, "z", 0.0) * width)

    w, pp, tt = p(_WRIST), p(pip), p(tip)
    base = math.dist(w, pp)
    if base < 1e-6:
        return 0.0
    return math.dist(w, tt) / base


def hand_pose(hand_landmarks: list[_Landmark], image_size: tuple[int, int]) -> str:
    """Classify the hand for air drawing. Thumb is ignored.

    - draw: index pointing (tilt allowed), middle/ring/pinky not extended
    - hover: index and middle clearly extended, ring/pinky not
    - palm: all four clearly extended
    - other: anything else (fist, ...)

    The index test is lenient so you can tilt your finger while writing; the
    other fingers only count when clearly straight, so a loosely curled
    middle finger still draws.
    """
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_TIP:
        return POSE_OTHER
    width, height = image_size
    if width <= 0 or height <= 0:
        return POSE_OTHER
    wrist = _pixel(hand_landmarks[_WRIST], width, height)
    fingers = (
        (_INDEX_PIP, _INDEX_TIP),
        (_MIDDLE_PIP, _MIDDLE_TIP),
        (_RING_PIP, _RING_TIP),
        (_PINKY_PIP, _PINKY_TIP),
    )
    ratios = []
    reaches = []
    for pip, tip in fingers:
        ratios.append(_ratio_3d(hand_landmarks, pip, tip, width, height))
        reaches.append(
            _axis_reach(
                _pixel(hand_landmarks[tip], width, height),
                _pixel(hand_landmarks[pip], width, height),
                wrist,
            )
        )
    up = [r >= _UP_RATIO or a >= EXTENDED_REACH for r, a in zip(ratios, reaches)]
    index_pointing = ratios[0] >= _PEN_RATIO or reaches[0] >= _PEN_REACH

    if all(up):
        return POSE_PALM
    if up[0] and up[1] and not up[2] and not up[3]:
        return POSE_HOVER
    if index_pointing and not up[1] and not up[2] and not up[3]:
        return POSE_DRAW
    return POSE_OTHER


def _p3(lm: _Landmark, width: int, height: int) -> tuple[float, float, float]:
    return (lm.x * width, lm.y * height, getattr(lm, "z", 0.0) * width)


def _hand_scale(hand: list[_Landmark], width: int, height: int) -> float:
    """Wrist to middle-finger PIP in pixels: a size reference for this hand."""
    return math.dist(_p3(hand[_WRIST], width, height), _p3(hand[_MIDDLE_PIP], width, height))


def pinch_ratio(hand_landmarks: list[_Landmark], image_size: tuple[int, int]) -> float:
    """Thumb tip to the nearest of index tip/DIP/PIP, over hand size.

    Holding an invisible pen (thumb on the side of the index finger) gives a
    small value, about 0.1-0.25; an open thumb gives 0.5 or more. A fist also
    brings the thumb near the index: check ``is_fist`` before starting a
    stroke (but not mid-stroke, where a curled pen grip can look similar).
    """
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_TIP:
        return float("inf")
    width, height = image_size
    if width <= 0 or height <= 0:
        return float("inf")
    scale = _hand_scale(hand_landmarks, width, height)
    if scale < 1e-6:
        return float("inf")
    thumb = _p3(hand_landmarks[_THUMB_TIP], width, height)
    nearest = min(
        math.dist(thumb, _p3(hand_landmarks[i], width, height))
        for i in (_INDEX_TIP, _INDEX_DIP, _INDEX_PIP)
    )
    return nearest / scale


# Below this the index finger is curled into a fist, not holding a pen.
_FIST_INDEX_RATIO = 0.95


def is_fist(hand_landmarks: list[_Landmark], image_size: tuple[int, int]) -> bool:
    """Index finger curled tight into the palm."""
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_TIP:
        return False
    width, height = image_size
    if width <= 0 or height <= 0:
        return False
    return _ratio_3d(hand_landmarks, _INDEX_PIP, _INDEX_TIP, width, height) < _FIST_INDEX_RATIO


# OK sign: thumb tip and index tip touching (gap under this, over hand size).
_OK_TOUCH = 0.35


def is_ok_sign(hand_landmarks: list[_Landmark], image_size: tuple[int, int]) -> bool:
    """Thumb and index tips touching in a ring; middle, ring, pinky straight.

    The straight back three fingers are what set it apart from the writing
    pinch, where they are curled.
    """
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_TIP:
        return False
    width, height = image_size
    if width <= 0 or height <= 0:
        return False
    scale = _hand_scale(hand_landmarks, width, height)
    if scale < 1e-6:
        return False
    gap = math.dist(
        _p3(hand_landmarks[_THUMB_TIP], width, height),
        _p3(hand_landmarks[_INDEX_TIP], width, height),
    )
    if gap / scale >= _OK_TOUCH:
        return False
    wrist = _pixel(hand_landmarks[_WRIST], width, height)
    for pip, tip in ((_MIDDLE_PIP, _MIDDLE_TIP), (_RING_PIP, _RING_TIP), (_PINKY_PIP, _PINKY_TIP)):
        ratio = _ratio_3d(hand_landmarks, pip, tip, width, height)
        reach = _axis_reach(
            _pixel(hand_landmarks[tip], width, height),
            _pixel(hand_landmarks[pip], width, height),
            wrist,
        )
        if ratio < _UP_RATIO and reach < EXTENDED_REACH:
            return False
    return True


def pen_point(hand_landmarks: list[_Landmark]) -> tuple[float, float]:
    """Normalized point between thumb tip and index tip: the invisible nib."""
    if not hand_landmarks or len(hand_landmarks) <= _INDEX_TIP:
        return (0.0, 0.0)
    t, i = hand_landmarks[_THUMB_TIP], hand_landmarks[_INDEX_TIP]
    return ((t.x + i.x) / 2, (t.y + i.y) / 2)


def is_thumbs_down(hand_landmarks: list[_Landmark], image_size: tuple[int, int]) -> bool:
    """Thumb pointing down, the other four fingers folded."""
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_TIP:
        return False
    width, height = image_size
    if width <= 0 or height <= 0:
        return False
    scale = _hand_scale(hand_landmarks, width, height)
    if scale < 1e-6:
        return False
    tip = _p3(hand_landmarks[_THUMB_TIP], width, height)
    mcp = _p3(hand_landmarks[_THUMB_MCP], width, height)
    # Thumb tip clearly below its base joint, and pointing mostly down.
    dy = tip[1] - mcp[1]
    dx = abs(tip[0] - mcp[0])
    if dy < 0.45 * scale or dy < 1.5 * dx:
        return False
    for pip, ftip in (
        (_INDEX_PIP, _INDEX_TIP),
        (_MIDDLE_PIP, _MIDDLE_TIP),
        (_RING_PIP, _RING_TIP),
        (_PINKY_PIP, _PINKY_TIP),
    ):
        if _ratio_3d(hand_landmarks, pip, ftip, width, height) >= _UP_RATIO:
            return False
    return True


def _palm_size(hand: list[_Landmark], image_size: tuple[int, int]) -> float:
    width, height = image_size
    if height <= 0 or len(hand) <= _MIDDLE_MCP:
        return 0.0
    w, m = _pixel(hand[_WRIST], width, height), _pixel(hand[_MIDDLE_MCP], width, height)
    return math.dist(w, m) / height


def _hand_angle(hand: list[_Landmark], image_size: tuple[int, int]) -> float:
    width, height = image_size
    if len(hand) <= _MIDDLE_MCP:
        return 0.0
    w, m = _pixel(hand[_WRIST], width, height), _pixel(hand[_MIDDLE_MCP], width, height)
    return math.atan2(m[1] - w[1], m[0] - w[0])


def palm_center(hand_landmarks: list[_Landmark]) -> tuple[float, float]:
    """Return normalized ``(x, y)`` center of the palm from wrist and MCP joints."""
    if not hand_landmarks or len(hand_landmarks) <= _PINKY_MCP:
        return (0.0, 0.0)
    xs = [hand_landmarks[i].x for i in _PALM_INDICES]
    ys = [hand_landmarks[i].y for i in _PALM_INDICES]
    n = len(_PALM_INDICES)
    return (sum(xs) / n, sum(ys) / n)


@dataclass(frozen=True)
class DetectedHand:
    handedness: str
    is_open_palm: bool
    palm_center: tuple[float, float]
    pose: str = POSE_OTHER
    index_tip: tuple[float, float] = (0.0, 0.0)  # normalized (x, y)
    pinch: float = float("inf")  # thumb-to-index gap / hand size
    pen_point: tuple[float, float] = (0.0, 0.0)  # normalized nib position
    thumbs_down: bool = False
    fist: bool = False
    ok_sign: bool = False
    # Wrist to middle-finger base, as a fraction of frame height.
    palm_size: float = 0.0
    # Direction wrist -> middle-finger base, radians (image coords, y down).
    hand_angle: float = 0.0


@dataclass(frozen=True)
class GestureResult:
    instant_transmission: bool = False
    hands: tuple[DetectedHand, ...] = ()

    @property
    def right_open_palm(self) -> DetectedHand | None:
        for hand in self.hands:
            if hand.handedness == "Right" and hand.is_open_palm:
                return hand
        return None

    @property
    def primary_hand(self) -> DetectedHand | None:
        for hand in self.hands:
            if hand.handedness == "Right":
                return hand
        return self.hands[0] if self.hands else None


def _download_model(
    url: str,
    dest: Path,
    *,
    read_timeout: float = _READ_TIMEOUT_S,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """Write ``url`` to ``dest``. Raises RuntimeError on timeout or HTTP failure.

    Each socket read uses ``read_timeout`` so ``should_stop`` is checked often.
    KeyboardInterrupt and download cancellation are not wrapped.
    """
    try:
        with urllib.request.urlopen(url, timeout=read_timeout) as response:
            with dest.open("wb") as handle:
                while True:
                    if should_stop is not None and should_stop():
                        raise RuntimeError("download cancelled")
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    handle.write(chunk)
                    if should_stop is not None and should_stop():
                        raise RuntimeError("download cancelled")
    except KeyboardInterrupt:
        raise
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Failed to download model from {url}: {exc}") from exc


def _cached_model(
    url: str,
    filename: str,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> Path:
    dest = _MODEL_DIR / filename
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    if should_stop is not None and should_stop():
        raise RuntimeError("download cancelled")
    _MODEL_DIR.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(".part")
    try:
        _download_model(url, partial, should_stop=should_stop)
        if not partial.is_file() or partial.stat().st_size <= 0:
            raise RuntimeError(f"Downloaded model is empty: {url}")
        partial.replace(dest)
    finally:
        if partial.exists():
            partial.unlink(missing_ok=True)
    return dest


class GestureDetector:
    """MediaPipe Hands + Face Landmarker wrapper.

    Graphs are created on the first ``warmup`` or ``process`` call. ``close`` releases them.
    MediaPipe 1.2 ships the Tasks API, so the float16 hand and face landmarker
    models are downloaded once into ``~/.cache/shunkan-ido``.
    """

    def __init__(self, should_stop: Callable[[], bool] | None = None) -> None:
        self._should_stop = should_stop
        self._hands = None
        self._face = None
        self._timestamp_ms = 0

    def _ensure_loaded(self) -> None:
        if self._hands is not None and self._face is not None:
            return
        if self._should_stop is not None and self._should_stop():
            raise RuntimeError("download cancelled")
        import mediapipe as mp
        from mediapipe.tasks.python.core.base_options import BaseOptions
        from mediapipe.tasks.python.vision import (
            FaceLandmarker,
            FaceLandmarkerOptions,
            HandLandmarker,
            HandLandmarkerOptions,
        )
        from mediapipe.tasks.python.vision.core.vision_task_running_mode import (
            VisionTaskRunningMode,
        )

        stop = self._should_stop
        hand_path = _cached_model(_HAND_MODEL_URL, "hand_landmarker.task", should_stop=stop)
        if stop is not None and stop():
            raise RuntimeError("download cancelled")
        face_path = _cached_model(_FACE_MODEL_URL, "face_landmarker.task", should_stop=stop)
        self._mp = mp
        hands = None
        face = None
        try:
            hands = HandLandmarker.create_from_options(
                HandLandmarkerOptions(
                    base_options=BaseOptions(model_asset_path=str(hand_path)),
                    running_mode=VisionTaskRunningMode.VIDEO,
                    num_hands=2,
                    # Defaults (0.5) drop a fast-moving, motion-blurred or
                    # pinched hand; these keep tracking it through the move.
                    min_hand_detection_confidence=0.4,
                    min_hand_presence_confidence=0.3,
                    min_tracking_confidence=0.3,
                )
            )
            face = FaceLandmarker.create_from_options(
                FaceLandmarkerOptions(
                    base_options=BaseOptions(model_asset_path=str(face_path)),
                    running_mode=VisionTaskRunningMode.VIDEO,
                    num_faces=1,
                )
            )
        except Exception:
            if hands is not None:
                hands.close()
            if face is not None:
                face.close()
            raise
        self._hands = hands
        self._face = face

    def _next_timestamp_ms(self) -> int:
        now = int(time.monotonic() * 1000)
        if now <= self._timestamp_ms:
            now = self._timestamp_ms + 1
        self._timestamp_ms = now
        return now

    def warmup(self, width: int = 1280, height: int = 720) -> None:
        """Load the landmarkers and run one inference before the capture loop.

        The first video-mode call compiles the graphs. Doing that here, on a
        black frame, keeps that cost out of the first live ``dt``.
        """
        import numpy as np

        if width <= 0 or height <= 0:
            width, height = 1280, 720
        self.process(np.zeros((height, width, 3), dtype=np.uint8))

    def detect(self, frame_bgr) -> GestureResult:
        """Analyze this BGR frame for Instant Transmission and hand/palm state."""
        import cv2

        self._ensure_loaded()
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        if not rgb.flags["C_CONTIGUOUS"]:
            rgb = rgb.copy()
        mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        timestamp_ms = self._next_timestamp_ms()
        hand_result = self._hands.detect_for_video(mp_image, timestamp_ms)

        if not hand_result.hand_landmarks:
            return GestureResult()

        height, width = frame_bgr.shape[:2]
        image_size = (width, height)
        # The face is only needed to place the Instant Transmission pose, so
        # skip the face model (several ms) unless a hand has that finger shape.
        face = None
        if any(_it_fingers(h, image_size) for h in hand_result.hand_landmarks):
            face_result = self._face.detect_for_video(mp_image, timestamp_ms)
            face = face_result.face_landmarks[0] if face_result.face_landmarks else None
        handedness_list = getattr(hand_result, "handedness", None) or []

        detected_hands: list[DetectedHand] = []
        instant = False
        for idx, hand in enumerate(hand_result.hand_landmarks):
            if face is not None and is_instant_transmission(hand, face, image_size):
                instant = True
            label = ""
            if idx < len(handedness_list) and handedness_list[idx]:
                cat = handedness_list[idx][0]
                label = getattr(cat, "category_name", "") or getattr(cat, "display_name", "")
            detected_hands.append(
                DetectedHand(
                    handedness=label,
                    is_open_palm=is_open_palm(hand, image_size),
                    palm_center=palm_center(hand),
                    pose=hand_pose(hand, image_size),
                    index_tip=(hand[_INDEX_TIP].x, hand[_INDEX_TIP].y),
                    pinch=pinch_ratio(hand, image_size),
                    pen_point=pen_point(hand),
                    thumbs_down=is_thumbs_down(hand, image_size),
                    fist=is_fist(hand, image_size),
                    ok_sign=is_ok_sign(hand, image_size),
                    palm_size=_palm_size(hand, image_size),
                    hand_angle=_hand_angle(hand, image_size),
                )
            )
        return GestureResult(instant_transmission=instant, hands=tuple(detected_hands))

    def process(self, frame_bgr) -> bool:
        """Return True when this BGR frame shows the Instant Transmission pose."""
        return self.detect(frame_bgr).instant_transmission

    def close(self) -> None:
        if self._hands is not None:
            self._hands.close()
            self._hands = None
        if self._face is not None:
            self._face.close()
            self._face = None
