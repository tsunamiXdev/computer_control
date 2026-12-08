"""One observation of the screen or a window: screenshot, accessibility tree and visual elements."""

from __future__ import annotations

from dataclasses import dataclass, field

from .accessibility import Element, render_tree
from .types import Screenshot, WindowInfo


@dataclass
class Observation:
    serial: int
    screenshot: Screenshot | None
    tree: Element | None
    elements: dict[str, Element] = field(default_factory=dict)
    visual: list[Element] = field(default_factory=list)
    window: WindowInfo | None = None
    notes: list[str] = field(default_factory=list)

    def element(self, element_id: str) -> Element | None:
        return self.elements.get(element_id)

    def find(self, name: str | None = None, role: str | None = None) -> list[Element]:
        """Elements whose name contains ``name`` (case-insensitive) and whose role matches."""
        needle = (name or "").lower()
        return [e for e in self.elements.values()
                if (not needle or needle in e.name.lower()) and (role is None or e.role == role)]

    def describe(self, *, max_lines: int = 400) -> str:
        """Text for a model or a log."""
        parts: list[str] = []
        if self.window:
            parts.append(f"Window: {self.window.app_name} - {self.window.title!r} (id {self.window.window_id})")
        if self.screenshot:
            w, h = self.screenshot.size
            parts.append(f"Screenshot: {w}x{h} pixels; coordinates are pixels in this image.")
        if self.tree is not None:
            parts.append("Accessibility tree (use element ids as targets):")
            parts.append(render_tree(self.tree, max_lines=max_lines))
        else:
            parts.append("Accessibility tree: unavailable.")
        if self.visual:
            parts.append("Visually detected elements (bounds in screenshot pixels):")
            for e in self.visual:
                b = e.bounds
                where = ""
                if b is not None and self.screenshot is not None:
                    x, y = self.screenshot.to_pixels(b.x, b.y)
                    where = f" @{int(x)},{int(y)} {int(b.width * self.screenshot.scale)}x{int(b.height * self.screenshot.scale)}"
                parts.append(f"[{e.id}] {e.role} {e.name!r}{where}")
        parts.extend(self.notes)
        return "\n".join(parts)
