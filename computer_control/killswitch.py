"""Global emergency stop: Ctrl+Shift+P halts computer control at any time.

When the hotkey is pressed, the switch trips. Every later primitive the Controller sends raises
``EmergencyStop`` before reaching the operating system, held keys and buttons are released, and
the Agent ends its run. The switch stays tripped until ``reset()`` is called.

Listeners:
* Windows: ``RegisterHotKey`` on a background thread. While registered, Ctrl+Shift+P is
  reserved system-wide, so other apps don't receive it.
* macOS: a listen-only Quartz event tap. Needs the Accessibility (or Input Monitoring)
  permission for the app running Python. Other apps still receive the keystroke.
* Linux, X11: ``XGrabKey`` on the root window (python-xlib). Like Windows, Ctrl+Shift+P is then
  reserved for the switch while it listens.
* Linux, Wayland: Wayland has no global hotkeys for ordinary clients, so the switch reads the
  keyboards directly from ``/dev/input/event*`` (root or the ``input`` group). Other apps still
  receive the keystroke. Without that access it falls back to an XWayland grab, which only fires
  while an X11 app has focus, and warns.

Our own injected input can trip it too, so ``hotkey('ctrl', 'shift', 'p')`` stops control.
"""

from __future__ import annotations

import glob
import os
import select
import struct
import sys
import threading
import warnings

from .errors import ComputerControlError


class EmergencyStop(ComputerControlError):
    code = "EMERGENCY_STOP"


class KillSwitch:
    def __init__(self) -> None:
        self._tripped = threading.Event()
        self._listener: threading.Thread | None = None
        self._lock = threading.Lock()
        self.listening = False

    # ---------------------------------------------------------------- state
    @property
    def tripped(self) -> bool:
        return self._tripped.is_set()

    def trip(self) -> None:
        self._tripped.set()

    def reset(self) -> None:
        self._tripped.clear()

    def check(self) -> None:
        if self._tripped.is_set():
            raise EmergencyStop("stopped by the emergency hotkey (Ctrl+Shift+P); call reset() to continue")

    def wait(self, timeout: float | None = None) -> bool:
        return self._tripped.wait(timeout)

    # ---------------------------------------------------------------- listener
    def start(self) -> bool:
        """Start the platform hotkey listener once. Returns whether it is listening."""
        with self._lock:
            if self._listener is not None:
                return self.listening
            ready = threading.Event()
            target = {"win32": self._listen_windows, "darwin": self._listen_macos}.get(sys.platform)
            if sys.platform.startswith("linux"):
                target = self._listen_linux
            if target is None:
                return False
            self._listener = threading.Thread(target=target, args=(ready,), name="cc-killswitch", daemon=True)
            self._listener.start()
            ready.wait(2.0)
            if not self.listening:
                warnings.warn("the Ctrl+Shift+P emergency stop could not start; on macOS grant Accessibility "
                              "to the app running Python; on Linux Wayland give read access to "
                              "/dev/input (the 'input' group)", stacklevel=3)
            return self.listening

    def _listen_windows(self, ready: threading.Event) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT, VK_P, WM_HOTKEY, HOTKEY_ID = 0x2, 0x4, 0x4000, 0x50, 0x0312, 0xC0DE
        if not user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_P):
            ready.set()  # another program owns the combination
            return
        self.listening = True
        ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self.trip()
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)
            self.listening = False

    def _listen_macos(self, ready: threading.Event) -> None:
        import Quartz

        KEYCODE_P = 35
        wanted = Quartz.kCGEventFlagMaskControl | Quartz.kCGEventFlagMaskShift
        others = Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskAlternate

        def callback(proxy, event_type, event, refcon):
            if event_type == Quartz.kCGEventKeyDown:
                code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
                flags = Quartz.CGEventGetFlags(event)
                if code == KEYCODE_P and flags & wanted == wanted and not flags & others:
                    self.trip()
            elif event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                Quartz.CGEventTapEnable(tap, True)
            return event

        tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                      Quartz.kCGEventTapOptionListenOnly,
                                      Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown), callback, None)
        if tap is None:
            ready.set()  # permission missing
            return
        source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        self.listening = True
        ready.set()
        Quartz.CFRunLoopRun()
        self.listening = False

    # ---------------------------------------------------------------- Linux
    def _listen_linux(self, ready: threading.Event) -> None:
        wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland"
        if wayland:
            if _evdev_keyboards():
                self._listen_evdev(ready)
                return
            if os.environ.get("DISPLAY"):
                warnings.warn("emergency stop: no read access to /dev/input, so Ctrl+Shift+P only works "
                              "while an X11 (XWayland) app has focus", stacklevel=2)
        if os.environ.get("DISPLAY"):
            self._listen_x11(ready)
        else:
            ready.set()

    def _listen_x11(self, ready: threading.Event) -> None:
        try:
            from Xlib import X, XK, display, error
            conn = display.Display()
        except Exception:
            ready.set()
            return
        root = conn.screen().root
        keycode = conn.keysym_to_keycode(XK.string_to_keysym("p"))
        base = X.ControlMask | X.ShiftMask
        # Grab with every combination of Caps Lock and Num Lock (Mod2) so the lock keys don't matter.
        masks = [base | extra for extra in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask)]
        catcher = error.CatchError(error.BadAccess)
        for mask in masks:
            root.grab_key(keycode, mask, True, X.GrabModeAsync, X.GrabModeAsync, onerror=catcher)
        conn.sync()
        if catcher.get_error() is not None:  # another client owns the combination
            conn.close()
            ready.set()
            return
        self.listening = True
        ready.set()
        try:
            while True:
                event = conn.next_event()
                if event.type == X.KeyPress and event.detail == keycode:
                    self.trip()
        except Exception:
            pass
        finally:
            self.listening = False

    def _listen_evdev(self, ready: threading.Event) -> None:
        state = _ChordState()
        files: dict[str, int] = {}

        def rescan() -> None:  # pick up keyboards plugged in later, including our own uinput device
            for path in _evdev_keyboards():
                if path not in files:
                    try:
                        files[path] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                    except OSError:
                        pass

        rescan()
        self.listening = bool(files)
        ready.set()
        size = _INPUT_EVENT.size
        try:
            while self.listening:
                readable, _, _ = select.select(list(files.values()), [], [], 2.0)
                if not readable:
                    rescan()
                    continue
                for fd in readable:
                    try:
                        data = os.read(fd, size * 64)
                    except OSError:  # unplugged
                        path = next(p for p, f in files.items() if f == fd)
                        os.close(files.pop(path))
                        continue
                    for offset in range(0, len(data) - size + 1, size):
                        _, _, kind, code, value = _INPUT_EVENT.unpack_from(data, offset)
                        if kind == 1 and state.feed(code, value):
                            self.trip()
                if not files:
                    rescan()
        finally:
            for fd in files.values():
                os.close(fd)
            self.listening = False


_INPUT_EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux
_EV_KEY_BIT = 1 << 1


def _evdev_keyboards() -> list[str]:
    """Readable /dev/input/event* devices that report keys including P."""
    out = []
    for path in sorted(glob.glob("/dev/input/event*")):
        name = os.path.basename(path)
        try:
            with open(f"/sys/class/input/{name}/device/capabilities/ev", encoding="ascii") as fh:
                if not int(fh.read().strip(), 16) & _EV_KEY_BIT:
                    continue
            with open(f"/sys/class/input/{name}/device/capabilities/key", encoding="ascii") as fh:
                words = fh.read().split()
            bits = int("".join(w.rjust(16, "0") for w in words), 16)  # sysfs prints 64-bit words, high first
            if not bits >> 25 & 1:  # KEY_P
                continue
        except (OSError, ValueError):
            continue
        if os.access(path, os.R_OK):
            out.append(path)
    return out


class _ChordState:
    """Tracks evdev modifier keys; ``feed`` returns True on a Ctrl+Shift+P press."""

    CTRL, SHIFT, OTHER = {29, 97}, {42, 54}, {56, 100, 125, 126}
    KEY_P = 25

    def __init__(self) -> None:
        self.down: set[int] = set()

    def feed(self, code: int, value: int) -> bool:
        if value == 0:
            self.down.discard(code)
            return False
        if value == 1:
            self.down.add(code)
            return (code == self.KEY_P and bool(self.down & self.CTRL) and bool(self.down & self.SHIFT)
                    and not self.down & self.OTHER)
        return False  # 2 = autorepeat


_default: KillSwitch | None = None


def default_kill_switch() -> KillSwitch:
    """The process-wide switch shared by every Controller."""
    global _default
    if _default is None:
        _default = KillSwitch()
    return _default
