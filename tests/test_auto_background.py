import numpy as np

from instant_transmission.auto_background import AutoBackground
from instant_transmission.config import parse_args


def _mask(h, w, x0, x1):
    m = np.zeros((h, w), dtype=np.float32)
    m[:, x0:x1] = 1.0
    return m


def test_erase_reveals_background_learned_while_person_moved():
    h, w = 20, 40
    room = np.zeros((h, w, 3), dtype=np.uint8)
    room[:, :, 1] = 200  # green room
    ab = AutoBackground(learn_rate=1.0, dilate_px=0, feather_px=1)

    # Person (red) on the left, then on the right: whole room gets seen.
    for x0, x1 in [(0, 15), (25, 40)]:
        frame = room.copy()
        frame[:, x0:x1] = (0, 0, 255)
        ab.update(frame, _mask(h, w, x0, x1))
    assert ab.coverage == 1.0

    # Person back on the left: erase should show the green room there.
    frame = room.copy()
    frame[:, 0:15] = (0, 0, 255)
    out = ab.erase(frame, _mask(h, w, 0, 15))
    assert np.array_equal(out, room)


def test_never_seen_pixels_get_inpainted_not_left_as_person():
    h, w = 20, 40
    room = np.full((h, w, 3), 120, dtype=np.uint8)
    ab = AutoBackground(learn_rate=1.0, dilate_px=0, feather_px=1)
    frame = room.copy()
    frame[:, 15:25] = (0, 0, 255)
    mask = _mask(h, w, 15, 25)
    ab.update(frame, mask)
    assert ab.coverage < 1.0
    out = ab.erase(frame, mask)
    # Red person pixels are gone; filled close to the surrounding grey.
    assert abs(int(out[:, 15:25].mean()) - 120) < 10


def test_erase_before_any_update_returns_frame():
    frame = np.zeros((4, 4, 3), dtype=np.uint8)
    ab = AutoBackground()
    assert ab.erase(frame, np.ones((4, 4), np.float32)) is frame


def test_auto_background_is_default_and_calibrate_opts_out():
    assert parse_args([]).auto_background is True
    assert parse_args(["--calibrate"]).auto_background is False
