"""X11 driver for the Linux backend: XTest input, EWMH windows, the root window's geometry.

Uses ``python-xlib`` (pure Python, no compiler). Input goes through the XTEST extension, so the
X server treats it like real device input: it moves the real cursor, follows keyboard grabs and
reaches every X11 client. Under Wayland the same code only reaches XWayland clients, which is why
the Linux backend uses uinput there instead.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any

from ..errors import RouteFailed, Unsupported
from ..types import MouseButton, Rect, WindowInfo

from Xlib import X, XK, Xatom, display, error  # noqa: E402  (python-xlib)
from Xlib.ext import xtest  # noqa: E402
from Xlib.protocol import event as xevent  # noqa: E402

# Neutral key names -> X keysym names. Single characters are mapped by code point (see keysym_for).
KEYSYM_NAMES = {
    "enter": "Return", "return": "Return", "tab": "Tab", "space": "space", "backspace": "BackSpace",
    "delete": "Delete", "forwarddelete": "Delete", "esc": "Escape", "escape": "Escape",
    "insert": "Insert", "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "left": "Left", "right": "Right", "up": "Up", "down": "Down",
    "shift": "Shift_L", "ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L", "option": "Alt_L",
    "cmd": "Super_L", "command": "Super_L", "win": "Super_L", "super": "Super_L", "meta": "Super_L",
    "capslock": "Caps_Lock", "numlock": "Num_Lock", "scrolllock": "Scroll_Lock", "pause": "Pause",
    "printscreen": "Print", "menu": "Menu",
    "volumeup": "XF86AudioRaiseVolume", "volumedown": "XF86AudioLowerVolume", "volumemute": "XF86AudioMute",
}
KEYSYM_NAMES.update({f"f{i}": f"F{i}" for i in range(1, 25)})

BUTTONS = {MouseButton.LEFT: 1, MouseButton.MIDDLE: 2, MouseButton.RIGHT: 3}
WHEEL_UP, WHEEL_DOWN, WHEEL_LEFT, WHEEL_RIGHT = 4, 5, 6, 7


def keysym_for(key: str) -> int:
    """X keysym for a neutral key name or a single character. 0 when unknown."""
    name = KEYSYM_NAMES.get(key.lower()) if len(key) > 1 else None
    if name is not None:
        return XK.string_to_keysym(name)
    if len(key) == 1:
        if key == "\n":
            return XK.string_to_keysym("Return")
        if key == "\t":
            return XK.string_to_keysym("Tab")
        code = ord(key)
        # Latin-1 keysyms equal their code points; everything else uses the Unicode keysym range.
        return code if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF else 0x01000000 | code
    return XK.string_to_keysym(key)  # raw keysym names such as "KP_Enter"


class X11Driver:
    """One X connection. Every call is serialized: python-xlib connections aren't thread-safe."""

    def __init__(self, display_name: str | None = None) -> None:
        try:
            self.display = display.Display(display_name)
        except Exception as exc:  # Xlib.error.DisplayError and friends
            raise Unsupported(f"cannot open X display {display_name or os.environ.get('DISPLAY')!r}: {exc}") from exc
        if not self.display.has_extension("XTEST"):
            self.display.close()
            raise Unsupported("the X server has no XTEST extension, so input cannot be injected")
        self.root = self.display.screen().root
        self._lock = threading.RLock()
        self._free: list[int] | None = None  # unused keycodes, borrowed to type unmapped characters
        self._borrowed: dict[int, int] = {}  # keysym -> borrowed keycode, until _release_borrowed
        self._atoms: dict[str, int] = {}

    # ---------------------------------------------------------------- helpers
    def _atom(self, name: str) -> int:
        if name not in self._atoms:
            self._atoms[name] = self.display.intern_atom(name)
        return self._atoms[name]

    def _prop(self, window: Any, name: str, kind: int = X.AnyPropertyType) -> Any:
        try:
            prop = window.get_full_property(self._atom(name), kind)
        except error.XError:
            return None
        return None if prop is None else prop.value

    def _fake(self, kind: int, detail: int = 0, **kw: Any) -> None:
        xtest.fake_input(self.display, kind, detail, **kw)

    # ---------------------------------------------------------------- screen and pointer
    def screen_size(self) -> tuple[float, float]:
        with self._lock:
            geometry = self.root.get_geometry()
            return (float(geometry.width), float(geometry.height))

    def mouse_move(self, x: float, y: float) -> None:
        with self._lock:
            self._fake(X.MotionNotify, x=int(round(x)), y=int(round(y)))
            self.display.sync()

    def mouse_button(self, button: MouseButton, down: bool) -> None:
        with self._lock:
            self._fake(X.ButtonPress if down else X.ButtonRelease, BUTTONS[MouseButton(button)])
            self.display.sync()

    def scroll(self, dx: int, dy: int) -> None:
        with self._lock:
            # One wheel "click" per line. Positive dy scrolls up, positive dx scrolls left (as on macOS).
            for button, count in ((WHEEL_UP if dy > 0 else WHEEL_DOWN, abs(dy)),
                                  (WHEEL_LEFT if dx > 0 else WHEEL_RIGHT, abs(dx))):
                for _ in range(count):
                    self._fake(X.ButtonPress, button)
                    self._fake(X.ButtonRelease, button)
            self.display.sync()

    def cursor_position(self) -> tuple[float, float]:
        with self._lock:
            pointer = self.root.query_pointer()
            return (float(pointer.root_x), float(pointer.root_y))

    # ---------------------------------------------------------------- keyboard
    def _keycode(self, keysym: int) -> tuple[int, bool]:
        """(keycode, needs_shift) for a keysym that the current layout has on level 1 or 2."""
        for keycode, index in self.display.keysym_to_keycodes(keysym):
            if index in (0, 1):
                return keycode, index == 1
        return 0, False

    def _borrow(self, keysym: int) -> int:
        """Map ``keysym`` onto an unused keycode (the xdotool trick) and return that keycode.

        Each character gets its own keycode until ``_release_borrowed``: clients translate a key
        event with the keymap they hold when they process it, so remapping a keycode that still
        has events in flight would type the wrong character."""
        if keysym in self._borrowed:
            return self._borrowed[keysym]
        if self._free is None:
            first = self.display.display.info.min_keycode
            count = self.display.display.info.max_keycode - first + 1
            mapping = self.display.get_keyboard_mapping(first, count)
            self._free = [first + i for i in range(count - 1, -1, -1) if not any(mapping[i])]
        if not self._free:
            raise Unsupported("no free keycode to type characters missing from the keyboard layout")
        if len(self._borrowed) >= len(self._free):
            self._release_borrowed()  # all in use: let earlier events drain, then start over
        keycode = self._free[len(self._borrowed)]
        self.display.change_keyboard_mapping(keycode, [(keysym, keysym)])
        self.display.sync()
        time.sleep(0.05)  # let clients see the MappingNotify before the key event
        self._borrowed[keysym] = keycode
        return keycode

    def _release_borrowed(self) -> None:
        if self._borrowed:
            time.sleep(0.2)  # clients must translate the last borrowed key before it disappears
            for keycode in self._borrowed.values():
                self.display.change_keyboard_mapping(keycode, [(0, 0)])
            self.display.sync()
            self._borrowed.clear()

    def key(self, key: str, down: bool) -> None:
        keysym = keysym_for(key)
        if not keysym:
            raise Unsupported(f"unknown key {key!r}")
        with self._lock:
            keycode, _ = self._keycode(keysym)
            if not keycode:
                if len(key) != 1:
                    raise Unsupported(f"key {key!r} is not on this keyboard layout")
                keycode = self._borrow(keysym)
            self._fake(X.KeyPress if down else X.KeyRelease, keycode)
            self.display.sync()

    def type_text(self, text: str) -> None:
        with self._lock:
            shift = self._keycode(XK.string_to_keysym("Shift_L"))[0]
            try:
                for ch in text:
                    keysym = keysym_for(ch)
                    keycode, needs_shift = self._keycode(keysym)
                    if not keycode:
                        keycode, needs_shift = self._borrow(keysym), False
                    if needs_shift and shift:
                        self._fake(X.KeyPress, shift)
                    self._fake(X.KeyPress, keycode)
                    self._fake(X.KeyRelease, keycode)
                    if needs_shift and shift:
                        self._fake(X.KeyRelease, shift)
                    self.display.sync()
            finally:
                self._release_borrowed()

    # ---------------------------------------------------------------- windows (EWMH)
    def _client_windows(self) -> list[Any]:
        ids = self._prop(self.root, "_NET_CLIENT_LIST", Xatom.WINDOW)
        if ids is not None:
            return [self.display.create_resource_object("window", wid) for wid in ids]
        # No EWMH window manager (a bare Xvfb, say): use the root's mapped, titled children.
        out = []
        for child in self.root.query_tree().children:
            try:
                if child.get_attributes().map_state == X.IsViewable and self._title(child):
                    out.append(child)
            except error.XError:
                continue
        return out

    def _title(self, window: Any) -> str:
        name = self._prop(window, "_NET_WM_NAME", self._atom("UTF8_STRING"))
        if name is None:
            name = self._prop(window, "WM_NAME")
        if isinstance(name, bytes):
            return name.decode("utf-8", "replace")
        return str(name or "")

    def _active(self) -> int:
        value = self._prop(self.root, "_NET_ACTIVE_WINDOW", Xatom.WINDOW)
        if value:
            return int(value[0])
        focus = self.display.get_input_focus().focus
        return int(getattr(focus, "id", 0) or 0)

    def _bounds(self, window: Any) -> Rect:
        geometry = window.get_geometry()
        origin = window.translate_coords(self.root, 0, 0)
        return Rect(float(-origin.x), float(-origin.y), float(geometry.width), float(geometry.height))

    def list_windows(self) -> list[WindowInfo]:
        with self._lock:
            active = self._active()
            out: list[WindowInfo] = []
            for window in self._client_windows():
                try:
                    title = self._title(window)
                    pid_prop = self._prop(window, "_NET_WM_PID", Xatom.CARDINAL)
                    pid = int(pid_prop[0]) if pid_prop else None
                    wm_class = window.get_wm_class()
                    app = (wm_class[1] if wm_class else "") or _process_name(pid)
                    out.append(WindowInfo(window_id=str(window.id), app_name=app, title=title,
                                          bounds=self._bounds(window), pid=pid,
                                          focused=window.id == active))
                except error.XError:  # the window went away while we looked
                    continue
            return out

    def focus_window(self, window_id: str) -> None:
        with self._lock:
            window = self.display.create_resource_object("window", int(window_id))
            supported = self._prop(self.root, "_NET_SUPPORTED", Xatom.ATOM) or []
            if self._atom("_NET_ACTIVE_WINDOW") in supported:
                # Source indication 2 = pager: window managers honour it without focus-stealing checks.
                message = xevent.ClientMessage(window=window, client_type=self._atom("_NET_ACTIVE_WINDOW"),
                                               data=(32, [2, X.CurrentTime, 0, 0, 0]))
                self.root.send_event(message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            else:
                window.map()
                window.configure(stack_mode=X.Above)
                window.set_input_focus(X.RevertToParent, X.CurrentTime)
            self.display.sync()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with self._lock:
                if self._active() == int(window_id):
                    return
            time.sleep(0.05)
        raise RouteFailed(f"the window manager did not activate window {window_id}")

    def close(self) -> None:
        with self._lock:
            try:
                self.display.close()
            except Exception:
                pass


def _process_name(pid: int | None) -> str:
    if not pid:
        return ""
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""
