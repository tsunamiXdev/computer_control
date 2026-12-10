"""Windows backend.

* Pointer and keyboard: ``SendInput`` through ctypes (real system input), with per-monitor
  DPI awareness so screen units are physical pixels.
* Screenshots: ``mss``.
* Accessibility: UI Automation through the ``uiautomation`` package (optional). Invoke,
  Toggle, Value, ExpandCollapse and SelectionItem patterns act on controls without the
  pointer, which is what background mode uses.

Status: written against the Win32 and uiautomation APIs, not yet run on a Windows machine.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from typing import Any

from PIL import Image

from .. import accessibility as ax
from ..accessibility import Element
from ..errors import RouteFailed, Unsupported
from ..types import Capabilities, JsonValue, MouseButton, Rect, Screenshot, WindowInfo
from .base import Backend

if sys.platform != "win32":  # pragma: no cover - import guard
    raise ImportError("the windows backend only runs on Windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_EXTENDEDKEY = 0x0002, 0x0004, 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
WHEEL_DELTA = 120
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10, "ctrl": 0x11,
    "control": 0x11, "alt": 0x12, "option": 0x12, "pause": 0x13, "capslock": 0x14, "esc": 0x1B,
    "escape": 0x1B, "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "printscreen": 0x2C, "insert": 0x2D,
    "delete": 0x2E, "win": 0x5B, "cmd": 0x5B, "command": 0x5B, "menu": 0x5D, "numlock": 0x90,
    "scrolllock": 0x91, ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK.update({chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)})
VK.update({str(d): 0x30 + d for d in range(10)})
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D}

BUTTON_FLAGS = {
    MouseButton.LEFT: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    MouseButton.RIGHT: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    MouseButton.MIDDLE: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

ROLE_FROM_UIA = {  # ControlTypeName -> neutral role
    "ButtonControl": "button", "CheckBoxControl": "checkbox", "ComboBoxControl": "combobox",
    "EditControl": "text_field", "HyperlinkControl": "link", "ListControl": "list",
    "ListItemControl": "list_item", "MenuControl": "menu", "MenuBarControl": "menu_bar",
    "MenuItemControl": "menu_item", "RadioButtonControl": "radio", "SliderControl": "slider",
    "TabControl": "tab_list", "TabItemControl": "tab", "TextControl": "text", "TreeControl": "tree",
    "TreeItemControl": "tree_item", "WindowControl": "window", "PaneControl": "group",
    "GroupControl": "group", "ToolBarControl": "toolbar", "DocumentControl": "document",
    "ImageControl": "image", "SplitButtonControl": "button", "ToggleButtonControl": "toggle",
}


def _send(*inputs: INPUT) -> None:
    array = (INPUT * len(inputs))(*inputs)
    if user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT)) != len(inputs):
        raise OSError(ctypes.get_last_error(), "SendInput was blocked (UIPI or a secure desktop?)")


def _mouse(flags: int, data: int = 0) -> INPUT:
    return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    return INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


class WindowsBackend(Backend):
    name = "windows"

    def __init__(self, *, use_uia: bool = True) -> None:
        try:  # per-monitor v2: screen units == physical pixels
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                user32.SetProcessDPIAware()
        import mss
        self._mss = mss.mss()
        self._uia = None
        if use_uia:
            try:
                import uiautomation
                self._uia = uiautomation
            except ImportError:
                self._uia = None

    # ---------------------------------------------------------------- capabilities
    def capabilities(self) -> Capabilities:
        return Capabilities(platform="windows", accessibility=self._uia is not None, window_list=True,
                            permissions={"accessibility": True, "screen_recording": True})

    # ---------------------------------------------------------------- pointer
    def mouse_move(self, x: float, y: float) -> None:
        if not user32.SetCursorPos(int(round(x)), int(round(y))):
            raise OSError(ctypes.get_last_error(), "SetCursorPos failed")

    def mouse_button(self, button: MouseButton, down: bool, *, click_count: int = 1) -> None:
        down_flag, up_flag = BUTTON_FLAGS[MouseButton(button)]
        _send(_mouse(down_flag if down else up_flag))

    def scroll(self, dx: int, dy: int) -> None:
        events = []
        if dy:
            events.append(_mouse(MOUSEEVENTF_WHEEL, dy * WHEEL_DELTA))
        if dx:
            events.append(_mouse(MOUSEEVENTF_HWHEEL, -dx * WHEEL_DELTA))
        _send(*events)

    def cursor_position(self) -> tuple[float, float]:
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        return (float(point.x), float(point.y))

    # ---------------------------------------------------------------- keyboard
    def key(self, key: str, down: bool) -> None:
        name = key.lower()
        vk = VK.get(name)
        if vk is None:
            if len(key) == 1:  # a character with no VK: send it as Unicode
                code = ord(key)
                _send(_key(scan=code, flags=KEYEVENTF_UNICODE | (0 if down else KEYEVENTF_KEYUP)))
                return
            raise Unsupported(f"unknown key {key!r}")
        flags = (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0) | (0 if down else KEYEVENTF_KEYUP)
        _send(_key(vk=vk, flags=flags))

    def type_text(self, text: str) -> None:
        events: list[INPUT] = []
        for ch in text:
            if ch == "\n":
                events += [_key(vk=0x0D), _key(vk=0x0D, flags=KEYEVENTF_KEYUP)]
                continue
            if ch == "\t":
                events += [_key(vk=0x09), _key(vk=0x09, flags=KEYEVENTF_KEYUP)]
                continue
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):  # surrogate pairs are sent as two units
                unit = int.from_bytes(data[i:i + 2], "little")
                events += [_key(scan=unit, flags=KEYEVENTF_UNICODE),
                           _key(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
        if events:
            _send(*events)

    # ---------------------------------------------------------------- screen
    def screen_size(self) -> tuple[float, float]:
        return (float(user32.GetSystemMetrics(0)), float(user32.GetSystemMetrics(1)))

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        if region is None:
            mon = self._mss.monitors[1]  # primary display
            area = {"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]}
        else:
            area = {"left": int(region.x), "top": int(region.y), "width": max(1, int(region.width)),
                    "height": max(1, int(region.height))}
        raw = self._mss.grab(area)
        image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return Screenshot(image=image, origin=(float(area["left"]), float(area["top"])), scale=1.0)

    # ---------------------------------------------------------------- windows
    def list_windows(self) -> list[WindowInfo]:
        foreground = user32.GetForegroundWindow()
        out: list[WindowInfo] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def callback(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length == 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append(WindowInfo(window_id=str(hwnd), app_name=_process_name(pid.value), title=buffer.value,
                                  bounds=Rect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
                                  pid=pid.value, focused=hwnd == foreground))
            return True

        user32.EnumWindows(callback, 0)
        return out

    def focus_window(self, window_id: str, *, keyboard: bool = True, accessibility: bool = True) -> None:
        hwnd = wintypes.HWND(int(window_id))
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        # Windows only lets the foreground process change focus; a lone Alt tap lifts that lock.
        # The tap is keyboard input, so background action mode skips it.
        if keyboard:
            _send(_key(vk=0x12), _key(vk=0x12, flags=KEYEVENTF_KEYUP))
        if not user32.SetForegroundWindow(hwnd):
            hint = "" if keyboard else " (background mode cannot send the Alt key that lifts the focus lock)"
            raise RouteFailed(f"SetForegroundWindow refused, error {ctypes.get_last_error()}{hint}")

    def open_app(self, name: str) -> None:
        if os.path.exists(name):
            os.startfile(name)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["cmd", "/c", "start", "", name], shell=False)

    # ---------------------------------------------------------------- accessibility (UIA)
    def _require_uia(self):
        if self._uia is None:
            raise Unsupported("install the 'uiautomation' package for accessibility on Windows")
        return self._uia

    def accessibility_tree(self, window_id: str | None = None, *, max_depth: int = 40,
                           max_elements: int = 3000) -> Element:
        auto = self._require_uia()
        hwnd = int(window_id) if window_id else user32.GetForegroundWindow()
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            raise Unsupported(f"no UI Automation element for window {hwnd}")
        count = 0

        def build(control: Any, depth: int) -> Element:
            nonlocal count
            count += 1
            node = _uia_element(auto, control)
            if depth < max_depth and count < max_elements:
                try:
                    children = control.GetChildren()
                except Exception:
                    children = []
                for child in children:
                    if count >= max_elements:
                        break
                    node.children.append(build(child, depth + 1))
            return node

        return build(root, 0)

    def perform(self, element: Element, action: str, value: JsonValue = None) -> bool:
        auto = self._require_uia()
        control = element.native
        if control is None:
            return False
        pid = auto.PatternId
        try:
            if action == ax.PRESS:
                pattern = control.GetPattern(pid.InvokePattern)
                if pattern is not None:
                    pattern.Invoke()
                    return True
                legacy = control.GetPattern(pid.LegacyIAccessiblePattern)
                if legacy is not None:
                    legacy.DoDefaultAction()
                    return True
                return False
            if action == ax.TOGGLE:
                pattern = control.GetPattern(pid.TogglePattern)
                if pattern is None:
                    return False
                pattern.Toggle()
                return True
            if action == ax.SET_VALUE:
                pattern = control.GetPattern(pid.ValuePattern)
                if pattern is None or pattern.IsReadOnly:
                    range_pattern = control.GetPattern(pid.RangeValuePattern)
                    if range_pattern is None:
                        return False
                    range_pattern.SetValue(float(value))
                    return True
                pattern.SetValue(str(value))
                return True
            if action in (ax.EXPAND, ax.COLLAPSE):
                pattern = control.GetPattern(pid.ExpandCollapsePattern)
                if pattern is None:
                    return False
                pattern.Expand() if action == ax.EXPAND else pattern.Collapse()
                return True
            if action == ax.SELECT:
                pattern = control.GetPattern(pid.SelectionItemPattern)
                if pattern is None:
                    return False
                pattern.Select()
                return True
            if action == ax.FOCUS:
                control.SetFocus()
                return True
        except Exception as exc:  # COM errors become route failures
            raise Unsupported(f"UI Automation {action} failed: {exc}") from exc
        return False

    def close(self) -> None:
        self._mss.close()


def _uia_element(auto: Any, control: Any) -> Element:
    pid = auto.PatternId
    actions: list[str] = []
    settable = False
    value = None
    for action, pattern_id in ((ax.PRESS, pid.InvokePattern), (ax.TOGGLE, pid.TogglePattern),
                               (ax.SELECT, pid.SelectionItemPattern), (ax.EXPAND, pid.ExpandCollapsePattern)):
        try:
            if control.GetPattern(pattern_id) is not None:
                actions.append(action)
                if action == ax.EXPAND:
                    actions.append(ax.COLLAPSE)
        except Exception:
            pass
    try:
        vp = control.GetPattern(pid.ValuePattern)
        if vp is not None:
            value = vp.Value
            settable = not vp.IsReadOnly
    except Exception:
        pass
    if value is None and control.ControlTypeName in ("DocumentControl", "EditControl"):
        try:  # rich editors (Win11 Notepad, WordPad) expose text only through TextPattern
            text_pattern = control.GetPattern(pid.TextPattern)
            if text_pattern is not None:
                value = text_pattern.DocumentRange.GetText(4000)
        except Exception:
            pass
    try:
        tp = control.GetPattern(pid.TogglePattern)
        if tp is not None:
            value = {0: "off", 1: "on", 2: "mixed"}.get(int(tp.ToggleState), value)
    except Exception:
        pass
    bounds = None
    try:
        r = control.BoundingRectangle
        if r.width() > 0 and r.height() > 0:
            bounds = Rect(r.left, r.top, r.width(), r.height())
    except Exception:
        pass
    return Element(role=ROLE_FROM_UIA.get(control.ControlTypeName, control.ControlTypeName.replace("Control", "").lower()),
                   name=control.Name or "", value=value, bounds=bounds, enabled=bool(control.IsEnabled),
                   focused=bool(getattr(control, "HasKeyboardFocus", False)), actions=tuple(actions),
                   settable=settable, native=control)


def _process_name(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return os.path.splitext(os.path.basename(buffer.value))[0]
        return ""
    finally:
        kernel32.CloseHandle(handle)
