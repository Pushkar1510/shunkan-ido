import numpy as np

from instant_transmission.drawing import COLORS, DrawingBoard
from instant_transmission.gesture import (
    POSE_OTHER,
    POSE_PALM,
    DetectedHand,
    GestureResult,
)

SHAPE = (360, 640, 3)
PINCH = 0.1
OPEN = 0.8


def _hand(x, y, pinch=OPEN, pose=POSE_OTHER, thumbs_down=False, handedness="Right", ok=False):
    return GestureResult(
        hands=(
            DetectedHand(
                handedness=handedness,
                is_open_palm=pose == POSE_PALM,
                palm_center=(x, y),
                pose=pose,
                index_tip=(x, y),
                pinch=pinch,
                pen_point=(x, y),
                thumbs_down=thumbs_down,
                ok_sign=ok,
            ),
        )
    )


def _board(**kw):
    kw.setdefault("enabled", True)
    kw.setdefault("smoothing", 1.0)
    kw.setdefault("pen_down_frames", 1)
    return DrawingBoard(**kw)


def _write(b, xs, y, t0=0.0, dt=0.033):
    t = t0
    for x in xs:
        b.update(_hand(x, y, PINCH), SHAPE, t)
        t += dt
    return t


def _ink(b):
    return b.render_strokes(np.zeros(SHAPE, np.uint8))


def test_pinch_writes_and_open_thumb_lifts():
    b = _board()
    t = _write(b, np.linspace(0.2, 0.5, 15), 0.5)
    b.update(_hand(0.5, 0.5, OPEN), SHAPE, t)
    assert not b.pen_down
    assert len(b.strokes) == 1
    assert _ink(b)[180, int(0.3 * 640)].any()


def test_moving_without_pinch_leaves_no_ink():
    b = _board()
    for i, x in enumerate(np.linspace(0.2, 0.8, 20)):
        b.update(_hand(x, 0.5, OPEN), SHAPE, i * 0.033)
    assert not b.has_strokes


def test_pinch_hysteresis_keeps_pen_down_in_between():
    b = _board(pinch_on=0.28, pinch_off=0.42)
    b.update(_hand(0.2, 0.5, 0.35), SHAPE, 0.0)  # between: not yet down
    assert not b.pen_down
    b.update(_hand(0.2, 0.5, 0.2), SHAPE, 0.03)
    b.update(_hand(0.22, 0.5, 0.35), SHAPE, 0.06)  # between: stays down
    assert b.pen_down
    b.update(_hand(0.24, 0.5, 0.5), SHAPE, 0.09)
    assert not b.pen_down


def test_lift_trims_the_let_go_tail():
    """Writing a P: the release flick must not become an R leg."""
    b = _board(tail_trim_seconds=0.12)
    t = _write(b, np.linspace(0.2, 0.4, 20), 0.5)  # 0.66 s of real stroke
    # Hand lets go: 4 frames (0.13 s) of a flick down-right, still pinched.
    for k in range(4):
        b.update(_hand(0.4 + 0.02 * k, 0.5 + 0.04 * k, PINCH), SHAPE, t)
        t += 0.033
    b.update(_hand(0.5, 0.7, OPEN), SHAPE, t)
    ink = _ink(b)
    assert ink[180, int(0.3 * 640)].any()  # the real stroke stays
    assert not ink[int(0.62 * 360), int(0.46 * 640)].any()  # the flick is gone


def test_quick_dot_survives_trim():
    b = _board()
    b.update(_hand(0.5, 0.5, PINCH), SHAPE, 0.0)
    b.update(_hand(0.5, 0.5, OPEN), SHAPE, 0.05)
    assert len(b.strokes) == 1
    assert _ink(b)[180, 320].any()


def test_fast_strokes_are_thinner():
    slow, fast = _board(), _board()
    _write(slow, np.linspace(0.2, 0.3, 30), 0.5)
    _write(fast, np.linspace(0.2, 0.8, 30), 0.5)
    w_slow = np.median([p[3] for p in slow._active.points[3:]])
    w_fast = np.median([p[3] for p in fast._active.points[3:]])
    assert w_fast < w_slow


def test_thumbs_down_hold_undoes_last_stroke_once():
    b = _board(undo_hold_seconds=0.5)
    t = _write(b, np.linspace(0.2, 0.4, 10), 0.3)
    b.update(_hand(0.4, 0.3, OPEN), SHAPE, t)
    t = _write(b, np.linspace(0.2, 0.4, 10), 0.7, t + 0.1)
    b.update(_hand(0.4, 0.7, OPEN), SHAPE, t)
    assert len(b.strokes) == 2
    for k in range(25):  # hold thumbs down ~0.8 s
        b.update(_hand(0.5, 0.5, thumbs_down=True), SHAPE, t + 0.1 + k * 0.033)
    assert len(b.strokes) == 1
    ink = _ink(b)
    assert ink[int(0.3 * 360), int(0.3 * 640)].any()
    assert not ink[int(0.7 * 360), int(0.3 * 640)].any()


def test_open_palm_held_clears():
    b = _board(clear_hold_seconds=1.0)
    t = _write(b, np.linspace(0.2, 0.4, 10), 0.5)
    b.update(_hand(0.3, 0.5, pose=POSE_PALM), SHAPE, t)
    b.update(_hand(0.3, 0.5, pose=POSE_PALM), SHAPE, t + 0.5)
    assert b.has_strokes
    b.update(_hand(0.3, 0.5, pose=POSE_PALM), SHAPE, t + 1.05)
    assert not b.has_strokes


def test_toggle_off_hides_strokes_and_on_brings_them_back():
    b = _board()
    t = _write(b, np.linspace(0.2, 0.3, 8), 0.5)
    assert b.toggle() is False
    _write(b, np.linspace(0.5, 0.7, 8), 0.5, t)
    assert len(b.strokes) == 1
    assert not _ink(b).any()  # hidden while off
    b.toggle()
    ink = _ink(b)
    assert ink[180, int(0.25 * 640)].any()  # back
    assert not ink[180, int(0.6 * 640)].any()  # nothing written while off


def test_meeting_frame_has_ink_but_no_cursor():
    b = _board()
    t = _write(b, np.linspace(0.2, 0.3, 10), 0.5)
    b.update(_hand(0.8, 0.2, OPEN), SHAPE, t)
    meeting = _ink(b)
    preview = b.render_overlay(meeting, t)
    cx, cy = int(0.8 * 640), int(0.2 * 360)
    assert meeting[180, int(0.25 * 640)].any()
    assert not meeting[cy - 6 : cy + 6, cx - 6 : cx + 6].any()
    assert preview[cy - 6 : cy + 6, cx - 6 : cx + 6].any()


def test_strokes_keep_their_colour_after_switching():
    b = _board()
    t = _write(b, np.linspace(0.15, 0.35, 10), 0.3)
    b.update(_hand(0.35, 0.3, OPEN), SHAPE, t)
    b.set_color(4)
    t = _write(b, np.linspace(0.15, 0.35, 10), 0.7, t + 0.1)
    b.update(_hand(0.35, 0.7, OPEN), SHAPE, t)
    ink = _ink(b)
    x = int(0.22 * 640)
    top = ink[int(0.3 * 360) - 3 : int(0.3 * 360) + 4, x]
    bottom = ink[int(0.7 * 360) - 3 : int(0.7 * 360) + 4, x]
    assert tuple(top[top.sum(axis=1).argmax()]) == COLORS[0][1]
    assert tuple(bottom[bottom.sum(axis=1).argmax()]) == COLORS[4][1]


def test_resting_lifted_pen_on_swatch_picks_colour():
    shape = (720, 1280, 3)
    b = _board(swatch_dwell_seconds=0.5)
    b.update(_hand(0.5, 0.5), shape, 0.0)
    x0, y0, x1, y1 = b._swatch_rects()[2]
    tip = ((x0 + x1) / 2 / 1280, (y0 + y1) / 2 / 720)
    b.update(_hand(*tip), shape, 1.0)
    b.update(_hand(*tip), shape, 1.3)
    assert b.color == 0
    b.update(_hand(*tip), shape, 1.55)
    assert b.color == 2


def test_colour_flag_and_cycle():
    from instant_transmission.config import parse_args

    assert parse_args(["--draw-color", "Red"]).draw_color == 4
    assert DrawingBoard().next_color() == "yellow"


def test_clean_stop_keeps_almost_full_length():
    b = _board()
    t = _write(b, np.linspace(0.2, 0.5, 20), 0.5)
    b.update(_hand(0.5, 0.5, OPEN), SHAPE, t)
    end_x = max(p[0] for p in b.strokes[0].points)
    assert end_x >= 0.48 * 640  # lost at most about one frame


def test_stroke_keeps_its_start_after_pinch_confirmation():
    b = _board(pen_down_frames=3)
    t = _write(b, np.linspace(0.2, 0.4, 12), 0.5)
    b.update(_hand(0.4, 0.5, OPEN), SHAPE, t)
    assert min(p[0] for p in b.strokes[0].points) <= 0.2 * 640 + 1


def test_unconfirmed_pinch_blip_leaves_nothing():
    b = _board(pen_down_frames=2)
    b.update(_hand(0.3, 0.5, PINCH), SHAPE, 0.0)
    b.update(_hand(0.32, 0.5, OPEN), SHAPE, 0.033)
    assert not b.has_strokes


def test_stroke_survives_brief_tracking_loss_and_joins_up():
    b = _board(lost_grace_seconds=0.25)
    t = _write(b, np.linspace(0.2, 0.3, 6), 0.5)
    b.update(GestureResult(), SHAPE, t)  # hand lost (motion blur)
    b.update(GestureResult(), SHAPE, t + 0.033)
    assert b.pen_down
    t = _write(b, np.linspace(0.36, 0.45, 6), 0.5, t + 0.066)
    b.update(_hand(0.45, 0.5, OPEN), SHAPE, t)
    assert len(b.strokes) == 1
    assert _ink(b)[180, int(0.33 * 640)].any()  # the gap is joined


def test_long_tracking_loss_ends_the_stroke():
    b = _board(lost_grace_seconds=0.25)
    t = _write(b, np.linspace(0.2, 0.3, 6), 0.5)
    b.update(GestureResult(), SHAPE, t)
    b.update(GestureResult(), SHAPE, t + 0.4)
    assert not b.pen_down
    assert len(b.strokes) == 1


def test_fast_move_after_dropped_frames_does_not_break_stroke():
    b = _board()
    t = _write(b, np.linspace(0.1, 0.2, 5), 0.5)
    # 4 frames dropped while moving fast: 0.2 -> 0.45 is beyond one frame's limit.
    t = _write(b, [0.45, 0.48], 0.5, t + 0.13)
    assert len(b.strokes) == 0 and b.pen_down


def test_curled_pen_grip_mid_stroke_keeps_writing():
    b = _board()
    t = _write(b, np.linspace(0.2, 0.3, 5), 0.5)
    fisty = GestureResult(hands=(DetectedHand("Right", False, (0.32, 0.5), POSE_OTHER,
                                              (0.32, 0.5), PINCH, (0.32, 0.5), False, True),))
    b.update(fisty, SHAPE, t)
    assert b.pen_down


def test_fist_does_not_start_a_stroke():
    b = _board()
    fist = GestureResult(hands=(DetectedHand("Right", False, (0.3, 0.5), POSE_OTHER,
                                             (0.3, 0.5), PINCH, (0.3, 0.5), False, True),))
    for i in range(5):
        b.update(fist, SHAPE, i * 0.033)
    assert not b.has_strokes


def _ok(b, t, seconds, x=0.5, y=0.5):
    n = int(seconds / 0.033)
    for k in range(n + 1):
        b.update(_hand(x, y, PINCH, ok=True), SHAPE, t + k * 0.033)
    return t + n * 0.033 + 0.033


def test_starts_off_and_ok_sign_turns_it_on():
    b = DrawingBoard(smoothing=1.0, pen_down_frames=1)
    assert b.enabled is False
    t = _write(b, np.linspace(0.2, 0.3, 6), 0.5)
    assert not b.has_strokes  # off: pinching draws nothing
    t = _ok(b, t, 0.3)
    assert b.enabled is False  # not held long enough
    t = _ok(b, t, 0.6)
    assert b.enabled is True


def test_ok_sign_must_be_released_before_toggling_again():
    b = DrawingBoard(smoothing=1.0, pen_down_frames=1)
    t = _ok(b, 0.0, 2.0)  # held for 2 s: toggles once only
    assert b.enabled is True
    b.update(_hand(0.5, 0.5), SHAPE, t)  # release
    _ok(b, t + 0.1, 0.6)
    assert b.enabled is False


def test_ok_sign_does_not_leave_a_dot_while_forming():
    b = _board()
    # Thumb meets index (looks like a pinch) a frame before the OK is clear.
    b.update(_hand(0.5, 0.5, PINCH), SHAPE, 0.0)
    b.update(_hand(0.5, 0.5, PINCH), SHAPE, 0.033)
    _ok(b, 0.066, 0.6)
    assert not b.has_strokes
    assert b.enabled is False


def test_ok_sign_hold_shows_progress_in_preview_even_when_off():
    b = DrawingBoard()
    _ok(b, 0.0, 0.2)
    frame = np.zeros(SHAPE, np.uint8)
    assert b.render_overlay(frame, 0.2).any()
