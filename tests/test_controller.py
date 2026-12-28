import time

import pytest

from computer_control import (AllRoutesFailed, Controller, ElementNotFound, Mode, ObservationRequired,
                              Rect, Unsupported)
from computer_control.accessibility import Element
from computer_control.backends import FakeBackend


def make_tree():
    return Element(role="window", name="Settings", bounds=Rect(0, 0, 1280, 800), children=[
        Element(role="button", name="Display", bounds=Rect(100, 100, 80, 20), actions=("press",)),
        Element(role="checkbox", name="Dark mode", bounds=Rect(100, 200, 20, 20), actions=("toggle",)),
        Element(role="text_field", name="Search", bounds=Rect(300, 50, 200, 24), settable=True),
        Element(role="image", name="Logo", bounds=Rect(600, 10, 40, 40)),
    ])


def fake(**kw):
    return FakeBackend(tree=make_tree(), **kw)


def test_requires_observation_for_element_ids():
    cc = Controller(fake())
    with pytest.raises(ObservationRequired):
        cc.click("e2")


def test_hybrid_click_prefers_accessibility():
    backend = fake()
    cc = Controller(backend, Mode.HYBRID, settle_seconds=0)
    obs = cc.observe()
    button = obs.find("Display")[0]
    result = cc.click(button.id)
    assert result.route == "accessibility"
    assert backend.events[-1][:3] == ("perform", "Display", "press")


def test_hybrid_falls_back_to_pointer_when_accessibility_fails():
    backend = fake(perform_hook=lambda el, action, value: False)
    cc = Controller(backend, Mode.HYBRID, settle_seconds=0)
    obs = cc.observe()
    result = cc.click(obs.find("Display")[0].id)
    assert result.route == "pointer"
    assert result.fallbacks and result.fallbacks[0][0] == "accessibility"
    assert ("move", 140.0, 110.0) in backend.events
    assert ("button", "left", "down") in backend.events


def test_hybrid_fallback_after_timeout_refinds_element():
    def slow(el, action, value):
        time.sleep(0.3)
        return True
    backend = fake(perform_hook=slow)
    cc = Controller(backend, Mode.HYBRID, route_timeout=0.05, settle_seconds=0)
    obs = cc.observe()
    result = cc.click(obs.find("Display")[0].id)
    assert result.route == "pointer"
    assert "ROUTE_TIMEOUT" in result.fallbacks[0][1]
    assert cc.observation.serial == 2  # observed again before falling back


def test_background_mode_uses_accessibility_only():
    backend = fake()
    cc = Controller(backend, Mode.BACKGROUND, settle_seconds=0)
    obs = cc.observe()
    assert obs.screenshot is None
    cc.click(obs.find("Dark mode")[0].id)
    assert backend.events[-1][2] == "toggle"
    with pytest.raises(Unsupported):
        cc.click(obs.find("Logo")[0].id)  # no accessibility action
    with pytest.raises(Unsupported):
        cc.press("enter")
    with pytest.raises(Unsupported):
        cc.click((10, 10))


def test_background_failure_does_not_fall_back():
    backend = fake(perform_hook=lambda el, action, value: False)
    cc = Controller(backend, Mode.BACKGROUND, settle_seconds=0)
    obs = cc.observe()
    with pytest.raises(AllRoutesFailed):
        cc.click(obs.find("Display")[0].id)
    assert not any(e[0] == "button" for e in backend.events)


def test_pixel_mode_never_uses_accessibility():
    backend = fake()
    cc = Controller(backend, Mode.PIXEL, settle_seconds=0)
    obs = cc.observe()
    assert obs.tree is None
    result = cc.click((140, 110))
    assert result.route == "pointer"
    assert not any(e[0] == "perform" for e in backend.events)


def test_pixel_coordinates_are_scaled_for_retina():
    backend = fake(scale=2.0)
    cc = Controller(backend, Mode.PIXEL, settle_seconds=0)
    cc.observe()
    cc.click((280, 220))  # pixels in a 2x screenshot
    assert ("move", 140.0, 110.0) in backend.events


def test_stale_ids_rejected_after_new_observation():
    cc = Controller(fake(), settle_seconds=0)
    first = cc.observe()
    element = first.find("Display")[0]
    cc.observe()
    with pytest.raises(Exception) as info:
        cc.click(element)
    assert "STALE" in str(info.value)
    with pytest.raises(ElementNotFound):
        cc.click("e999")


def test_double_click_modifiers_and_hotkey():
    backend = fake()
    cc = Controller(backend, settle_seconds=0)
    obs = cc.observe()
    cc.double_click(obs.find("Display")[0].id, modifiers=["shift"])
    downs = [e for e in backend.events if e[0] == "button" and e[2] == "down"]
    assert len(downs) == 2
    assert backend.events[0] == ("key", "shift", "down")
    backend.events.clear()
    cc.hotkey("ctrl", "shift", "s")
    assert backend.events == [("key", "ctrl", "down"), ("key", "shift", "down"), ("key", "s", "down"),
                              ("key", "s", "up"), ("key", "shift", "up"), ("key", "ctrl", "up")]


def test_type_text_into_field_uses_set_value_then_keyboard():
    backend = fake()
    cc = Controller(backend, "hybrid", settle_seconds=0)
    obs = cc.observe()
    field = obs.find("Search")[0]
    assert cc.type_text("dark", field.id).route == "accessibility"
    backend.perform_hook = lambda el, a, v: False
    cc.observe()
    result = cc.type_text("dark", cc.observation.find("Search")[0].id)
    assert result.route == "keyboard"
    assert backend.events[-1] == ("type", "dark")


def test_held_inputs_released_on_exit():
    backend = fake()
    with Controller(backend, settle_seconds=0) as cc:
        cc.key_down("shift")
        cc.mouse_down()
        assert cc.held_inputs == {"keys": ["shift"], "buttons": ["left"]}
    assert backend.events[-2:] == [("button", "left", "up"), ("key", "shift", "up")]


def test_drag_and_scroll():
    backend = fake()
    cc = Controller(backend, settle_seconds=0)
    cc.observe(screenshot=True)
    cc.drag((10, 10), (110, 10), steps=4, duration=0)
    assert backend.events[1] == ("button", "left", "down")
    assert ("move", 110.0, 10.0) in backend.events
    cc.scroll(-3, at=(50, 50))
    assert backend.events[-1] == ("scroll", 0, -3)


class Detector:
    def __init__(self):
        self.calls = 0

    def detect(self, shot):
        self.calls += 1
        return [Element(role="text", name="Display", bounds=Rect(100, 100, 80, 20), actions=("click",)),
                Element(role="text", name="Canvas label", bounds=Rect(700, 700, 50, 10), actions=("click",))]


def test_visual_detection_only_when_tree_is_thin_and_merged():
    det = Detector()
    cc = Controller(fake(), detector=det, settle_seconds=0)
    cc.observe()
    assert det.calls == 0  # tree has 3 actionable elements
    obs = cc.observe(visual=True)
    assert det.calls == 1
    assert [e.name for e in obs.visual] == ["Canvas label"]  # "Display" duplicates the tree
    result = cc.click(obs.visual[0].id)
    assert result.route == "pointer"

    bare = FakeBackend(tree=None, accessibility=False)
    cc2 = Controller(bare, detector=det, settle_seconds=0)
    cc2.observe()
    assert det.calls == 2


def test_split_modes_background_detection_hybrid_action():
    backend = fake(perform_hook=lambda el, a, v: False)
    cc = Controller(backend, detection="background", action="hybrid", settle_seconds=0)
    obs = cc.observe()
    assert obs.screenshot is None and obs.tree is not None
    result = cc.click(obs.find("Display")[0].id)  # accessibility fails, pointer clicks the element centre
    assert result.route == "pointer"
    assert ("move", 140.0, 110.0) in backend.events
    with pytest.raises(ObservationRequired):
        cc.click((10, 10))  # no screenshot, so no pixel coordinates


def test_split_modes_hybrid_detection_pixel_action():
    backend = fake()
    cc = Controller(backend, detection="hybrid", action="pixel", settle_seconds=0)
    obs = cc.observe()
    assert obs.tree is not None and obs.screenshot is None  # the tree is enough
    assert cc.click(obs.find("Display")[0].id).route == "pointer"
    assert not any(e[0] == "perform" for e in backend.events)
    with pytest.raises(Unsupported):
        cc.invoke(obs.find("Display")[0].id)


def test_pixel_detection_always_runs_visual_and_skips_tree():
    det = Detector()
    cc = Controller(fake(), detection="pixel", action="hybrid", detector=det, settle_seconds=0)
    obs = cc.observe()
    assert obs.tree is None and det.calls == 1 and len(obs.visual) == 2


def test_mode_property_and_warning():
    cc = Controller(fake(), mode="hybrid")
    assert cc.mode is Mode.HYBRID
    cc.mode = "pixel"
    assert cc.detection_mode is Mode.PIXEL and cc.action_mode is Mode.PIXEL
    with pytest.warns(UserWarning):
        Controller(fake(), detection="pixel", action="background")


def test_kill_switch_stops_actions_and_releases_held_input():
    from computer_control import EmergencyStop, KillSwitch
    switch = KillSwitch()
    backend = fake()
    cc = Controller(backend, settle_seconds=0, kill_switch=switch)
    cc.observe(screenshot=True)
    cc.key_down("shift")
    switch.trip()
    with pytest.raises(EmergencyStop):
        cc.click((10, 10))
    assert backend.events[-1] == ("key", "shift", "up")  # released through the raw backend
    assert not any(e[0] == "button" for e in backend.events)
    with pytest.raises(EmergencyStop):
        cc.observe()
    switch.reset()
    cc.observe(screenshot=True)
    assert cc.click((10, 10)).ok


def test_kill_switch_interrupts_drag_midway():
    import threading
    from computer_control import EmergencyStop, KillSwitch
    switch = KillSwitch()
    backend = fake()
    cc = Controller(backend, settle_seconds=0, kill_switch=switch, route_timeout=None)
    cc.observe(screenshot=True)
    threading.Timer(0.05, switch.trip).start()
    with pytest.raises(EmergencyStop):
        cc.drag((0, 0), (500, 0), steps=50, duration=0.5)
    assert backend.events[-1] == ("button", "left", "up")
    assert sum(1 for e in backend.events if e[0] == "move") < 50


def test_default_modes_are_hybrid_detection_and_pixel_action():
    cc = Controller(fake(), settle_seconds=0, kill_switch=False)
    assert cc.detection_mode is Mode.HYBRID and cc.action_mode is Mode.PIXEL
    obs = cc.observe()
    assert obs.tree is not None and obs.screenshot is None              # hybrid perception, tree first
    assert cc.click(obs.find("Display")[0].id).route == "pointer"        # pixel motor, no accessibility
    both = Controller(fake(), "hybrid", kill_switch=False)
    assert both.detection_mode is both.action_mode is Mode.HYBRID


def test_set_mode_per_layer_and_settings():
    from computer_control.errors import InvalidArgument
    backend = fake()
    cc = Controller(backend, settle_seconds=0, kill_switch=False)
    assert cc.settings() == {"detection": "hybrid", "action": "pixel", "motor": "direct", "profile": None}
    assert cc.set_mode("motor", "background")["action"] == "background"
    assert cc.set_mode("perception", "pixel")["detection"] == "pixel"
    s = cc.set_mode("both", Mode.HYBRID)
    assert (s["detection"], s["action"]) == ("hybrid", "hybrid")
    obs = cc.observe()
    assert cc.click(obs.find("Display")[0].id).route == "accessibility"
    cc.set_mode("action", "pixel")
    obs = cc.observe()
    assert cc.click(obs.find("Display")[0].id).route == "pointer"
    for bad in [("eyes", "pixel"), ("action", "fast")]:
        with pytest.raises(InvalidArgument):
            cc.set_mode(*bad)


def test_profile_commands_on_the_controller():
    from computer_control.motor import AdvancedMotor, DirectMotor, list_profiles
    cc = Controller(fake(), settle_seconds=0, kill_switch=False)
    s = cc.create_profile("qa-1", seed=4)
    assert s["motor"] == "advance-movement" and s["profile"] == "qa-1" and "qa-1" in list_profiles()
    assert cc.create_profile("qa-2", use=False)["profile"] == "qa-1"
    assert cc.load_profile("qa-2")["profile"] == "qa-2" and isinstance(cc.motor, AdvancedMotor)
    assert cc.load_profile()["profile"] == "default"
    assert cc.set_motor("direct")["motor"] == "direct" and isinstance(cc.motor, DirectMotor)


def _count_screenshots(backend):
    calls, original = [], backend.screenshot

    def screenshot(region=None):
        calls.append(region)
        return original(region)
    backend.screenshot = screenshot
    return calls


def test_hybrid_detection_reads_the_tree_first_and_screenshots_only_as_fallback():
    backend = fake()
    shots = _count_screenshots(backend)
    cc = Controller(backend, settle_seconds=0)
    obs = cc.observe()
    assert shots == [] and "screenshot=true" in obs.describe()  # tells the model how to get one
    with pytest.raises(ObservationRequired, match="screenshot=true"):
        cc.click((10, 10))
    assert cc.observe(screenshot=True).screenshot is not None and len(shots) == 1
    assert cc.observe(visual=True).screenshot is not None  # visual detection reads pixels

    backend.tree = None  # the tree can't be read
    assert cc.observe().screenshot is not None
    assert cc.observe(screenshot=False).screenshot is None


def test_background_detection_never_takes_a_screenshot():
    backend = fake()
    shots = _count_screenshots(backend)
    cc = Controller(backend, detection="background", settle_seconds=0)
    obs = cc.observe(screenshot=True, visual=True)
    assert shots == [] and "background detection" in obs.describe()


def test_tree_without_usable_content_falls_back_to_a_screenshot():
    def button(name="", **kw):
        return Element(role="button", name=name, actions=("press",), **kw)
    mac_canvas = Element(role="window", name="Game", children=[
        *(button(n, window_control=True) for n in ("close", "minimise", "zoom")),
        *(Element(role="text", name=f"t{i}", actions=("show_menu",)) for i in range(5)),
        *(button() for _ in range(5))])  # unlabelled: the model can't tell them apart
    win_canvas = Element(role="window", name="Game", children=[
        Element(role="titlebar", children=[button(n) for n in ("Minimize", "Maximize", "Close")])])
    for tree in (mac_canvas, win_canvas):
        assert Controller(FakeBackend(tree=tree), settle_seconds=0).observe().screenshot is not None
