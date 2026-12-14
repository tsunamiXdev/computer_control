"""AT-SPI accessibility for the Linux backend (X11 and Wayland).

Uses the ``Atspi`` GObject-introspection bindings (``gi.repository.Atspi``). They come from the
distribution, not from pip: on Debian/Ubuntu ``sudo apt install python3-gi gir1.2-atspi-2.0``,
then create the virtualenv with ``--system-site-packages`` (or ``pip install PyGObject`` with the
GObject-introspection headers installed).

Apps must expose an accessibility tree: GTK and LibreOffice do by default when the AT-SPI bus is
running (every GNOME/KDE desktop starts it); Qt apps need ``QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1``
or the desktop's accessibility switch; Chromium/Electron apps need
``--force-renderer-accessibility``.

On Wayland, element bounds are often relative to the window, not the screen (the protocol hides
window positions), so pixel actions on AT-SPI elements are only reliable on X11.
"""

from __future__ import annotations

import threading
import warnings
from typing import Any, Iterator

from .. import accessibility as ax
from ..accessibility import Element
from ..errors import Unsupported
from ..types import JsonValue, Rect, WindowInfo

ROLE_FROM_ATSPI = {
    "push button": "button", "button": "button", "toggle button": "toggle", "check box": "checkbox",
    "radio button": "radio", "combo box": "combobox", "entry": "text_field", "password text": "text_field",
    "spin button": "text_field", "label": "text", "static": "text", "link": "link", "list": "list",
    "list box": "list", "list item": "list_item", "menu": "menu", "menu bar": "menu_bar",
    "menu item": "menu_item", "check menu item": "menu_item", "radio menu item": "menu_item",
    "tear off menu item": "menu_item", "slider": "slider", "page tab list": "tab_list", "page tab": "tab",
    "tree": "tree", "tree table": "tree", "tree item": "tree_item", "table": "table", "table cell": "cell",
    "table row": "row", "frame": "window", "window": "window", "dialog": "dialog", "alert": "dialog",
    "file chooser": "dialog", "panel": "group", "filler": "group", "section": "group", "grouping": "group",
    "scroll pane": "scroll_area", "viewport": "scroll_area", "tool bar": "toolbar", "image": "image",
    "icon": "image", "document text": "document", "document web": "document", "document frame": "document",
    "document spreadsheet": "document", "document presentation": "document", "application": "application",
    "status bar": "text", "heading": "text", "paragraph": "text", "switch": "switch",
}
PRESS_NAMES = ("click", "press", "activate", "jump", "open")
TOGGLE_ROLES = ("checkbox", "toggle", "switch", "radio")
_init_lock = threading.Lock()
_Atspi: Any = None


def load() -> Any:
    """Import and initialise Atspi once. Raises Unsupported when it is missing."""
    global _Atspi
    with _init_lock:
        if _Atspi is None:
            try:
                import gi
                gi.require_version("Atspi", "2.0")
                from gi.repository import Atspi
            except (ImportError, ValueError) as exc:
                raise Unsupported("AT-SPI bindings missing: sudo apt install python3-gi gir1.2-atspi-2.0 "
                                  "(and a venv made with --system-site-packages)") from exc
            if Atspi.init() not in (0, 1):  # 1 = already initialised
                raise Unsupported("could not connect to the AT-SPI accessibility bus")
            _Atspi = Atspi
        return _Atspi


def available() -> bool:
    try:
        load()
        return True
    except Unsupported:
        return False


class AtspiTree:
    def __init__(self) -> None:
        self.Atspi = load()

    # ---------------------------------------------------------------- discovery
    def applications(self) -> Iterator[Any]:
        desktop = self.Atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            app = _safe(lambda: desktop.get_child_at_index(i))
            if app is not None:
                yield app

    def frames(self) -> Iterator[tuple[Any, Any]]:
        """(application, top-level window) pairs."""
        for app in self.applications():
            count = _safe(app.get_child_count) or 0
            for i in range(count):
                frame = _safe(lambda: app.get_child_at_index(i))
                if frame is not None:
                    yield app, frame

    def _states(self, acc: Any) -> Any:
        return _safe(acc.get_state_set)

    def _has(self, states: Any, name: str) -> bool:
        return bool(states is not None and states.contains(getattr(self.Atspi.StateType, name)))

    def list_windows(self) -> list[WindowInfo]:
        out = []
        for index, (app, frame) in enumerate(self.frames()):
            states = self._states(frame)
            if not self._has(states, "SHOWING") and not self._has(states, "VISIBLE"):
                continue
            pid = _safe(app.get_process_id)
            out.append(WindowInfo(window_id=f"atspi:{pid}:{index}", app_name=_safe(app.get_name) or "",
                                  title=_safe(frame.get_name) or "", bounds=self.bounds(frame) or Rect(0, 0, 0, 0),
                                  pid=pid, focused=self._has(states, "ACTIVE")))
        return out

    def find_frame(self, window_id: str | None = None, info: WindowInfo | None = None) -> Any:
        """The AT-SPI frame for an ``atspi:`` id, an X11 window's info, or the active window."""
        if window_id and window_id.startswith("atspi:"):
            wanted = int(window_id.rsplit(":", 1)[1])
            for index, (_, frame) in enumerate(self.frames()):
                if index == wanted:
                    return frame
            raise Unsupported(f"window {window_id} is gone")
        candidates = list(self.frames())
        if info is not None:
            same_app = [(a, f) for a, f in candidates if info.pid and _safe(a.get_process_id) == info.pid]
            for _, frame in same_app:
                if (_safe(frame.get_name) or "") == info.title:
                    return frame
            if same_app:
                return same_app[0][1]
            for _, frame in candidates:
                if info.title and (_safe(frame.get_name) or "") == info.title:
                    return frame
            raise Unsupported(f"{info.app_name or 'the window'} exposes no AT-SPI tree; see the README's "
                              "Linux section for enabling accessibility in Qt and Chromium apps")
        for _, frame in candidates:
            if self._has(self._states(frame), "ACTIVE"):
                return frame
        raise Unsupported("no active window in the AT-SPI tree")

    # ---------------------------------------------------------------- tree
    def bounds(self, acc: Any) -> Rect | None:
        if "Component" not in _interfaces(acc):
            return None
        rect = _safe(lambda: self.Atspi.Component.get_extents(acc, self.Atspi.CoordType.SCREEN))
        if rect is None or rect.width <= 0 or rect.height <= 0:
            return None
        return Rect(float(rect.x), float(rect.y), float(rect.width), float(rect.height))

    def tree(self, root: Any, *, max_depth: int, max_elements: int) -> Element:
        count = 0

        def build(acc: Any, depth: int) -> Element:
            nonlocal count
            count += 1
            node = self.element(acc)
            if depth < max_depth and count < max_elements:
                for i in range(_safe(acc.get_child_count) or 0):
                    if count >= max_elements:
                        break
                    child = _safe(lambda: acc.get_child_at_index(i))
                    if child is not None:
                        node.children.append(build(child, depth + 1))
            return node

        return build(root, 0)

    def element(self, acc: Any) -> Element:
        A = self.Atspi
        states = self._states(acc)
        interfaces = _interfaces(acc)
        raw_role = _safe(acc.get_role_name) or "unknown"
        role = ROLE_FROM_ATSPI.get(raw_role, raw_role.replace(" ", "_"))
        if raw_role in ("text", "entry", "password text"):
            if self._has(states, "EDITABLE"):
                role = "text_area" if self._has(states, "MULTI_LINE") else "text_field"
            else:
                role = "text"
        name = _safe(acc.get_name) or ""
        value: str | None = None
        if "Text" in interfaces and role not in ("button", "toggle", "checkbox", "radio", "menu_item", "tab", "window"):
            length = _safe(lambda: A.Text.get_character_count(acc)) or 0
            value = (_safe(lambda: A.Text.get_text(acc, 0, min(length, 4000))) if length else "")
        has_value = "Value" in interfaces
        if has_value and value is None:
            current = _safe(lambda: A.Value.get_current_value(acc))
            value = None if current is None else f"{current:g}"
        if role in TOGGLE_ROLES or self._has(states, "CHECKABLE"):
            if self._has(states, "CHECKED") or self._has(states, "PRESSED"):
                value = "on"
            elif self._has(states, "INDETERMINATE"):
                value = "mixed"
            elif role in TOGGLE_ROLES:
                value = "off"
        if role == "text" and not name and value:
            name, value = value, None

        actions: list[str] = []
        names = self._action_names(acc)
        if any(n in PRESS_NAMES for n in names) or "toggle" in names:
            actions.append(ax.TOGGLE if role in TOGGLE_ROLES else ax.PRESS)
        if self._has(states, "EXPANDABLE") or any(n in ("expand or contract", "expand or collapse") for n in names):
            actions += [ax.EXPAND, ax.COLLAPSE]
        if self._has(states, "SELECTABLE"):
            actions.append(ax.SELECT)
        if any(n in ("showmenu", "show menu", "menu") for n in names):
            actions.append(ax.SHOW_MENU)
        settable = ("EditableText" in interfaces and self._has(states, "EDITABLE")) or \
            (has_value and role in ("slider", "text_field"))
        enabled = states is None or self._has(states, "ENABLED") or self._has(states, "SENSITIVE")
        return Element(role=role, name=str(name), value=value, bounds=self.bounds(acc), enabled=enabled,
                       focused=self._has(states, "FOCUSED"), actions=tuple(dict.fromkeys(actions)),
                       settable=bool(settable), native=acc)

    def _action_names(self, acc: Any) -> list[str]:
        if "Action" not in _interfaces(acc):
            return []
        Action = self.Atspi.Action
        with warnings.catch_warnings():  # get_action_name is deprecated but its replacement isn't bound
            warnings.simplefilter("ignore", DeprecationWarning)
            return [(_safe(lambda: Action.get_action_name(acc, i)) or "").lower()
                    for i in range(_safe(lambda: Action.get_n_actions(acc)) or 0)]

    # ---------------------------------------------------------------- actions
    def _do(self, acc: Any, wanted: tuple[str, ...]) -> bool:
        for i, name in enumerate(self._action_names(acc)):
            if name in wanted:
                return bool(_call(lambda: self.Atspi.Action.do_action(acc, i)))
        return False

    def perform(self, element: Element, action: str, value: JsonValue = None) -> bool:
        acc = element.native
        if acc is None:
            return False
        if action in (ax.PRESS, ax.TOGGLE):
            return self._do(acc, PRESS_NAMES + ("toggle",))
        if action in (ax.EXPAND, ax.COLLAPSE):
            expanded = self._has(self._states(acc), "EXPANDED")
            if expanded == (action == ax.EXPAND):
                return True
            return self._do(acc, ("expand or contract", "expand or collapse", action) + PRESS_NAMES)
        if action == ax.SHOW_MENU:
            return self._do(acc, ("showmenu", "show menu", "menu"))
        if action == ax.SELECT:
            parent = _safe(acc.get_parent)
            index = _safe(acc.get_index_in_parent)
            if parent is not None and "Selection" in _interfaces(parent) and index is not None and index >= 0:
                return bool(_call(lambda: self.Atspi.Selection.select_child(parent, index)))
            return self._do(acc, PRESS_NAMES)
        if action == ax.SET_VALUE:
            interfaces = _interfaces(acc)
            if "EditableText" in interfaces and self._has(self._states(acc), "EDITABLE"):
                return bool(_call(lambda: self.Atspi.EditableText.set_text_contents(acc, str(value))))
            if "Value" in interfaces:
                return bool(_call(lambda: self.Atspi.Value.set_current_value(acc, float(value))))
            return False
        if action == ax.FOCUS:
            return "Component" in _interfaces(acc) and bool(_call(lambda: self.Atspi.Component.grab_focus(acc)))
        return False

    def is_alive(self, element: Element) -> bool:
        acc = element.native
        if acc is None:
            return False
        states = self._states(acc)
        return states is not None and not self._has(states, "DEFUNCT") and _safe(acc.get_role) is not None


def _interfaces(acc: Any) -> list[str]:
    return _safe(acc.get_interfaces) or []


def _safe(fn: Any) -> Any:
    """Call an AT-SPI getter; apps that vanish or don't implement an interface raise GLib errors."""
    try:
        return fn()
    except Exception:
        return None


def _call(fn: Any) -> Any:
    try:
        return fn()
    except Exception as exc:
        raise Unsupported(f"AT-SPI call failed: {exc}") from exc
