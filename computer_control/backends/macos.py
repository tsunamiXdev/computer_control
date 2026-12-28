"""macOS backend.

* Pointer and keyboard: Quartz ``CGEvent`` posted to the HID event tap (real system input).
  Screen units are points; screenshots are physical pixels, so ``Screenshot.scale`` is 2 on Retina.
* Screenshots: ``mss``.
* Accessibility: the AX API (``AXUIElement``) through pyobjc. AXPress, AXShowMenu and
  settable AXValue act on controls without the pointer, which is what background mode uses.

Needs the Accessibility permission (input and AX) and Screen Recording (screenshots) for the
app that runs Python (Terminal, iTerm, VS Code...). ``MacOSBackend.permissions()`` reports them and
``request_permissions()`` opens the system prompts.

Status: written against the Quartz and AX APIs, not yet run on a Mac.
"""

from __future__ import annotations

import subprocess
import sys
import time
from typing import Any

from PIL import Image

from .. import accessibility as ax
from ..accessibility import Element
from ..errors import PermissionMissing, Unsupported
from ..types import Capabilities, JsonValue, MouseButton, Rect, Screenshot, WindowInfo
from .base import Backend

if sys.platform != "darwin":  # pragma: no cover - import guard
    raise ImportError("the macos backend only runs on macOS")

import Quartz  # noqa: E402  (pyobjc-framework-Quartz)
import ApplicationServices as AS  # noqa: E402  (pyobjc-framework-ApplicationServices)

KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
    "p": 35, "enter": 36, "return": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
    "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50, "backspace": 51, "delete": 51,
    "esc": 53, "escape": 53, "cmd": 55, "command": 55, "win": 55, "shift": 56, "capslock": 57,
    "alt": 58, "option": 58, "ctrl": 59, "control": 59, "fn": 63, "volumeup": 72, "volumedown": 73,
    "volumemute": 74, "home": 115, "pageup": 116, "forwarddelete": 117, "end": 119, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101,
    "f10": 109, "f11": 103, "f12": 111,
}
MODIFIER_FLAGS = {
    "shift": Quartz.kCGEventFlagMaskShift, "ctrl": Quartz.kCGEventFlagMaskControl,
    "control": Quartz.kCGEventFlagMaskControl, "alt": Quartz.kCGEventFlagMaskAlternate,
    "option": Quartz.kCGEventFlagMaskAlternate, "cmd": Quartz.kCGEventFlagMaskCommand,
    "command": Quartz.kCGEventFlagMaskCommand, "win": Quartz.kCGEventFlagMaskCommand,
    "fn": Quartz.kCGEventFlagMaskSecondaryFn,
}
BUTTON_EVENTS = {
    MouseButton.LEFT: (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp,
                       Quartz.kCGEventLeftMouseDragged, Quartz.kCGMouseButtonLeft),
    MouseButton.RIGHT: (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp,
                        Quartz.kCGEventRightMouseDragged, Quartz.kCGMouseButtonRight),
    MouseButton.MIDDLE: (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp,
                         Quartz.kCGEventOtherMouseDragged, Quartz.kCGMouseButtonCenter),
}
ROLE_FROM_AX = {
    "AXButton": "button", "AXCheckBox": "checkbox", "AXRadioButton": "radio", "AXTextField": "text_field",
    "AXTextArea": "text_area", "AXSearchField": "text_field", "AXStaticText": "text",
    "AXPopUpButton": "combobox", "AXComboBox": "combobox", "AXMenu": "menu", "AXMenuBar": "menu_bar",
    "AXMenuBarItem": "menu_item", "AXMenuItem": "menu_item", "AXSlider": "slider", "AXLink": "link",
    "AXTabGroup": "tab_list", "AXRow": "row", "AXCell": "cell", "AXTable": "table", "AXOutline": "tree",
    "AXList": "list", "AXWindow": "window", "AXSheet": "dialog", "AXGroup": "group",
    "AXScrollArea": "scroll_area", "AXToolbar": "toolbar", "AXImage": "image", "AXSwitch": "switch",
    "AXDisclosureTriangle": "disclosure", "AXWebArea": "document", "AXApplication": "application",
}


def _ax_get(element: Any, attribute: str) -> Any:
    err, value = AS.AXUIElementCopyAttributeValue(element, attribute, None)
    return value if err == 0 else None


class MacOSBackend(Backend):
    name = "macos"

    def __init__(self) -> None:
        import mss
        self._mss = mss.mss()
        self._flags = 0
        self._buttons_down: set[MouseButton] = set()

    # ---------------------------------------------------------------- permissions
    @staticmethod
    def permissions() -> dict[str, bool]:
        trusted = bool(AS.AXIsProcessTrusted())
        try:
            screen = bool(Quartz.CGPreflightScreenCaptureAccess())
        except AttributeError:  # older macOS
            screen = True
        return {"accessibility": trusted, "screen_recording": screen}

    @staticmethod
    def request_permissions() -> dict[str, bool]:
        """Show the system prompts for Accessibility and Screen Recording."""
        AS.AXIsProcessTrustedWithOptions({AS.kAXTrustedCheckOptionPrompt: True})
        try:
            Quartz.CGRequestScreenCaptureAccess()
        except AttributeError:
            pass
        return MacOSBackend.permissions()

    def _require(self, permission: str) -> None:
        if not self.permissions().get(permission, False):
            label = {"accessibility": "Accessibility", "screen_recording": "Screen Recording"}[permission]
            raise PermissionMissing(f"grant {label} to the app running Python in System Settings > "
                                    f"Privacy & Security > {label}, then restart it")

    def capabilities(self) -> Capabilities:
        return Capabilities(platform="macos", accessibility=True, window_list=True,
                            permissions=self.permissions())

    # ---------------------------------------------------------------- pointer
    def _post(self, event: Any) -> None:
        if self._flags:
            Quartz.CGEventSetFlags(event, self._flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def mouse_move(self, x: float, y: float) -> None:
        self._require("accessibility")
        dragging = next(iter(self._buttons_down), None)
        if dragging is not None:
            _, _, drag_type, cg_button = BUTTON_EVENTS[dragging]
            event = Quartz.CGEventCreateMouseEvent(None, drag_type, (x, y), cg_button)
        else:
            event = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft)
            # Move the real cursor explicitly, then post the event so apps see the hover.
            Quartz.CGWarpMouseCursorPosition((x, y))
            Quartz.CGAssociateMouseAndMouseCursorPosition(True)
        self._post(event)

    def mouse_button(self, button: MouseButton, down: bool, *, click_count: int = 1) -> None:
        self._require("accessibility")
        button = MouseButton(button)
        down_type, up_type, _, cg_button = BUTTON_EVENTS[button]
        event = Quartz.CGEventCreateMouseEvent(None, down_type if down else up_type, self.cursor_position(), cg_button)
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, click_count)
        self._post(event)
        (self._buttons_down.add if down else self._buttons_down.discard)(button)

    def scroll(self, dx: int, dy: int) -> None:
        self._require("accessibility")
        event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, int(dy), int(dx))
        self._post(event)

    def cursor_position(self) -> tuple[float, float]:
        location = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return (float(location.x), float(location.y))

    # ---------------------------------------------------------------- keyboard
    def key(self, key: str, down: bool) -> None:
        self._require("accessibility")
        name = key.lower()
        if name in MODIFIER_FLAGS:
            flag = MODIFIER_FLAGS[name]
            self._flags = (self._flags | flag) if down else (self._flags & ~flag)
        code = KEYCODES.get(name)
        if code is None:
            if len(key) == 1:
                event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                Quartz.CGEventKeyboardSetUnicodeString(event, len(key.encode("utf-16-le")) // 2, key)
                self._post(event)
                return
            raise Unsupported(f"unknown key {key!r}")
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        if name in MODIFIER_FLAGS:
            Quartz.CGEventSetType(event, Quartz.kCGEventFlagsChanged)
        self._post(event)

    def type_text(self, text: str, *, interval: float = 0.004) -> None:
        self._require("accessibility")
        for ch in text:
            if ch == "\n":
                self.key("enter", True), self.key("enter", False)
            elif ch == "\t":
                self.key("tab", True), self.key("tab", False)
            else:
                units = len(ch.encode("utf-16-le")) // 2
                for down in (True, False):
                    event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                    Quartz.CGEventKeyboardSetUnicodeString(event, units, ch)
                    self._post(event)
            if interval:
                time.sleep(interval)

    # ---------------------------------------------------------------- screen
    def screen_size(self) -> tuple[float, float]:
        bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        return (float(bounds.size.width), float(bounds.size.height))

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        self._require("screen_recording")
        if region is None:
            w, h = self.screen_size()
            region = Rect(0, 0, w, h)
        area = {"left": int(region.x), "top": int(region.y), "width": max(1, int(region.width)),
                "height": max(1, int(region.height))}
        raw = self._mss.grab(area)
        image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        scale = raw.size[0] / area["width"]
        return Screenshot(image=image, origin=(float(area["left"]), float(area["top"])), scale=scale)

    # ---------------------------------------------------------------- windows and apps
    def list_windows(self) -> list[WindowInfo]:
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        infos = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
        front_pid = _frontmost_pid()
        out: list[WindowInfo] = []
        seen_front = False
        for info in infos:  # front-to-back order
            if info.get("kCGWindowLayer", 0) != 0:
                continue
            b = info.get("kCGWindowBounds", {})
            pid = int(info.get("kCGWindowOwnerPID", 0))
            focused = pid == front_pid and not seen_front
            seen_front = seen_front or focused
            out.append(WindowInfo(window_id=str(info.get("kCGWindowNumber")), app_name=info.get("kCGWindowOwnerName", ""),
                                  title=info.get("kCGWindowName", "") or "",
                                  bounds=Rect(b.get("X", 0), b.get("Y", 0), b.get("Width", 0), b.get("Height", 0)),
                                  pid=pid, focused=focused))
        return out

    def _window_info(self, window_id: str) -> WindowInfo:
        for w in self.list_windows():
            if w.window_id == window_id:
                return w
        raise Unsupported(f"window {window_id} is not on screen")

    def focus_window(self, window_id: str, *, keyboard: bool = True, accessibility: bool = True) -> None:
        from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication
        info = self._window_info(window_id)
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(info.pid)
        if app is None:
            raise Unsupported(f"no running app for window {window_id}")
        app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        if not accessibility:  # pixel action mode: no AX calls, the app activation has to do
            return
        ax_window = self._ax_window(info)
        if ax_window is not None:
            AS.AXUIElementPerformAction(ax_window, "AXRaise")

    def open_app(self, name: str) -> None:
        subprocess.run(["open", "-a", name], check=True)

    # ---------------------------------------------------------------- accessibility
    def _ax_window(self, info: WindowInfo) -> Any:
        app = AS.AXUIElementCreateApplication(info.pid)
        windows = _ax_get(app, "AXWindows") or []
        for w in windows:
            title = _ax_get(w, "AXTitle") or ""
            frame = _frame(w)
            if title == info.title and frame is not None and abs(frame.x - info.bounds.x) < 2 and abs(frame.y - info.bounds.y) < 2:
                return w
        for w in windows:
            if (_ax_get(w, "AXTitle") or "") == info.title:
                return w
        return windows[0] if windows else None

    def accessibility_tree(self, window_id: str | None = None, *, max_depth: int = 40,
                           max_elements: int = 3000) -> Element:
        self._require("accessibility")
        if window_id is not None:
            root = self._ax_window(self._window_info(window_id))
        else:
            app = AS.AXUIElementCreateApplication(_frontmost_pid())
            root = _ax_get(app, "AXFocusedWindow") or app
        if root is None:
            raise Unsupported("no accessibility element for the window")
        count = 0

        def build(native: Any, depth: int) -> Element:
            nonlocal count
            count += 1
            node = _ax_element(native)
            if depth < max_depth and count < max_elements:
                for child in _ax_get(native, "AXChildren") or []:
                    if count >= max_elements:
                        break
                    node.children.append(build(child, depth + 1))
            return node

        return build(root, 0)

    def perform(self, element: Element, action: str, value: JsonValue = None) -> bool:
        self._require("accessibility")
        native = element.native
        if native is None:
            return False
        ax_actions = _ax_actions(native)
        if action in (ax.PRESS, ax.TOGGLE) and "AXPress" in ax_actions:
            return AS.AXUIElementPerformAction(native, "AXPress") == 0
        if action == ax.SHOW_MENU and "AXShowMenu" in ax_actions:
            return AS.AXUIElementPerformAction(native, "AXShowMenu") == 0
        if action == ax.SELECT and "AXPick" in ax_actions:
            return AS.AXUIElementPerformAction(native, "AXPick") == 0
        if action in (ax.EXPAND, ax.COLLAPSE):
            return AS.AXUIElementSetAttributeValue(native, "AXDisclosing", action == ax.EXPAND) == 0
        if action == ax.SET_VALUE:
            return AS.AXUIElementSetAttributeValue(native, "AXValue", value) == 0
        if action == ax.FOCUS:
            return AS.AXUIElementSetAttributeValue(native, "AXFocused", True) == 0
        return False

    def close(self) -> None:
        for button in list(self._buttons_down):
            self.mouse_button(button, False)
        self._mss.close()


def _frontmost_pid() -> int:
    from AppKit import NSWorkspace
    return int(NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier())


def _frame(native: Any) -> Rect | None:
    position, size = _ax_get(native, "AXPosition"), _ax_get(native, "AXSize")
    if position is None or size is None:
        return None
    ok1, point = AS.AXValueGetValue(position, AS.kAXValueCGPointType, None)
    ok2, extent = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
    if not (ok1 and ok2) or extent.width <= 0 or extent.height <= 0:
        return None
    return Rect(point.x, point.y, extent.width, extent.height)


def _ax_actions(native: Any) -> list[str]:
    err, names = AS.AXUIElementCopyActionNames(native, None)
    return list(names or []) if err == 0 else []


_WINDOW_CONTROLS = {"AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton"}


def _ax_element(native: Any) -> Element:
    role_raw = _ax_get(native, "AXRole") or "AXUnknown"
    subrole = _ax_get(native, "AXSubrole") or ""
    role = ROLE_FROM_AX.get(subrole if subrole == "AXSwitch" else role_raw, role_raw.removeprefix("AX").lower())
    name = (_ax_get(native, "AXTitle") or _ax_get(native, "AXDescription") or _ax_get(native, "AXLabel") or "")
    raw_value = _ax_get(native, "AXValue")
    value = None if raw_value is None else str(raw_value)
    if not name and role == "text" and value:
        name, value = value, None
    names = _ax_actions(native)
    actions: list[str] = []
    if "AXPress" in names:
        actions.append(ax.TOGGLE if role in ("checkbox", "switch") else ax.PRESS)
    if "AXShowMenu" in names:
        actions.append(ax.SHOW_MENU)
    if "AXPick" in names:
        actions.append(ax.SELECT)
    err, settable = AS.AXUIElementIsAttributeSettable(native, "AXValue", None)
    return Element(role=role, name=str(name), value=value, bounds=_frame(native),
                   enabled=_ax_get(native, "AXEnabled") is not False,
                   focused=bool(_ax_get(native, "AXFocused")), actions=tuple(actions),
                   settable=bool(err == 0 and settable), native=native,
                   window_control=subrole in _WINDOW_CONTROLS)
