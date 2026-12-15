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
    ab = AutoBackground(learn_rate=1.0, dilate_px=0, feather_px=1, stable_frames=1, mask_decay=0.0)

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
    ab = AutoBackground(learn_rate=1.0, dilate_px=0, feather_px=1, stable_frames=1, mask_decay=0.0)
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


def _room_and_person(h, w, x0, x1):
    room = np.full((h, w, 3), 120, dtype=np.uint8)
    frame = room.copy()
    frame[:, x0:x1] = (0, 0, 255)
    return room, frame


def test_one_frame_segmentation_miss_does_not_bake_a_ghost():
    h, w = 20, 40
    room, frame = _room_and_person(h, w, 10, 20)
    ab = AutoBackground(learn_rate=1.0, dilate_px=0, feather_px=1, stable_frames=3, mask_decay=0.0)
    for _ in range(5):
        ab.update(room, np.zeros((h, w), np.float32))  # empty room, learned
    # Person present but the segmenter misses them for one frame.
    ab.update(frame, np.zeros((h, w), np.float32))
    ab.update(frame, _mask(h, w, 10, 20))
    out = ab.erase(frame, _mask(h, w, 10, 20))
    # learn_rate=1 would copy red in if the miss were learned; it must not be.
    assert abs(int(out[:, 10:20].mean()) - 120) < 5


def test_mask_shrinks_slowly_after_person_moves():
    h, w = 20, 40
    ab = AutoBackground(dilate_px=0, feather_px=1, stable_frames=1, mask_decay=0.6)
    room = np.zeros((h, w, 3), np.uint8)
    ab.update(room, _mask(h, w, 10, 20))
    ab.update(room, np.zeros((h, w), np.float32))
    # One frame later the old spot is still covered (0.6 >= 0.5 threshold).
    assert ab._region[:, 10:20].all()
    ab.update(room, np.zeros((h, w), np.float32))
    assert not ab._region[:, 10:20].any()


def test_refill_runs_in_background_and_close_is_safe():
    h, w = 40, 80
    room, frame = _room_and_person(h, w, 30, 50)
    m = _mask(h, w, 30, 50)
    ab = AutoBackground(dilate_px=0, feather_px=1, stable_frames=1, refresh_every=1, mask_decay=0.0)
    ab.update(frame, m)
    ab.erase(frame, m)  # first fill inline
    ab.update(frame, _mask(h, w, 35, 45))  # reveals new pixels
    ab.erase(frame, m)  # submits worker job
    assert ab._job is not None
    ab._job.result(timeout=5)
    ab.erase(frame, m)  # swaps result in
    assert ab._job is None or not ab._job.done()
    ab.close()
