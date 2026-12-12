import json
import statistics

import pytest

from computer_control import Controller, MouseButton, Rect, load_profile, new_profile
from computer_control.backends import FakeBackend
from computer_control.errors import InvalidArgument
from computer_control.motor import (AdvancedMotor, Aim, DirectMotor, MotorProfile, ProfileNotFound, default_profile,
                                    delete_profile, list_profiles, make_motor, profiles_dir, save_profile)


def test_profiles_dir_follows_override(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPUTER_CONTROL_HOME", str(tmp_path / "x"))
    assert profiles_dir() == tmp_path / "x" / "profiles"


def test_default_profile_is_created_once_and_reused():
    assert list_profiles() == []
    first = default_profile()
    assert list_profiles() == ["default"]
    assert default_profile() == first == load_profile("default")
    data = json.loads((profiles_dir() / "default.json").read_text())
    assert data["name"] == "default" and data["profile"]["seed"] == first.seed


def test_advance_movement_uses_the_saved_default():
    m1, m2 = make_motor("advance-movement"), make_motor("advance-movement")
    assert isinstance(m1, AdvancedMotor) and m1.profile == m2.profile == load_profile("default")
    # same habits, fresh jitter each session
    a = m1.click((0, 0), Aim((400, 300), Rect(380, 290, 40, 20)), MouseButton.LEFT)
    b = m2.click((0, 0), Aim((400, 300), Rect(380, 290, 40, 20)), MouseButton.LEFT)
    assert a.events != b.events


def test_new_profile_shuffles_and_saves_by_name():
    p1 = new_profile("alice")
    p2 = new_profile("bob")
    assert p1 != p2 and set(list_profiles()) == {"alice", "bob"}
    assert load_profile("alice") == p1
    with pytest.raises(InvalidArgument):
        new_profile("alice")                       # never silently replaced
    p3 = new_profile("alice", overwrite=True, think=True)
    assert load_profile("alice") == p3 and p3.think
    assert new_profile("seeded", seed=5) == MotorProfile.sample(5)


def test_names_and_missing_profiles():
    for bad in ["", "../x", "a/b", "with space", ".hidden", "x" * 65]:
        with pytest.raises(InvalidArgument):
            new_profile(bad)
    with pytest.raises(ProfileNotFound):
        load_profile("nobody")
    save_profile(MotorProfile(seed=1), "keep")
    delete_profile("keep")
    assert "keep" not in list_profiles()


def test_controller_profile_argument():
    new_profile("tester", seed=3)
    cc = Controller(FakeBackend(), "pixel", settle_seconds=0, kill_switch=False, profile="tester")
    assert isinstance(cc.motor, AdvancedMotor) and cc.motor.profile == MotorProfile.sample(3)
    cc2 = Controller(FakeBackend(), "pixel", settle_seconds=0, kill_switch=False, motor="advance-movement")
    assert cc2.motor.profile == load_profile("default")
    assert isinstance(Controller(FakeBackend(), kill_switch=False).motor, DirectMotor)   # default stays direct
    with pytest.raises(InvalidArgument):
        Controller(FakeBackend(), kill_switch=False, motor="direct", profile="tester")


def test_actions_vary_within_the_profile_habits():
    prof = new_profile("steady", seed=11)
    holds = []
    for _ in range(5):                                   # five "sessions" with the same profile
        m = make_motor("advance-movement", profile="steady")
        for _ in range(100):
            tl = m.click((0, 0), Aim((10, 10)), MouseButton.LEFT)
            d = [e.t for e in tl.events if e.kind == "down"][0]
            u = [e.t for e in tl.events if e.kind == "up"][0]
            holds.append(u - d)
    assert statistics.median(holds) == pytest.approx(prof.click_hold_ms / 1000, rel=0.1)
    assert statistics.pstdev(holds) > 0.005
