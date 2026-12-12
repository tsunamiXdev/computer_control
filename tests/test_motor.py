import math
import statistics
import threading
import time

import pytest

from computer_control import Controller, EmergencyStop, KillSwitch, MouseButton, Rect
from computer_control.accessibility import Element
from computer_control.backends import FakeBackend
from computer_control.errors import EventOrderError
from computer_control.motor import (Aim, DirectMotor, Event, AdvancedMotor, MotorProfile, Timeline, fitts_id,
                                    kinematics, validate)
from computer_control.motor.aim import aim_point
from computer_control.motor.events import DOWN, KEY_DOWN, KEY_UP, MOVE, SCROLL, TEXT, UP
from computer_control.motor.trajectory import reach

L = MouseButton.LEFT


def adv(seed=1, **kw):
    return AdvancedMotor(MotorProfile.sample(seed, **kw))


# ------------------------------------------------------------------ trajectories
def test_reach_ends_exactly_on_aim_with_smooth_bell_speed():
    p = MotorProfile(seed=3, tremor_px=0.0, single_move_bits=99)  # one submovement
    rng = p.rng()
    samples = reach((100, 100), (700, 400), 40, p, rng)
    assert samples[-1][1:] == (700, 400)
    k = kinematics(samples, start=(100, 100))
    assert k.speed_peaks == 1
    assert 0.4 < k.time_to_peak < 0.6               # minimum jerk peaks mid-movement
    assert k.speeds[0] < 0.1 * k.peak_speed and k.speeds[-1] < 0.1 * k.peak_speed
    # minimum jerk peak speed is 1.875 x average speed along the path
    assert k.peak_speed == pytest.approx(1.875 * k.path_length / k.duration, rel=0.08)


def test_paths_curve_a_little_and_vary():
    p = MotorProfile.sample(5)
    rng = p.rng()
    ks = [kinematics(reach((0, 0), (800, 300), 30, p, rng), start=(0, 0)) for _ in range(50)]
    assert all(0.9 < k.straightness < 1.0 for k in ks)
    assert statistics.mean(k.max_deviation for k in ks) > 3
    assert len({round(k.duration, 3) for k in ks}) > 40


def test_hard_reaches_add_a_corrective_submovement():
    p = MotorProfile(seed=2, tremor_px=0.0, primary_reach_sd=0.0, primary_reach=0.9)
    k = kinematics(reach((0, 0), (900, 0), 10, p, p.rng()), start=(0, 0))
    assert k.speed_peaks >= 2
    assert k.time_to_peak < 0.5                    # the primary part comes first and is fastest


def test_movement_time_follows_fitts_law():
    p = MotorProfile.sample(11, tremor_px=0.0)
    rng = p.rng()
    ids, mts = [], []
    for d, w in [(80, 40), (200, 40), (400, 20), (800, 20), (900, 8), (600, 60)]:
        times = [reach((0, 0), (d, 0), w, p, rng)[-1][0] for _ in range(200)]
        ids.append(fitts_id(d, w))
        mts.append(statistics.mean(times))
    slope, intercept = statistics.linear_regression(ids, mts)
    assert slope == pytest.approx(p.fitts_b, rel=0.2)
    assert 3.7 * 0.8 < 1 / slope < 4.9 * 1.2        # published mouse throughput range


def test_sampled_profiles_stay_in_human_ranges_and_are_reproducible():
    a, b = MotorProfile.sample(42), MotorProfile.sample(42)
    assert a == b and MotorProfile.sample(43) != a
    for seed in range(50):
        p = MotorProfile.sample(seed)
        assert 3.7 <= 1 / p.fitts_b <= 4.9
        assert 35 <= 60_000 / (p.keystroke_interval_ms * 5) <= 75
    assert MotorProfile.from_dict(a.to_dict()) == a


def test_same_profile_seed_gives_same_session():
    t1 = adv(9).click((0, 0), Aim((300, 300), Rect(280, 290, 40, 20)), L)
    t2 = adv(9).click((0, 0), Aim((300, 300), Rect(280, 290, 40, 20)), L)
    assert t1.events == t2.events


# ------------------------------------------------------------------ aim
def test_clicks_land_off_center_inside_the_target():
    p = MotorProfile.sample(4)
    rng = p.rng()
    rect = Rect(100, 100, 120, 30)
    pts = [aim_point(rect, rect.center, p, rng) for _ in range(2000)]
    inner = Rect(100 + 120 * p.edge_margin, 100 + 30 * p.edge_margin,
                 120 * (1 - 2 * p.edge_margin), 30 * (1 - 2 * p.edge_margin))
    assert all(inner.x <= x <= inner.x + inner.width and inner.y <= y <= inner.y + inner.height for x, y in pts)
    assert sum(1 for pt in pts if pt == rect.center) == 0
    sx = statistics.pstdev(x for x, _ in pts)
    sy = statistics.pstdev(y for _, y in pts)
    assert sx > 2 * sy                              # spread follows the target's shape
    assert statistics.mean(x for x, _ in pts) == pytest.approx(rect.center[0], abs=1.5)


def test_raw_points_get_only_a_small_offset():
    p = MotorProfile.sample(4)
    rng = p.rng()
    pts = [aim_point(None, (50, 50), p, rng) for _ in range(500)]
    assert max(math.dist(pt, (50, 50)) for pt in pts) < 5


# ------------------------------------------------------------------ ordering
def test_validator_rejects_impossible_sequences():
    bad = [
        [Event(0, UP, button=L)],
        [Event(0, DOWN, button=L), Event(0.1, DOWN, button=L)],
        [Event(0, KEY_UP, key="a")],
        [Event(0, DOWN, button=L), Event(0.05, MOVE, x=5, y=5), Event(0.1, UP, button=L)],
        [Event(0.2, MOVE, x=1, y=1), Event(0.1, MOVE, x=2, y=2)],
        [Event(0, DOWN, button=L)],                                     # left held at the end
        [Event(0, DOWN, button=L), Event(0.1, UP, button=L),
         Event(0.9, DOWN, button=L, click_count=2), Event(1.0, UP, button=L, click_count=2)],
    ]
    for events in bad:
        with pytest.raises(EventOrderError):
            validate(Timeline(events), start=(0, 0))
    validate(Timeline([Event(0, DOWN, button=L)], keep_held=True))
    validate(Timeline([Event(0, MOVE, x=1, y=1)]), held_buttons=[L])  # moving with a held button


@pytest.mark.parametrize("motor", [DirectMotor(), adv(1), adv(2, think=True)])
@pytest.mark.parametrize("count", [1, 2, 3])
def test_every_planned_click_is_a_valid_sequence(motor, count):
    tl = motor.click((0, 0), Aim((400, 300), Rect(380, 290, 40, 20)), L, count, ["shift", "ctrl"])
    validate(tl, start=(0, 0), double_click_time=motor.double_click_time)
    kinds = [e.kind for e in tl.events]
    assert kinds[:2] == [KEY_DOWN, KEY_DOWN] and kinds[-2:] == [KEY_UP, KEY_UP]
    assert [e.key for e in tl.events if e.kind == KEY_UP] == ["ctrl", "shift"]
    first_down = kinds.index(DOWN)
    assert MOVE in kinds[:first_down] and MOVE not in kinds[first_down:]
    assert [e.click_count for e in tl.events if e.kind == DOWN] == list(range(1, count + 1))


def test_advanced_click_and_key_timing_is_in_human_ranges():
    m = adv(6)
    holds, gaps = [], []
    for _ in range(300):
        tl = m.click((0, 0), Aim((10, 10)), L, 2)
        downs = [e.t for e in tl.events if e.kind == DOWN]
        ups = [e.t for e in tl.events if e.kind == UP]
        holds += [u - d for d, u in zip(downs, ups)]
        gaps.append(downs[1] - ups[0])
    assert 0.06 < statistics.median(holds) < 0.15
    assert max(gaps) <= 0.8 * m.double_click_time
    typed = m.type("hello world " * 20)
    iki = [b.t - a.t for a, b in zip(typed.events, typed.events[1:])]
    assert 0.12 < statistics.median(iki) < 0.4
    assert "".join(e.text for e in typed.events) == "hello world " * 20


def test_advanced_drag_and_scroll_are_valid():
    m = adv(3)
    tl = m.drag((0, 0), Aim((100, 100)), Aim((500, 120)), L, ["alt"])
    validate(tl, start=(0, 0))
    i_down = next(i for i, e in enumerate(tl.events) if e.kind == DOWN)
    i_up = next(i for i, e in enumerate(tl.events) if e.kind == UP)
    assert sum(1 for e in tl.events[i_down:i_up] if e.kind == MOVE) > 10
    sc = m.scroll((0, 0), Aim((50, 50)), 0, -9)
    validate(sc, start=(0, 0))
    notches = [e for e in sc.events if e.kind == SCROLL]
    assert len(notches) == 9 and all(e.dy == -1 for e in notches)


def test_hick_hyman_thinking_time_grows_with_choices():
    m = adv(8, think=True, hick_sigma=0.0)
    assert m.think(1) < m.think(7) < m.think(63)
    assert m.think(63) == pytest.approx(m.profile.hick_a + m.profile.hick_b * 6, rel=1e-6)
    assert adv(8).think(63) == 0.0


# ------------------------------------------------------------------ controller integration
def tree():
    return Element(role="window", name="w", bounds=Rect(0, 0, 1280, 800), children=[
        Element(role="button", name="OK", bounds=Rect(200, 150, 60, 24), actions=("press",))])


def fast_profile(**kw):
    return MotorProfile.sample(1, fitts_a=0.02, fitts_b=0.03, dwell_ms=5, click_hold_ms=5,
                               double_click_gap_ms=5, key_hold_ms=5, modifier_lead_ms=5,
                               keystroke_interval_ms=5, **kw)


def test_controller_advanced_click_moves_along_a_path_and_lands_in_bounds():
    backend = FakeBackend(tree=tree())
    cc = Controller(backend, "hybrid", action="pixel", settle_seconds=0, kill_switch=False, motor=fast_profile(),
                    route_timeout=0.1)  # shorter than the plan: the plan's length is added to the limit
    obs = cc.observe(visual=False)
    assert cc.click(obs.find("OK")[0].id).route == "pointer"
    assert cc.last_timeline.duration > 0.1
    moves = [e for e in backend.events if e[0] == "move"]
    downs = [i for i, e in enumerate(backend.events) if e[0] == "button" and e[2] == "down"]
    assert len(moves) > 5
    x, y = moves[-1][1:]
    assert Rect(200, 150, 60, 24).contains(x, y)
    assert all(e[0] != "move" for e in backend.events[downs[0]:])
    cc.type_text("hi", (10, 10))
    assert [e for e in backend.events if e[0] == "type"][-2:] == [("type", "h"), ("type", "i")]


def test_kill_switch_stops_an_advanced_drag_and_releases_the_button():
    switch = KillSwitch()
    backend = FakeBackend(tree=tree())
    cc = Controller(backend, "pixel", settle_seconds=0, kill_switch=switch, route_timeout=None,
                    motor=MotorProfile.sample(1, fitts_a=0.3))
    cc.observe(visual=False)
    threading.Timer(1.0, switch.trip).start()
    start = time.monotonic()
    with pytest.raises(EmergencyStop):
        cc.drag((10, 10), (900, 600))  # the carry alone takes about 2.5 s with this profile
    assert time.monotonic() - start < 1.5
    assert any(e[0] == "button" and e[2] == "down" for e in backend.events)
    assert backend.events[-1][0] == "button" and backend.events[-1][2] == "up"
    assert cc.held_inputs == {"keys": [], "buttons": []}


def test_motor_names():
    from computer_control.motor import make_motor
    assert isinstance(make_motor("advance-movement"), AdvancedMotor)
    assert make_motor("advance-movement").name == "advance-movement"
    assert isinstance(make_motor("direct"), DirectMotor)
    with pytest.raises(ValueError):
        make_motor("human")


def test_rect_targets_aim_inside_the_region():
    backend = FakeBackend(tree=tree())
    cc = Controller(backend, "pixel", settle_seconds=0, kill_switch=False, motor=fast_profile())
    region = Rect(400, 300, 120, 30)
    for _ in range(5):
        cc.click(region)
        assert region.contains(*backend.cursor_position())
    assert cc.click_targets == [region] * 5
    direct = FakeBackend()
    Controller(direct, "pixel", settle_seconds=0, kill_switch=False).click(region)
    assert ("move", 460.0, 315.0) in direct.events
