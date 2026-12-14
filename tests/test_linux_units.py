"""Linux backend pieces that need no display: session detection, key tables, uinput packing,
the evdev emergency-stop chord, clipboard tool choice, and stop-time key release."""

from __future__ import annotations

import sys

import pytest

from computer_control import Controller, EmergencyStop, KillSwitch
from computer_control.backends import FakeBackend
from computer_control.errors import Unsupported

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")


class TrippingBackend(FakeBackend):
    """Trips the switch as soon as 'p' goes down, like a real Ctrl+Shift+P reaching the listener."""

    def __init__(self, switch: KillSwitch) -> None:
        super().__init__()
        self.switch = switch

    def key(self, key: str, down: bool) -> None:
        super().key(key, down)
        if key == "p" and down:
            self.switch.trip()


def test_emergency_stop_releases_every_key_it_pressed():
    switch = KillSwitch()
    backend = TrippingBackend(switch)
    cc = Controller(backend, kill_switch=switch)
    with pytest.raises(EmergencyStop):
        cc.hotkey("ctrl", "shift", "p")
    downs = [k for kind, k, state in backend.events if kind == "key" and state == "down"]
    ups = [k for kind, k, state in backend.events if kind == "key" and state == "up"]
    assert sorted(downs) == sorted(ups) == ["ctrl", "p", "shift"]


@linux
def test_detect_session():
    from computer_control.backends.linux import detect_session
    assert detect_session({"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"}) == "wayland"
    assert detect_session({"XDG_SESSION_TYPE": "tty", "DISPLAY": ":1"}) == "x11"
    assert detect_session({"WAYLAND_DISPLAY": "wayland-0"}) == "wayland"
    with pytest.raises(Unsupported):
        detect_session({})


@linux
def test_x11_keysyms():
    pytest.importorskip("Xlib")
    from computer_control.backends._x11 import keysym_for
    assert keysym_for("enter") == 0xFF0D
    assert keysym_for("a") == ord("a") and keysym_for("A") == ord("A")
    assert keysym_for("ü") == 0xFC  # Latin-1
    assert keysym_for("€") == 0x010020AC  # Unicode keysym range
    assert keysym_for("\n") == keysym_for("enter")
    assert keysym_for("cmd") == keysym_for("win") == 0xFFEB  # Super_L
    assert keysym_for("f12") == 0xFFC9


@linux
def test_uinput_tables_and_structs():  # _uinput imports fcntl, which Windows lacks
    from computer_control.backends import _uinput as u
    assert u.USER_DEV.size == 1116  # sizeof(struct uinput_user_dev)
    assert u.char_key("a") == (30, False)
    assert u.char_key("A") == (30, True)
    assert u.char_key("!") == (2, True)
    assert u.char_key("\n") == (28, False)
    assert u.KEYCODES["f13"] == 183 and u.KEYCODES["f24"] == 194
    with pytest.raises(Unsupported):
        u.char_key("é")


def test_evdev_chord():
    from computer_control.killswitch import _ChordState
    chord = _ChordState()
    assert not chord.feed(29, 1)  # ctrl
    assert not chord.feed(25, 1)  # p without shift
    chord.feed(25, 0)
    chord.feed(42, 1)  # shift
    assert chord.feed(25, 1)
    assert not chord.feed(25, 2)  # autorepeat
    chord.feed(25, 0)
    chord.feed(56, 1)  # alt held: a different shortcut
    assert not chord.feed(25, 1)


@linux
def test_linux_clipboard_tool_choice(monkeypatch):
    from computer_control import clipboard
    calls = []
    monkeypatch.setattr(clipboard.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw["input"])))
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: name in ("wl-copy", "xsel"))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    clipboard.set_clipboard("hi")
    assert calls[-1] == (["wl-copy"], b"hi")
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.setenv("DISPLAY", ":0")
    clipboard.set_clipboard("x")
    assert calls[-1][0][0] == "xsel"
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: None)
    with pytest.raises(Unsupported):
        clipboard.set_clipboard("x")


@linux
def test_linux_backend_is_the_default(monkeypatch):
    from computer_control import backends
    seen = {}
    monkeypatch.setattr(backends, "load_backend", lambda name, **kw: seen.setdefault("name", name))
    backends.default_backend()
    assert seen["name"] == "linux"
