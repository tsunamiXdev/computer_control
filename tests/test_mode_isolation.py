"""The action (motor) layer may fall back across routes only in hybrid mode.

Pixel action mode must never reach accessibility; background action mode must never send
pointer or keyboard input. Every public action is driven in each mode and the backend's
recorded primitives are checked.
"""

import pytest

from computer_control import ComputerControlError, Controller, Mode, Rect
from computer_control import controller as controller_module
from computer_control.accessibility import Element
from computer_control.backends import FakeBackend
from computer_control.types import WindowInfo

INPUT_EVENTS = {"move", "button", "scroll", "key", "type"}
AX_EVENTS = {"perform"}


def make_tree():
    return Element(role="window", name="Settings", bounds=Rect(0, 0, 1280, 800), children=[
        Element(role="button", name="Display", bounds=Rect(100, 100, 80, 20),
                actions=("press", "show_menu")),
        Element(role="checkbox", name="Dark mode", bounds=Rect(100, 200, 20, 20), actions=("toggle",)),
        Element(role="text_field", name="Search", bounds=Rect(300, 50, 200, 24), settable=True),
    ])


def make(mode, **kw):
    window = WindowInfo(window_id="w1", title="Settings", app_name="Settings", pid=1,
                        bounds=Rect(0, 0, 1280, 800), focused=True)
    backend = FakeBackend(tree=make_tree(), windows=[window], **kw)
    cc = Controller(backend, detection=Mode.HYBRID, action=mode, settle_seconds=0, kill_switch=False)
    return backend, cc


def every_action(cc):
    """Each public motor action once, with element and point targets where they apply."""
    def ids():
        obs = cc.observe()
        return {e.name: e.id for e in obs.elements.values()}
    yield "click", lambda: cc.click(ids()["Display"])
    yield "click_point", lambda: (cc.observe(screenshot=True), cc.click((10, 10)))
    yield "double_click", lambda: cc.double_click(ids()["Display"])
    yield "right_click", lambda: cc.right_click(ids()["Display"])
    yield "middle_click", lambda: cc.middle_click(ids()["Display"])
    yield "click_modifiers", lambda: cc.click(ids()["Display"], modifiers=["shift"])
    yield "hover", lambda: cc.hover(ids()["Display"])
    yield "drag", lambda: (cc.observe(screenshot=True), cc.drag((10, 10), (50, 50), steps=2, duration=0))
    yield "scroll", lambda: cc.scroll(-3, at=ids()["Display"])
    yield "mouse_down", lambda: cc.mouse_down()
    yield "mouse_up", lambda: cc.mouse_up()
    yield "press", lambda: cc.press("enter")
    yield "hotkey", lambda: cc.hotkey("ctrl", "a")
    yield "key_down", lambda: cc.key_down("shift")
    yield "key_up", lambda: cc.key_up("shift")
    yield "type_text_field", lambda: cc.type_text("hi", ids()["Search"])
    yield "type_text_focused", lambda: cc.type_text("hi")
    yield "set_value", lambda: cc.set_value(ids()["Search"], "hi")
    yield "set_value_checkbox", lambda: cc.set_value(ids()["Dark mode"], True)
    yield "invoke", lambda: cc.invoke(ids()["Dark mode"], "toggle")
    yield "paste", lambda: cc.paste("hi")
    yield "focus_window", lambda: cc.focus_window("w1")
    yield "open_app", lambda: cc.open_app("Notes")


def drive(cc, monkeypatch):
    monkeypatch.setattr("computer_control.clipboard.set_clipboard", lambda text: None)
    for _, run in every_action(cc):
        try:
            run()
        except ComputerControlError:
            pass  # refusing is fine; what matters is which primitives ran
        cc.release_all()


@pytest.mark.parametrize("failing", [False, True])
def test_background_action_mode_never_sends_pointer_or_keyboard(monkeypatch, failing):
    hook = (lambda el, action, value: False) if failing else None
    backend, cc = make(Mode.BACKGROUND, perform_hook=hook)
    drive(cc, monkeypatch)
    kinds = {e[0] for e in backend.events}
    assert not kinds & INPUT_EVENTS, backend.events
    assert "perform" in kinds  # accessibility was actually used
    focus = [e for e in backend.events if e[0] == "focus_window"]
    assert focus and all(e[2]["keyboard"] is False for e in focus)
    assert all(r.route in (None, "accessibility", "window", "app") for r in cc.log)
    assert all(not r.fallbacks for r in cc.log if r.ok)


@pytest.mark.parametrize("failing", [False, True])
def test_pixel_action_mode_never_uses_accessibility(monkeypatch, failing):
    backend, cc = make(Mode.PIXEL)
    if failing:  # a failing pointer must not fall back to accessibility
        def boom(*a, **kw):
            raise controller_module.RouteFailed("pointer refused")
        backend.mouse_button = boom
        backend.key = boom
    drive(cc, monkeypatch)
    kinds = {e[0] for e in backend.events}
    assert not kinds & AX_EVENTS, backend.events
    if not failing:
        assert {"move", "button", "key", "type"} <= kinds
    focus = [e for e in backend.events if e[0] == "focus_window"]
    assert focus and all(e[2]["accessibility"] is False for e in focus)
    assert all(r.route in (None, "pointer", "keyboard", "window", "app") for r in cc.log)
    assert all(not r.fallbacks for r in cc.log if r.ok)


def test_hybrid_focus_window_may_use_keyboard_and_accessibility():
    backend, cc = make(Mode.HYBRID)
    cc.focus_window("w1")
    assert backend.events[-1] == ("focus_window", "w1", {"keyboard": True, "accessibility": True})


@pytest.mark.parametrize("mode,blocked", [(Mode.PIXEL, "accessibility"), (Mode.BACKGROUND, "pointer"),
                                          (Mode.BACKGROUND, "keyboard")])
def test_run_drops_routes_from_the_other_mode(mode, blocked):
    _, cc = make(mode)
    called = []
    allowed = "pointer" if mode is Mode.PIXEL else "accessibility"
    routes = [(blocked, lambda el: called.append(blocked)), (allowed, lambda el: called.append(allowed))]
    result = cc._run("probe", routes)
    assert called == [allowed] and result.route == allowed


@pytest.mark.parametrize("mode,route", [(Mode.PIXEL, "pointer"), (Mode.BACKGROUND, "accessibility")])
def test_no_fallback_outside_hybrid_even_within_one_mode(mode, route):
    _, cc = make(mode)
    called = []

    def fail(el):
        called.append("first")
        return False

    with pytest.raises(ComputerControlError):
        cc._run("probe", [(route, fail), (route, lambda el: called.append("second"))])
    assert called == ["first"]


def test_hybrid_still_falls_back_across_modes():
    _, cc = make(Mode.HYBRID)
    result = cc._run("probe", [("accessibility", lambda el: False), ("pointer", lambda el: None)])
    assert result.route == "pointer" and result.fallbacks[0][0] == "accessibility"


def test_every_route_name_is_classified():
    with pytest.raises(KeyError):
        make(Mode.HYBRID)[1]._run("probe", [("mystery", lambda el: None)])
