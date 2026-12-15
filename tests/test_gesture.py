from types import SimpleNamespace
from instant_transmission.gesture import (
    DetectedHand,
    GestureResult,
    is_instant_transmission,
    is_open_palm,
    palm_center,
)


def _lm(x: float, y: float, z: float = 0.0):
    return SimpleNamespace(x=x, y=y, z=z)


def _hand(
    wrist=(0.5, 0.55),
    index_pip=(0.48, 0.40),
    index_tip=(0.50, 0.26),
    middle_pip=(0.52, 0.40),
    middle_tip=(0.52, 0.26),
    ring_pip=(0.54, 0.42),
    ring_tip=(0.54, 0.48),
    pinky_pip=(0.56, 0.43),
    pinky_tip=(0.56, 0.49),
):
    # MediaPipe hand indices used by implementation must match these slots.
    pts = [None] * 21
    pts[0] = _lm(*wrist)
    pts[6] = _lm(*index_pip)
    pts[8] = _lm(*index_tip)
    pts[10] = _lm(*middle_pip)
    pts[12] = _lm(*middle_tip)
    pts[14] = _lm(*ring_pip)
    pts[16] = _lm(*ring_tip)
    pts[18] = _lm(*pinky_pip)
    pts[20] = _lm(*pinky_tip)
    # Fill unused with wrist so attribute access is safe if probed
    for i, p in enumerate(pts):
        if p is None:
            pts[i] = _lm(*wrist)
    return pts


def _face_forehead():
    # Implementation should treat landmark 10 (MediaPipe Face Mesh) as forehead approx
    pts = [_lm(0.5, 0.5) for _ in range(468)]
    pts[10] = _lm(0.5, 0.25)
    return pts


_SIZES = ((1280, 720), (640, 360), (3840, 2160))


def test_valid_instant_transmission_pose():
    hand = _hand()
    face = _face_forehead()
    for image_size in _SIZES:
        assert is_instant_transmission(hand, face, image_size) is True


def test_rejects_when_fingers_far_from_forehead():
    hand = _hand(index_tip=(0.2, 0.8), middle_tip=(0.22, 0.8))
    face = _face_forehead()
    for image_size in _SIZES:
        assert is_instant_transmission(hand, face, image_size) is False


def test_rejects_open_palm():
    hand = _hand(
        ring_pip=(0.54, 0.40),
        ring_tip=(0.54, 0.26),
        pinky_pip=(0.56, 0.41),
        pinky_tip=(0.56, 0.27),
    )
    face = _face_forehead()
    for image_size in _SIZES:
        assert is_instant_transmission(hand, face, image_size) is False


def test_model_download_timeout_raises_runtime_error(monkeypatch, tmp_path):
    import instant_transmission.gesture as gesture

    class _Hung:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _size):
            raise TimeoutError("timed out")

    def boom(url, timeout=0):
        return _Hung()

    monkeypatch.setattr(gesture.urllib.request, "urlopen", boom)
    monkeypatch.setattr(gesture, "_MODEL_DIR", tmp_path)
    try:
        gesture._cached_model("https://example.invalid/hand.task", "hand_landmarker.task")
    except RuntimeError as exc:
        assert "timed out" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")
    assert list(tmp_path.iterdir()) == []


def test_model_download_cancelled_by_stop_callback(monkeypatch, tmp_path):
    import instant_transmission.gesture as gesture

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _size):
            return b"x" * 1024

    def fake_urlopen(url, timeout=0):
        return _Stream()

    stopped = {"n": 0}

    def should_stop():
        stopped["n"] += 1
        return stopped["n"] >= 2

    monkeypatch.setattr(gesture.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(gesture, "_MODEL_DIR", tmp_path)
    try:
        gesture._cached_model(
            "https://example.invalid/hand.task",
            "hand_landmarker.task",
            should_stop=should_stop,
        )
    except RuntimeError as exc:
        assert str(exc) == "download cancelled"
    else:
        raise AssertionError("expected RuntimeError")
    assert list(tmp_path.iterdir()) == []


def test_cached_model_skips_download(monkeypatch, tmp_path):
    import instant_transmission.gesture as gesture

    dest = tmp_path / "hand_landmarker.task"
    dest.write_bytes(b"ok")

    def boom(url, timeout=0):
        raise AssertionError("should not download")

    monkeypatch.setattr(gesture.urllib.request, "urlopen", boom)
    monkeypatch.setattr(gesture, "_MODEL_DIR", tmp_path)
    assert gesture._cached_model("https://example.invalid/hand.task", "hand_landmarker.task") == dest


def test_is_open_palm_accepts_all_fingers_extended():
    hand = _hand(
        ring_pip=(0.54, 0.40),
        ring_tip=(0.54, 0.26),
        pinky_pip=(0.56, 0.41),
        pinky_tip=(0.56, 0.27),
    )
    for image_size in _SIZES:
        assert is_open_palm(hand, image_size) is True


def test_is_open_palm_rejects_folded_fingers():
    hand = _hand()
    for image_size in _SIZES:
        assert is_open_palm(hand, image_size) is False


def test_palm_center_averages_wrist_and_mcp_joints():
    hand = _hand(wrist=(0.4, 0.6))
    for idx, x, y in ((5, 0.3, 0.4), (9, 0.4, 0.4), (13, 0.5, 0.4), (17, 0.6, 0.4)):
        hand[idx] = _lm(x, y)
    cx, cy = palm_center(hand)
    assert abs(cx - 0.44) < 1e-6
    assert abs(cy - 0.44) < 1e-6


def test_gesture_result_prefers_right_open_palm():
    left = DetectedHand(handedness="Left", is_open_palm=True, palm_center=(0.2, 0.5))
    right = DetectedHand(handedness="Right", is_open_palm=True, palm_center=(0.7, 0.5))
    res = GestureResult(instant_transmission=False, hands=(left, right))
    assert res.right_open_palm == right
    assert res.primary_hand == right
    only_left = GestureResult(instant_transmission=False, hands=(left,))
    assert only_left.right_open_palm is None
    assert only_left.primary_hand == left


def test_hand_pose_classifies_drawing_controls():
    from instant_transmission.gesture import (
        POSE_DRAW, POSE_HOVER, POSE_OTHER, POSE_PALM, hand_pose,
    )

    index_only = _hand(middle_pip=(0.52, 0.42), middle_tip=(0.52, 0.48))
    two_fingers = _hand()
    palm = _hand(ring_pip=(0.54, 0.40), ring_tip=(0.54, 0.26),
                 pinky_pip=(0.56, 0.41), pinky_tip=(0.56, 0.27))
    fist = _hand(index_pip=(0.48, 0.42), index_tip=(0.48, 0.48),
                 middle_pip=(0.52, 0.42), middle_tip=(0.52, 0.48))
    for size in _SIZES:
        assert hand_pose(index_only, size) == POSE_DRAW
        assert hand_pose(two_fingers, size) == POSE_HOVER
        assert hand_pose(palm, size) == POSE_PALM
        assert hand_pose(fist, size) == POSE_OTHER


def test_tilted_index_toward_camera_still_draws():
    """Writing tilts the finger toward the lens: short in 2D, long in 3D."""
    from instant_transmission.gesture import POSE_DRAW, hand_pose

    hand = _hand(middle_pip=(0.52, 0.42), middle_tip=(0.52, 0.48))
    hand[8] = _lm(0.49, 0.36, -0.12)  # tip barely past PIP on screen, nearer camera
    assert hand_pose(hand, (1280, 720)) == POSE_DRAW


def test_loosely_curled_middle_still_draws():
    from instant_transmission.gesture import POSE_DRAW, hand_pose

    # Middle finger half-curled (tip level with its PIP), not clearly up.
    hand = _hand(middle_pip=(0.52, 0.40), middle_tip=(0.52, 0.37))
    assert hand_pose(hand, (1280, 720)) == POSE_DRAW


def _pen_hand(thumb_tip):
    # Index loosely forward (pen grip), others folded.
    hand = _hand(middle_pip=(0.52, 0.42), middle_tip=(0.52, 0.48))
    hand[7] = _lm(0.49, 0.33)
    hand[4] = _lm(*thumb_tip)
    return hand


def test_pinch_ratio_small_when_thumb_on_index_large_when_open():
    from instant_transmission.gesture import pinch_ratio

    held = pinch_ratio(_pen_hand((0.50, 0.30)), (1280, 720))
    opened = pinch_ratio(_pen_hand((0.30, 0.45)), (1280, 720))
    assert held < 0.28 < 0.42 < opened


def test_fist_is_not_a_pinch():
    from instant_transmission.gesture import pinch_ratio

    fist = _hand(index_pip=(0.48, 0.42), index_tip=(0.48, 0.50),
                 middle_pip=(0.52, 0.42), middle_tip=(0.52, 0.48))
    fist[4] = _lm(0.48, 0.48)  # thumb resting on curled index
    from instant_transmission.gesture import is_fist

    assert is_fist(fist, (1280, 720)) is True
    assert is_fist(_pen_hand((0.50, 0.30)), (1280, 720)) is False


def test_thumbs_down_detected():
    from instant_transmission.gesture import is_thumbs_down

    # Fingers curled, thumb pointing straight down.
    hand = _hand(index_pip=(0.48, 0.42), index_tip=(0.48, 0.48),
                 middle_pip=(0.52, 0.42), middle_tip=(0.52, 0.48))
    hand[2] = _lm(0.45, 0.55)
    hand[4] = _lm(0.45, 0.75)
    assert is_thumbs_down(hand, (1280, 720)) is True
    hand[4] = _lm(0.45, 0.35)  # thumbs up
    assert is_thumbs_down(hand, (1280, 720)) is False


def test_ok_sign_vs_writing_pinch():
    from instant_transmission.gesture import is_ok_sign

    # OK: thumb tip on index tip, middle/ring/pinky straight up.
    ok = _hand(ring_pip=(0.54, 0.40), ring_tip=(0.54, 0.26),
               pinky_pip=(0.56, 0.41), pinky_tip=(0.56, 0.27),
               index_pip=(0.47, 0.42), index_tip=(0.45, 0.40))
    ok[4] = _lm(0.45, 0.41)
    assert is_ok_sign(ok, (1280, 720)) is True
    # Pen grip: same thumb contact but the back fingers are curled.
    assert is_ok_sign(_pen_hand((0.50, 0.30)), (1280, 720)) is False
    # Thumb away from the index: not OK.
    ok[4] = _lm(0.30, 0.50)
    assert is_ok_sign(ok, (1280, 720)) is False
