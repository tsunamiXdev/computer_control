"""The backend seam: what a platform has to implement.

Backends implement primitives only. Convenience actions (click, drag, hotkey...), input
modes, route selection, coordinate mapping and held-input cleanup live in the Controller,
so every backend behaves the same way.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..accessibility import Element
from ..errors import Unsupported
from ..types import Capabilities, JsonValue, MouseButton, Rect, Screenshot, WindowInfo


class Backend(ABC):
    name: str = "backend"

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    # ---- pointer primitives (screen units) -------------------------------------------
    @abstractmethod
    def mouse_move(self, x: float, y: float) -> None: ...

    @abstractmethod
    def mouse_button(self, button: MouseButton, down: bool, *, click_count: int = 1) -> None:
        """Press or release at the current pointer position. ``click_count`` marks the
        second press of a double-click for platforms that need it (macOS)."""

    @abstractmethod
    def scroll(self, dx: int, dy: int) -> None:
        """Scroll at the current pointer position, in lines. Positive dy scrolls up."""

    @abstractmethod
    def cursor_position(self) -> tuple[float, float]: ...

    # ---- keyboard primitives ---------------------------------------------------------
    @abstractmethod
    def key(self, key: str, down: bool) -> None:
        """One key event. ``key`` is a neutral name: 'a', 'enter', 'shift', 'f5', 'left'..."""

    def type_text(self, text: str) -> None:
        """Type literal text. Backends override with a Unicode-aware path."""
        raise Unsupported(f"{self.name} cannot type text")

    # ---- screen ----------------------------------------------------------------------
    @abstractmethod
    def screen_size(self) -> tuple[float, float]: ...

    @abstractmethod
    def screenshot(self, region: Rect | None = None) -> Screenshot: ...

    # ---- windows and accessibility (optional) ----------------------------------------
    def list_windows(self) -> list[WindowInfo]:
        raise Unsupported(f"{self.name} cannot list windows")

    def focus_window(self, window_id: str, *, keyboard: bool = True, accessibility: bool = True) -> None:
        """Bring a window to the front. ``keyboard`` / ``accessibility`` say whether the backend may
        use keyboard input or accessibility calls to help; the Controller sets them from the action
        mode, so a backend must not use either when it is False."""
        raise Unsupported(f"{self.name} cannot focus windows")

    def open_app(self, name: str) -> None:
        raise Unsupported(f"{self.name} cannot open applications")

    def accessibility_tree(self, window_id: str | None = None, *, max_depth: int = 40,
                           max_elements: int = 3000) -> Element:
        """Tree of the given window, or the focused window when None."""
        raise Unsupported(f"{self.name} has no accessibility support")

    def perform(self, element: Element, action: str, value: JsonValue = None) -> bool:
        """Run a neutral accessibility action (see accessibility.py) on ``element``.
        Returns False when the element does not support it."""
        raise Unsupported(f"{self.name} has no accessibility support")

    def is_alive(self, element: Element) -> bool:
        """Whether the native element still exists. Default: assume yes."""
        return True

    def close(self) -> None:
        """Release native resources."""
