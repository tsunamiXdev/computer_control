"""Global emergency stop: Ctrl+Shift+P halts computer control at any time.

When the hotkey is pressed, the switch trips. Every later primitive the Controller sends raises
``EmergencyStop`` before reaching the operating system, held keys and buttons are released, and
the Agent ends its run. The switch stays tripped until ``reset()`` is called.

Listeners:
* Windows: ``RegisterHotKey`` on a background thread. While registered, Ctrl+Shift+P is
  reserved system-wide, so other apps don't receive it.
* macOS: a listen-only Quartz event tap. Needs the Accessibility (or Input Monitoring)
  permission for the app running Python. Other apps still receive the keystroke.

Our own injected input can trip it too, so ``hotkey('ctrl', 'shift', 'p')`` stops control.
"""

from __future__ import annotations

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
            if target is None:
                return False
            self._listener = threading.Thread(target=target, args=(ready,), name="cc-killswitch", daemon=True)
            self._listener.start()
            ready.wait(2.0)
            if not self.listening:
                warnings.warn("the Ctrl+Shift+P emergency stop could not start; on macOS grant Accessibility "
                              "to the app running Python", stacklevel=3)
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


_default: KillSwitch | None = None


def default_kill_switch() -> KillSwitch:
    """The process-wide switch shared by every Controller."""
    global _default
    if _default is None:
        _default = KillSwitch()
    return _default
