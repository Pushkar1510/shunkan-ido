import numpy as np

from instant_transmission.drawing import DrawingBoard
from instant_transmission.gesture import (
    POSE_DRAW,
    POSE_HOVER,
    POSE_OTHER,
    POSE_PALM,
    DetectedHand,
    GestureResult,
)

SHAPE = (180, 320, 3)


def _hand(x, y, pose, handedness="Right"):
    return GestureResult(
        hands=(
            DetectedHand(
                handedness=handedness,
                is_open_palm=pose == POSE_PALM,
                palm_center=(x, y),
                pose=pose,
                index_tip=(x, y),
            ),
        )
    )


def _board(**kw):
    kw.setdefault("smoothing", 1.0)
    kw.setdefault("pen_down_frames", 1)
    return DrawingBoard(**kw)


def test_index_only_draws():
    b = _board()
    b.update(_hand(0.2, 0.5, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.3, 0.5, POSE_DRAW), SHAPE, 0.03)
    assert b.has_strokes


def test_two_fingers_and_fist_move_without_drawing():
    b = _board()
    for i, pose in enumerate([POSE_HOVER, POSE_HOVER, POSE_OTHER, POSE_OTHER]):
        b.update(_hand(0.1 + 0.05 * i, 0.5, pose), SHAPE, i * 0.03)
    assert not b.has_strokes


def test_lifting_pen_breaks_the_stroke():
    b = _board()
    b.update(_hand(0.1, 0.5, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.15, 0.5, POSE_DRAW), SHAPE, 0.03)
    b.update(_hand(0.5, 0.5, POSE_HOVER), SHAPE, 0.06)  # move pen-up
    b.update(_hand(0.8, 0.5, POSE_DRAW), SHAPE, 0.09)
    b.update(_hand(0.85, 0.5, POSE_DRAW), SHAPE, 0.12)
    row = b._mask[90]
    assert row[int(0.12 * 320)] > 0 and row[int(0.82 * 320)] > 0
    assert row[int(0.5 * 320)] == 0  # gap where the pen was up


def test_one_frame_draw_blip_leaves_nothing():
    b = _board(pen_down_frames=2)
    b.update(_hand(0.2, 0.5, POSE_HOVER), SHAPE, 0.0)
    b.update(_hand(0.25, 0.5, POSE_DRAW), SHAPE, 0.03)
    b.update(_hand(0.3, 0.5, POSE_HOVER), SHAPE, 0.06)
    assert not b.has_strokes


def test_open_palm_held_clears_once_without_drawing():
    b = _board(clear_hold_seconds=1.0)
    b.update(_hand(0.2, 0.5, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.3, 0.5, POSE_DRAW), SHAPE, 0.03)
    assert b.has_strokes
    b.update(_hand(0.3, 0.5, POSE_PALM), SHAPE, 0.1)
    b.update(_hand(0.6, 0.5, POSE_PALM), SHAPE, 0.6)  # palm moving: no line
    assert b.has_strokes
    b.update(_hand(0.6, 0.5, POSE_PALM), SHAPE, 1.15)
    assert not b.has_strokes


def test_short_palm_flash_does_not_clear():
    b = _board(clear_hold_seconds=1.0)
    b.update(_hand(0.2, 0.5, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.3, 0.5, POSE_DRAW), SHAPE, 0.03)
    b.update(_hand(0.3, 0.5, POSE_PALM), SHAPE, 0.1)
    b.update(_hand(0.3, 0.5, POSE_OTHER), SHAPE, 0.5)
    b.update(_hand(0.3, 0.5, POSE_PALM), SHAPE, 0.6)
    b.update(_hand(0.3, 0.5, POSE_PALM), SHAPE, 1.3)  # 0.7 s since re-raise
    assert b.has_strokes


def test_toggle_off_stops_drawing_but_keeps_strokes():
    b = _board()
    b.update(_hand(0.2, 0.5, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.3, 0.5, POSE_DRAW), SHAPE, 0.03)
    before = b._mask.copy()
    assert b.toggle() is False
    b.update(_hand(0.6, 0.5, POSE_DRAW), SHAPE, 0.06)
    b.update(_hand(0.7, 0.5, POSE_DRAW), SHAPE, 0.09)
    assert np.array_equal(b._mask, before)


def test_meeting_frame_has_strokes_but_no_cursor():
    b = _board()
    b.update(_hand(0.2, 0.5, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.3, 0.5, POSE_DRAW), SHAPE, 0.03)
    b.update(_hand(0.8, 0.2, POSE_HOVER), SHAPE, 0.06)  # cursor far from strokes
    frame = np.zeros(SHAPE, np.uint8)
    meeting = b.render_strokes(frame)
    preview = b.render_overlay(meeting, 0.06)
    cx, cy = int(0.8 * 320), int(0.2 * 180)
    assert meeting[90, int(0.25 * 320)].any()  # stroke visible to meeting
    assert not meeting[cy, cx].any()  # no cursor in meeting
    assert preview[cy - 6 : cy + 6, cx - 6 : cx + 6].any()  # cursor in preview


def test_right_hand_preferred():
    b = _board()
    both = GestureResult(
        hands=(
            DetectedHand("Left", False, (0.1, 0.1), POSE_DRAW, (0.1, 0.1)),
            DetectedHand("Right", False, (0.7, 0.7), POSE_HOVER, (0.7, 0.7)),
        )
    )
    b.update(both, SHAPE, 0.0)
    b.update(both, SHAPE, 0.03)
    assert not b.has_strokes  # right hand is hovering, left is ignored


def test_unclear_pose_mid_stroke_does_not_break_line():
    b = _board(pen_up_grace_frames=3)
    xs = [0.1, 0.15, 0.2, 0.25, 0.3]
    poses = [POSE_DRAW, POSE_DRAW, POSE_OTHER, POSE_OTHER, POSE_DRAW]
    for i, (x, p) in enumerate(zip(xs, poses)):
        b.update(_hand(x, 0.5, p), SHAPE, i * 0.03)
    row = b._mask[90]
    assert (row[int(0.11 * 320) : int(0.29 * 320)] > 0).all()


def test_fist_lifts_pen_after_grace():
    b = _board(pen_up_grace_frames=2)
    b.update(_hand(0.1, 0.5, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.12, 0.5, POSE_DRAW), SHAPE, 0.03)
    for i in range(3):
        b.update(_hand(0.13, 0.5, POSE_OTHER), SHAPE, 0.06 + i * 0.03)
    assert not b.pen_down
    b.update(_hand(0.7, 0.5, POSE_OTHER), SHAPE, 0.2)
    assert b._mask[90, int(0.5 * 320)] == 0


def test_strokes_keep_their_colour_after_switching():
    from instant_transmission.drawing import COLORS

    b = _board()
    b.update(_hand(0.15, 0.3, POSE_DRAW), SHAPE, 0.0)
    b.update(_hand(0.25, 0.3, POSE_DRAW), SHAPE, 0.03)
    b.update(_hand(0.25, 0.5, POSE_HOVER), SHAPE, 0.06)
    b.update(_hand(0.25, 0.7, POSE_HOVER), SHAPE, 0.09)
    b.set_color(4)  # red
    b.update(_hand(0.15, 0.7, POSE_DRAW), SHAPE, 0.12)
    b.update(_hand(0.25, 0.7, POSE_DRAW), SHAPE, 0.15)
    y1, y2, x = int(0.3 * 180), int(0.7 * 180), int(0.2 * 320)
    # Brightest pixel across the thin line (edges are anti-aliased).
    top = b._canvas[y1 - 4 : y1 + 5, x].max(axis=0)
    bottom = b._canvas[y2 - 4 : y2 + 5, x].max(axis=0)
    assert tuple(top) == COLORS[0][1]
    assert tuple(bottom) == COLORS[4][1]


def test_hovering_a_swatch_picks_its_colour():
    b = _board(swatch_dwell_seconds=0.5)
    b.update(_hand(0.5, 0.5, POSE_HOVER), (720, 1280, 3), 0.0)
    x0, y0, x1, y1 = b._swatch_rects()[2]
    tip = ((x0 + x1) / 2 / 1280, (y0 + y1) / 2 / 720)
    b.update(_hand(*tip, POSE_HOVER), (720, 1280, 3), 1.0)
    b.update(_hand(*tip, POSE_HOVER), (720, 1280, 3), 1.3)
    assert b.color == 0  # not long enough yet
    b.update(_hand(*tip, POSE_HOVER), (720, 1280, 3), 1.55)
    assert b.color == 2


def test_colour_flag_and_cycle():
    from instant_transmission.config import parse_args

    assert parse_args(["--draw-color", "Red"]).draw_color == 4
    b = DrawingBoard()
    assert b.next_color() == "yellow"
