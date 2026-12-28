"""In-memory backend for tests and dry runs. Records every primitive instead of performing it."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from PIL import Image

from ..accessibility import Element
from ..errors import Unsupported
from ..types import Capabilities, JsonValue, MouseButton, Rect, Screenshot, WindowInfo
from .base import Backend


@dataclass
class FakeBackend(Backend):
    width: int = 1280
    height: int = 800
    scale: float = 1.0
    tree: Element | None = None
    windows: list[WindowInfo] = field(default_factory=list)
    accessibility: bool = True
    # Optional hook deciding whether perform() succeeds: (element, action, value) -> bool
    perform_hook: Callable[[Element, str, JsonValue], bool] | None = None
    events: list[tuple] = field(default_factory=list)
    _cursor: tuple[float, float] = (0.0, 0.0)

    name = "fake"

    def capabilities(self) -> Capabilities:
        return Capabilities(platform="fake", accessibility=self.accessibility,
                            window_list=bool(self.windows),
                            permissions={"accessibility": True, "screen_recording": True})

    def mouse_move(self, x: float, y: float) -> None:
        self._cursor = (x, y)
        self.events.append(("move", round(x, 2), round(y, 2)))

    def mouse_button(self, button: MouseButton, down: bool, *, click_count: int = 1) -> None:
        self.events.append(("button", MouseButton(button).value, "down" if down else "up"))

    def scroll(self, dx: int, dy: int) -> None:
        self.events.append(("scroll", dx, dy))

    def cursor_position(self) -> tuple[float, float]:
        return self._cursor

    def key(self, key: str, down: bool) -> None:
        self.events.append(("key", key, "down" if down else "up"))

    def type_text(self, text: str) -> None:
        self.events.append(("type", text))

    def screen_size(self) -> tuple[float, float]:
        return (self.width, self.height)

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        r = region or Rect(0, 0, self.width, self.height)
        image = Image.new("RGB", (int(r.width * self.scale), int(r.height * self.scale)), "white")
        return Screenshot(image=image, origin=(r.x, r.y), scale=self.scale)

    def list_windows(self) -> list[WindowInfo]:
        return list(self.windows)

    def focus_window(self, window_id: str, *, keyboard: bool = True, accessibility: bool = True) -> None:
        self.events.append(("focus_window", window_id, {"keyboard": keyboard, "accessibility": accessibility}))

    def open_app(self, name: str) -> None:
        self.events.append(("open_app", name))

    def accessibility_tree(self, window_id: str | None = None, *, max_depth: int = 40,
                           max_elements: int = 3000) -> Element:
        if not self.accessibility or self.tree is None:
            raise Unsupported("fake backend has no tree")
        return _clone(self.tree)

    def perform(self, element: Element, action: str, value: JsonValue = None) -> bool:
        ok = self.perform_hook(element, action, value) if self.perform_hook else action in element.actions or (
            action == "set_value" and element.settable)
        self.events.append(("perform", element.name, action, value, ok))
        return ok


def _clone(node: Element) -> Element:
    return Element(role=node.role, name=node.name, value=node.value, bounds=node.bounds,
                   enabled=node.enabled, focused=node.focused, actions=node.actions,
                   settable=node.settable, children=[_clone(c) for c in node.children],
                   native=node.native, window_control=node.window_control)
