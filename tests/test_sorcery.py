import numpy as np

from instant_transmission.gesture import POSE_OTHER, POSE_PALM, DetectedHand, GestureResult
from instant_transmission.sorcery import ShieldEffect

SHAPE = (360, 640, 3)


def _h(label, x, open_=True):
    return DetectedHand(
        label, open_, (x, 0.5), POSE_PALM if open_ else POSE_OTHER, palm_size=0.15
    )


def _run(e, hands, t0, seconds, **kw):
    t = t0
    while t < t0 + seconds:
        e.update(GestureResult(hands=hands), SHAPE, t, **kw)
        t += 1 / 30
    return t


def test_both_palms_held_summons_two_shields():
    e = ShieldEffect(summon_seconds=0.4, seed=0)
    t = _run(e, (_h("Left", 0.3), _h("Right", 0.7)), 0.0, 0.2)
    assert not e.active
    _run(e, (_h("Left", 0.3), _h("Right", 0.7)), t, 0.4)
    assert len(e._shields) == 2


def test_one_palm_does_not_summon():
    e = ShieldEffect(seed=0)
    _run(e, (_h("Right", 0.7),), 0.0, 2.0)
    assert not e.active


def test_closing_a_hand_collapses_only_its_shield():
    e = ShieldEffect(summon_seconds=0.2, seed=0)
    t = _run(e, (_h("Left", 0.3), _h("Right", 0.7)), 0.0, 0.6)
    _run(e, (_h("Left", 0.3), _h("Right", 0.7, open_=False)), t, 1.5)
    assert set(e._shields) == {"Left"}


def test_shield_follows_the_hand():
    e = ShieldEffect(summon_seconds=0.1, seed=0)
    t = _run(e, (_h("Left", 0.3), _h("Right", 0.7)), 0.0, 0.3)
    _run(e, (_h("Left", 0.3), _h("Right", 0.5)), t, 0.5)
    assert abs(e._shields["Right"].cx - 0.5 * 640) < 5


def test_disabled_while_writing_dismisses_and_blocks_summon():
    e = ShieldEffect(summon_seconds=0.1, seed=0)
    both = (_h("Left", 0.3), _h("Right", 0.7))
    t = _run(e, both, 0.0, 0.3)
    assert e.active
    _run(e, both, t, 1.0, enabled=False)
    assert not e.active


def test_render_lights_up_the_palm_and_leaves_far_pixels():
    e = ShieldEffect(summon_seconds=0.1, seed=0)
    t = _run(e, (_h("Left", 0.3), _h("Right", 0.7)), 0.0, 1.0)
    frame = np.zeros(SHAPE, np.uint8)
    out = e.render(frame, t)
    cx = int(0.7 * 640)
    r = int(e._shields["Right"].radius)
    assert out[180 - r - 2 : 180 - r + 3, cx - 3 : cx + 4].max() > 150  # rim glows
    assert out[5, 5].max() == 0  # corner untouched
    assert out[180, cx, 2] >= out[180, cx, 0]  # warm (orange) not blue
