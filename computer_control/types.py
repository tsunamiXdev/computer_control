"""Shared value types."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any

from PIL import Image


class Mode(str, enum.Enum):
    """How input reaches applications.

    BACKGROUND: accessibility actions only (invoke, toggle, set value). No pointer or keyboard events.
    PIXEL: screenshot coordinates with real mouse and keyboard input. No accessibility actions.
    HYBRID: accessibility first, falling back to pixel input when a route fails.
    """

    BACKGROUND = "background"
    PIXEL = "pixel"
    HYBRID = "hybrid"


class MouseButton(str, enum.Enum):
    LEFT = "left"
    RIGHT = "right"
    MIDDLE = "middle"


MODIFIERS = ("shift", "ctrl", "alt", "cmd", "win", "fn")
"""Accepted modifier names. ``cmd`` maps to the Windows key on Windows and ``win`` to Command on macOS."""


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2, self.y + self.height / 2)

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height

    def overlap(self, other: "Rect") -> float:
        """Intersection area divided by the smaller rectangle's area (0..1)."""
        w = min(self.x + self.width, other.x + other.width) - max(self.x, other.x)
        h = min(self.y + self.height, other.y + other.height) - max(self.y, other.y)
        if w <= 0 or h <= 0:
            return 0.0
        smaller = min(self.width * self.height, other.width * other.height) or 1.0
        return (w * h) / smaller


@dataclass(frozen=True)
class Capabilities:
    """What a backend can do. Fixed for the backend's lifetime except ``permissions``."""

    platform: str
    pointer: bool = True
    keyboard: bool = True
    screenshot: bool = True
    accessibility: bool = False
    window_list: bool = False
    permissions: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class WindowInfo:
    window_id: str
    app_name: str
    title: str
    bounds: Rect
    pid: int | None = None
    focused: bool = False


@dataclass
class Screenshot:
    """A capture in screen coordinates.

    ``image`` is in physical pixels; ``origin`` and ``scale`` map image pixels back to the
    screen units the backend's pointer functions take: screen = origin + pixel / scale.
    """

    image: Image.Image
    origin: tuple[float, float] = (0.0, 0.0)
    scale: float = 1.0

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    def to_screen(self, x: float, y: float) -> tuple[float, float]:
        return (self.origin[0] + x / self.scale, self.origin[1] + y / self.scale)

    def to_pixels(self, x: float, y: float) -> tuple[float, float]:
        return ((x - self.origin[0]) * self.scale, (y - self.origin[1]) * self.scale)


@dataclass
class ActionResult:
    """Outcome of one action. ``route`` names the path that delivered it."""

    action: str
    ok: bool
    route: str | None = None
    detail: str = ""
    fallbacks: list[tuple[str, str]] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{self.action}: {'ok' if self.ok else 'failed'}"]
        if self.route:
            parts.append(f"via {self.route}")
        if self.fallbacks:
            parts.append("after " + ", ".join(f"{r} failed ({e})" for r, e in self.fallbacks))
        if self.detail:
            parts.append(self.detail)
        return " ".join(parts)


JsonValue = Any
