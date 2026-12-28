"""Platform-neutral accessibility elements and tree rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

from .types import Rect

# Neutral action names. Backends map them to platform actions
# (macOS AXPress / AXIncrement..., Windows Invoke / Toggle / ExpandCollapse / SelectionItem patterns).
PRESS = "press"
TOGGLE = "toggle"
EXPAND = "expand"
COLLAPSE = "collapse"
SELECT = "select"
FOCUS = "focus"
SET_VALUE = "set_value"
SHOW_MENU = "show_menu"


@dataclass
class Element:
    """One accessibility node.

    ``id`` is assigned by the observation and is valid only for that observation.
    ``key`` is a best-effort stable identity (role path + name) used to find the same
    control again in a later observation. ``native`` holds the backend's own handle.
    """

    role: str
    name: str = ""
    value: str | None = None
    bounds: Rect | None = None
    enabled: bool = True
    focused: bool = False
    actions: tuple[str, ...] = ()
    settable: bool = False
    children: list["Element"] = field(default_factory=list)
    native: Any = field(default=None, repr=False, compare=False)
    id: str = ""
    key: str = ""
    source: str = "accessibility"  # or "visual"
    window_control: bool = False  # the window frame's own close / minimise / zoom buttons

    @property
    def default_action(self) -> str | None:
        for action in (PRESS, TOGGLE, SELECT, EXPAND):
            if action in self.actions:
                return action
        return None

    def walk(self) -> Iterator["Element"]:
        yield self
        for child in self.children:
            yield from child.walk()


def assign_ids(root: Element, prefix: str = "e") -> dict[str, Element]:
    """Number elements in preorder and compute their stable keys. Returns id -> element."""
    index: dict[str, Element] = {}
    counter = 0

    def visit(node: Element, path: str) -> None:
        nonlocal counter
        counter += 1
        node.id = f"{prefix}{counter}"
        node.key = f"{path}/{node.role}:{node.name}"
        index[node.id] = node
        seen: dict[str, int] = {}
        for child in node.children:
            label = f"{child.role}:{child.name}"
            seen[label] = seen.get(label, 0) + 1
            visit(child, f"{node.key}#{seen[label]}")

    visit(root, "")
    return index


def render_tree(root: Element, *, max_lines: int = 400, include_bounds: bool = False) -> str:
    """Indented text for a model: ``[e12] button "OK" (press) value=... disabled``.

    Elements with no name, value or action are collapsed into their children to save tokens.
    """
    lines: list[str] = []

    def describe(node: Element) -> str:
        bits = [f"[{node.id}] {node.role}"]
        if node.name:
            bits.append(repr(node.name))
        if node.value not in (None, ""):
            bits.append(f"value={node.value!r}")
        if node.actions:
            bits.append("(" + ", ".join(node.actions) + ")")
        if node.settable:
            bits.append("settable")
        if not node.enabled:
            bits.append("disabled")
        if node.focused:
            bits.append("focused")
        if include_bounds and node.bounds:
            b = node.bounds
            bits.append(f"@{int(b.x)},{int(b.y)} {int(b.width)}x{int(b.height)}")
        return " ".join(bits)

    def visit(node: Element, depth: int) -> None:
        if len(lines) >= max_lines:
            return
        interesting = bool(node.name or node.value or node.actions or node.settable) or depth == 0
        if interesting:
            lines.append("  " * depth + describe(node))
            depth += 1
        for child in node.children:
            visit(child, depth)

    visit(root, 0)
    if len(lines) >= max_lines:
        lines.append(f"... truncated at {max_lines} lines")
    return "\n".join(lines)


def actionable_count(root: Element) -> int:
    """How many controls a model could pick from the tree text alone.

    Skips what says nothing about the window's content: controls with no name or value (unless
    text can be set), elements that only offer a context menu or focus, and the title bar's buttons.
    """
    def count(node: Element) -> int:
        if node.window_control or node.role == "titlebar":
            return 0
        operable = any(a not in (SHOW_MENU, FOCUS) for a in node.actions)
        own = node.settable or (operable and bool(node.name or node.value))
        return int(own) + sum(count(child) for child in node.children)
    return count(root)
