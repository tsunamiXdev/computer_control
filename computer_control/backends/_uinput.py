"""uinput driver for the Linux backend: kernel-level virtual input devices.

Used on Wayland, where compositors don't accept synthetic X11 input. The kernel's ``/dev/uinput``
creates two virtual devices: a keyboard and an absolute pointer (like a VM's USB tablet). The
compositor reads them through libinput as if they were plugged in, so input reaches every app.

Needs write access to ``/dev/uinput``: run as root, or add a udev rule such as
``KERNEL=="uinput", GROUP="input", MODE="0660"`` and put the user in the ``input`` group.

Limits that come from Wayland itself, not from this code:
* The cursor position can't be read back; ``cursor_position`` returns the last position sent.
* Absolute coordinates map onto the whole desktop. With several monitors the compositor decides
  how a tablet-like device spans them, so set ``screen_size`` to the desktop's logical size.
* Text is typed by key codes on a US layout; characters outside it raise ``Unsupported`` (use
  ``paste`` instead).
"""

from __future__ import annotations

import fcntl
import os
import struct
import threading
import time

from ..errors import PermissionMissing, Unsupported
from ..types import MouseButton

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0x00, 0x01, 0x02, 0x03
SYN_REPORT = 0
REL_HWHEEL, REL_WHEEL = 0x06, 0x08
ABS_X, ABS_Y = 0x00, 0x01
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
BUS_USB = 0x03
ABS_MAX = 32767

UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_RELBIT = 0x40045566
UI_SET_ABSBIT = 0x40045567

INPUT_EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux
USER_DEV = struct.Struct("80sHHHHi" + "64i" * 4)  # struct uinput_user_dev (legacy setup, every kernel)

BUTTONS = {MouseButton.LEFT: BTN_LEFT, MouseButton.RIGHT: BTN_RIGHT, MouseButton.MIDDLE: BTN_MIDDLE}

# Neutral key names -> evdev KEY_* codes (linux/input-event-codes.h).
KEYCODES: dict[str, int] = {
    "esc": 1, "escape": 1, "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10,
    "0": 11, "-": 12, "=": 13, "backspace": 14, "tab": 15, "q": 16, "w": 17, "e": 18, "r": 19, "t": 20,
    "y": 21, "u": 22, "i": 23, "o": 24, "p": 25, "[": 26, "]": 27, "enter": 28, "return": 28,
    "ctrl": 29, "control": 29, "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37,
    "l": 38, ";": 39, "'": 40, "`": 41, "shift": 42, "\\": 43, "z": 44, "x": 45, "c": 46, "v": 47,
    "b": 48, "n": 49, "m": 50, ",": 51, ".": 52, "/": 53, "alt": 56, "option": 56, "space": 57,
    "capslock": 58, "numlock": 69, "scrolllock": 70, "home": 102, "up": 103, "pageup": 104,
    "left": 105, "right": 106, "end": 107, "down": 108, "pagedown": 109, "insert": 110, "delete": 111,
    "forwarddelete": 111, "volumemute": 113, "volumedown": 114, "volumeup": 115, "pause": 119,
    "cmd": 125, "command": 125, "win": 125, "super": 125, "meta": 125, "menu": 127, "printscreen": 99,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64, "f7": 65, "f8": 66, "f9": 67,
    "f10": 68, "f11": 87, "f12": 88,
}
KEYCODES.update({f"f{i}": 183 + i - 13 for i in range(13, 25)})  # KEY_F13 = 183
KEY_SHIFT = 42
# Characters that need Shift on a US layout -> the unshifted key.
SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))


def char_key(ch: str) -> tuple[int, bool]:
    """(evdev code, needs_shift) for a character on a US layout."""
    if ch == "\n":
        return KEYCODES["enter"], False
    if ch == "\t":
        return KEYCODES["tab"], False
    if ch == " ":
        return KEYCODES["space"], False
    if ch.isascii() and ch.isalpha():
        return KEYCODES[ch.lower()], ch.isupper()
    if ch in SHIFTED:
        return KEYCODES[SHIFTED[ch]], True
    if ch in KEYCODES:
        return KEYCODES[ch], False
    raise Unsupported(f"cannot type {ch!r} with a uinput keyboard (US layout); use paste() instead")


class UInputDriver:
    """A virtual keyboard and absolute pointer. Coordinates are in ``screen_size`` units."""

    def __init__(self, screen_size: tuple[float, float], path: str = "/dev/uinput") -> None:
        self.width, self.height = screen_size
        self._lock = threading.Lock()
        self._position = (self.width / 2, self.height / 2)
        try:
            self._keyboard = self._create(path, "computer_control keyboard", keys=set(KEYCODES.values()) | {KEY_SHIFT})
            self._pointer = self._create(path, "computer_control pointer", keys=set(BUTTONS.values()),
                                         rel=(REL_WHEEL, REL_HWHEEL), absolute=True)
        except PermissionError as exc:
            raise PermissionMissing(f"no write access to {path}; run as root or give the 'input' group "
                                    "access with a udev rule (see the README's Linux section)") from exc
        except FileNotFoundError as exc:
            raise Unsupported(f"{path} does not exist; load the uinput kernel module (modprobe uinput)") from exc
        time.sleep(0.3)  # give the compositor time to pick up the new devices

    @staticmethod
    def _create(path: str, name: str, *, keys: set[int], rel: tuple[int, ...] = (), absolute: bool = False) -> int:
        fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
            for code in sorted(keys):
                fcntl.ioctl(fd, UI_SET_KEYBIT, code)
            if rel:
                fcntl.ioctl(fd, UI_SET_EVBIT, EV_REL)
                for code in rel:
                    fcntl.ioctl(fd, UI_SET_RELBIT, code)
            absmax = [0] * 64
            if absolute:
                fcntl.ioctl(fd, UI_SET_EVBIT, EV_ABS)
                for code in (ABS_X, ABS_Y):
                    fcntl.ioctl(fd, UI_SET_ABSBIT, code)
                    absmax[code] = ABS_MAX
            os.write(fd, USER_DEV.pack(name.encode()[:79], BUS_USB, 0x1209, 0x0CC0 + absolute, 1, 0,
                                       *absmax, *([0] * 64), *([0] * 64), *([0] * 64)))
            fcntl.ioctl(fd, UI_DEV_CREATE)
        except Exception:
            os.close(fd)
            raise
        return fd

    def _emit(self, fd: int, *events: tuple[int, int, int]) -> None:
        data = b"".join(INPUT_EVENT.pack(0, 0, t, c, v) for t, c, v in events)
        os.write(fd, data + INPUT_EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))

    # ---------------------------------------------------------------- pointer
    def mouse_move(self, x: float, y: float) -> None:
        ax = int(round(max(0.0, min(x, self.width - 1)) / max(self.width - 1, 1) * ABS_MAX))
        ay = int(round(max(0.0, min(y, self.height - 1)) / max(self.height - 1, 1) * ABS_MAX))
        with self._lock:
            self._emit(self._pointer, (EV_ABS, ABS_X, ax), (EV_ABS, ABS_Y, ay))
            self._position = (float(x), float(y))

    def mouse_button(self, button: MouseButton, down: bool) -> None:
        with self._lock:
            self._emit(self._pointer, (EV_KEY, BUTTONS[MouseButton(button)], 1 if down else 0))

    def scroll(self, dx: int, dy: int) -> None:
        events = []
        if dy:
            events.append((EV_REL, REL_WHEEL, int(dy)))  # positive = up, as in the Backend contract
        if dx:
            events.append((EV_REL, REL_HWHEEL, -int(dx)))  # positive dx scrolls left
        if events:
            with self._lock:
                self._emit(self._pointer, *events)

    def cursor_position(self) -> tuple[float, float]:
        return self._position

    # ---------------------------------------------------------------- keyboard
    def key(self, key: str, down: bool) -> None:
        code = KEYCODES.get(key.lower())
        if code is None:
            if len(key) != 1:
                raise Unsupported(f"unknown key {key!r}")
            code, _ = char_key(key)
        with self._lock:
            self._emit(self._keyboard, (EV_KEY, code, 1 if down else 0))

    def type_text(self, text: str) -> None:
        plan = [char_key(ch) for ch in text]  # fail before typing anything
        with self._lock:
            for code, shift in plan:
                if shift:
                    self._emit(self._keyboard, (EV_KEY, KEY_SHIFT, 1))
                self._emit(self._keyboard, (EV_KEY, code, 1))
                self._emit(self._keyboard, (EV_KEY, code, 0))
                if shift:
                    self._emit(self._keyboard, (EV_KEY, KEY_SHIFT, 0))
                time.sleep(0.002)

    def close(self) -> None:
        for fd in (self._keyboard, self._pointer):
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(fd)
