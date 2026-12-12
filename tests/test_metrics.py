import json
import math
import random

import pytest

from computer_control import Controller, MouseButton, Rect
from computer_control.accessibility import Element
from computer_control.backends import FakeBackend
from computer_control.metrics import (Dist, Record, RecordingBackend, clicks, from_timeline, keys, load,
                                      movement_features, ordering, save, scrolling, split_movements, summarize)
from computer_control.motor import Aim, DirectMotor, AdvancedMotor, MotorProfile, Timeline

L = MouseButton.LEFT


def line(n=50, length=500.0, dt=0.008, profile=lambda u: u):
    return [(i * dt, length * profile(i / (n - 1)), 0.0) for i in range(n)]


def min_jerk(u):
    return u ** 3 * (10 - 15 * u + 6 * u * u)


# ------------------------------------------------------------------ movement features
def test_straight_min_jerk_line():
    m = movement_features(line(profile=min_jerk))
    assert m.distance == pytest.approx(500) and m.straightness == pytest.approx(1.0)
    assert m.max_deviation == pytest.approx(0, abs=1e-9)
    assert m.time_to_peak == pytest.approx(0.5, abs=0.03)
    assert m.peak_speed == pytest.approx(1.875 * m.mean_speed, rel=0.03)
    assert m.submovements == 1 and m.teleports == 0
    assert m.turn_mean == 0 and m.tremor_rms < 0.5 and m.periodicity < 0.3


def test_jerk_metric_prefers_smooth_motion():
    smooth = movement_features(line(profile=min_jerk))
    constant = movement_features(line())                     # abrupt start and stop
    rough = movement_features([(t, x, y + (3 if i % 2 else -3)) for i, (t, x, y) in enumerate(line(profile=min_jerk))])
    assert smooth.ldlj > rough.ldlj
    assert constant.end_ratio == pytest.approx(1.0) and smooth.end_ratio < 0.05
    assert rough.micro_energy > 10 * smooth.micro_energy and rough.tremor_rms > smooth.tremor_rms


def test_curved_path_and_teleport():
    arc = [(i * 0.01, 200 * math.cos(math.pi * (1 - i / 40)), 200 * math.sin(math.pi * i / 40)) for i in range(41)]
    m = movement_features(arc)
    assert m.max_deviation == pytest.approx(200, rel=0.01)
    assert m.straightness == pytest.approx(2 / math.pi, rel=0.01)
    jump = line(20) + [(0.2, 5000.0, 0.0), (0.21, 5001.0, 0.0)]
    assert movement_features(jump).teleports == 1


def test_periodic_speed_is_detected():
    t, x, pts = 0.0, 0.0, []
    for i in range(120):
        x += 5 + 4 * math.sin(2 * math.pi * i / 12)
        pts.append((i * 0.008, x, 0.0))
    assert movement_features(pts).periodicity > 0.8


def test_split_movements_on_pauses_and_presses():
    recs = [Record(i * 0.01, "move", i * 10.0, 0.0) for i in range(10)]
    recs += [Record(0.5, "down", 90, 0, button="left"), Record(0.6, "up", 90, 0, button="left")]
    recs += [Record(1.0 + i * 0.01, "move", 90 + i * 10.0, 5.0) for i in range(1, 8)]
    groups = split_movements(recs)
    assert len(groups) == 2
    assert groups[1][0][1:] == (90.0, 0.0)              # starts from the rest position


# ------------------------------------------------------------------ clicks, keys, scroll, ordering
def test_clicks_keys_scroll_and_ordering():
    recs = [Record(0.0, "move", 10, 10), Record(0.1, "down", 10, 10, button="left"),
            Record(0.19, "up", 10, 10, button="left"),
            Record(0.3, "down", 10, 10, button="left", click_count=2), Record(0.3, "up", 10, 10, button="left", click_count=2),
            Record(1.0, "key_down", key="a"), Record(1.1, "key_up", key="a"),
            Record(1.3, "key_down", key="b"), Record(1.38, "key_up", key="b"), Record(1.6, "text", text="cd"),
            Record(2.0, "scroll", dy=-1), Record(2.05, "scroll", dy=-1), Record(2.5, "scroll", dy=1),
            Record(3.0, "up", button="right"), Record(3.1, "key_down", key="shift")]
    c = clicks(recs, targets=[Rect(0, 0, 40, 20), None])
    assert [round(x.hold, 3) for x in c] == [0.09, 0.0]
    assert c[0].dwell == pytest.approx(0.1) and c[0].offset == (-10, 0) and c[0].offset_norm == (-0.25, 0)
    k = keys(recs)
    assert k.holds == pytest.approx([0.1, 0.08]) and k.flights == pytest.approx([0.2, 1.72])
    assert k.intervals == pytest.approx([0.3, 0.3, 1.5]) and k.multi_char_events == 1
    s = scrolling(recs)
    assert s.events == 3 and s.reversals == 1 and s.bursts == [2, 1] and s.pauses == pytest.approx([0.45])
    o = ordering(recs)
    assert o.zero_time_pairs == 1 and o.held_at_end == ["shift"]
    assert any("right released while up" in p for p in o.problems)


def test_dist_summary():
    d = Dist.of([1, 2, 3, 4, 5, None, float("nan")])
    assert (d.n, d.mean, d.median, d.min, d.max) == (5, 3, 3, 1, 5)
    assert Dist.of([]).n == 0


# ------------------------------------------------------------------ end to end
def advanced_session(seed=3, n=30):
    m = AdvancedMotor(MotorProfile.sample(seed))
    r = random.Random(seed)
    tl, pos, rects = Timeline(), (640.0, 400.0), []
    for _ in range(n):
        w, h = r.choice([(20, 20), (80, 24), (200, 30)])
        rect = Rect(r.uniform(0, 1200), r.uniform(0, 760), w, h)
        rects.append(rect)
        c = m.click(pos, Aim(rect.center, rect), L)
        tl = tl.then(c, gap=0.4)
        pos = [(e.x, e.y) for e in c.events if e.kind == "move"][-1]
    tl = tl.then(m.type("hello there world"), gap=0.5)
    return m, from_timeline(tl, start=(640.0, 400.0)), rects


def test_report_on_a_planned_advanced_session(tmp_path):
    m, recs, rects = advanced_session()
    rep = summarize(recs, targets=rects)
    assert rep.movements["count"] == 30 and rep.clicks["count"] == 30
    assert rep.clicks["outside_target"] == 0 and rep.ordering["problems"] == []
    assert rep.fitts["regression"]["b_s_per_bit"] == pytest.approx(m.profile.fitts_b, rel=0.35)
    assert rep.keys["interval"].n == 16
    md = rep.to_markdown()
    assert "context only" in md and "Fitts" in md
    data = json.loads(rep.to_json())
    assert data["movements"]["straightness"]["n"] == 30
    path = tmp_path / "s.jsonl"
    save(recs, path)
    assert load(path) == recs


def test_recording_backend_with_controller():
    tree = Element(role="window", name="w", bounds=Rect(0, 0, 1280, 800), children=[
        Element(role="button", name="OK", bounds=Rect(200, 150, 60, 24), actions=("press",))])
    rec = RecordingBackend(FakeBackend(tree=tree))
    fast = MotorProfile.sample(1, fitts_a=0.02, fitts_b=0.03, dwell_ms=5, click_hold_ms=5, keystroke_interval_ms=5)
    cc = Controller(rec, "hybrid", action="pixel", settle_seconds=0, kill_switch=False, motor=fast)
    obs = cc.observe(visual=False)
    cc.click(obs.find("OK")[0].id)
    cc.click((10, 10))
    cc.type_text("ok")
    assert cc.click_targets == [Rect(200, 150, 60, 24), None]
    rep = summarize(rec.records, targets=cc.click_targets)
    assert rep.clicks["count"] == 2 and rep.movements["count"] == 2
    assert rep.clicks["offset_px"].n == 1 and rep.clicks["outside_target"] == 0
    assert rep.ordering["problems"] == [] and rep.ordering["held_at_end"] == []


def test_direct_motor_shows_up_as_jumps():
    tl = DirectMotor().click((0, 0), Aim((500, 300)), L)
    rep = summarize(from_timeline(tl, start=(0, 0)))
    assert rep.movements["count"] == 0          # a single jump is not a movement
    assert rep.clicks["zero_duration"] == 1 and rep.ordering["zero_time_pairs"] == 1


def test_send_time_jitter_does_not_create_submovements():
    from dataclasses import replace
    m, recs, rects = advanced_session()
    r = random.Random(0)
    jittered = sorted((replace(x, t=x.t + r.uniform(0, 0.004)) for x in recs), key=lambda x: x.t)
    clean, noisy = summarize(recs, targets=rects).movements, summarize(jittered, targets=rects).movements
    assert noisy["submovements"].mean == pytest.approx(clean["submovements"].mean, abs=0.2)
    assert noisy["submovements"].median <= 2
    assert noisy["ldlj"].median == pytest.approx(clean["ldlj"].median, abs=1.0)
    assert noisy["time_to_peak"].median == pytest.approx(clean["time_to_peak"].median, abs=0.05)
