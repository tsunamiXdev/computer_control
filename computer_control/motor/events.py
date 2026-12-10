"""Timed input events, timelines and the event-ordering validator.

Every motor plan is a ``Timeline``: a list of ``Event`` objects with times in seconds from the
start of the plan. The validator checks that a timeline is a sequence a person with one mouse and
one keyboard could produce, given what is already held down when it starts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Iterable

from ..errors import EventOrderError
from ..types import MouseButton

MOVE, DOWN, UP, KEY_DOWN, KEY_UP, SCROLL, TEXT = "move", "down", "up", "key_down", "key_up", "scroll", "text"
KINDS = (MOVE, DOWN, UP, KEY_DOWN, KEY_UP, SCROLL, TEXT)


@dataclass(frozen=True)
class Event:
    t: float                      # seconds from the start of the timeline
    kind: str                     # one of KINDS
    x: float = 0.0                # MOVE
    y: float = 0.0
    button: MouseButton | None = None   # DOWN / UP
    click_count: int = 1
    key: str | None = None        # KEY_DOWN / KEY_UP
    text: str | None = None       # TEXT (literal text through the backend's Unicode path)
    dx: int = 0                   # SCROLL, in wheel notches
    dy: int = 0


@dataclass
class Timeline:
    events: list[Event] = field(default_factory=list)
    drag: bool = False            # the pointer may move while a button is down
    keep_held: bool = False       # presses may stay down at the end (mouse_down / key_down)

    @property
    def duration(self) -> float:
        return self.events[-1].t if self.events else 0.0

    def delayed(self, seconds: float) -> "Timeline":
        """The same timeline starting ``seconds`` later (a pause before the first event)."""
        if seconds <= 0:
            return self
        return Timeline([replace(e, t=e.t + seconds) for e in self.events], self.drag, self.keep_held)

    def then(self, other: "Timeline", gap: float = 0.0) -> "Timeline":
        """This timeline followed by ``other``, ``gap`` seconds after this one ends."""
        start = self.duration + gap if self.events else gap
        return Timeline(self.events + [replace(e, t=e.t + start) for e in other.events],
                        self.drag or other.drag, self.keep_held or other.keep_held)

    def moves(self) -> list[tuple[float, float, float]]:
        """(t, x, y) of every pointer move."""
        return [(e.t, e.x, e.y) for e in self.events if e.kind == MOVE]


def validate(timeline: Timeline, *, start: tuple[float, float] | None = None,
             held_buttons: Iterable[MouseButton] = (), held_keys: Iterable[str] = (),
             double_click_time: float = 0.5, slop: float = 4.0) -> None:
    """Raise ``EventOrderError`` unless the timeline is a valid input sequence.

    Rules: times never go backwards; a button or key is pressed only when up and released only
    when down; outside a drag the pointer does not move or scroll while a button is down; the
    n-th press of a multi-click comes within ``double_click_time`` of the previous release and
    within ``slop`` pixels of the first press; and, unless ``keep_held``, everything pressed by
    the timeline is released by its end (anything already held stays held).
    """
    buttons = {MouseButton(b) for b in held_buttons}
    keys = set(held_keys)
    initial_buttons, initial_keys = set(buttons), set(keys)
    pos = start
    last_t = 0.0
    last_up: dict[MouseButton, tuple[float, tuple[float, float] | None]] = {}
    first_press: dict[MouseButton, tuple[float, float] | None] = {}

    def fail(i: int, msg: str) -> None:
        raise EventOrderError(f"event {i} ({timeline.events[i].kind}): {msg}")

    for i, e in enumerate(timeline.events):
        if e.kind not in KINDS:
            fail(i, f"unknown kind {e.kind!r}")
        if not math.isfinite(e.t) or e.t < last_t - 1e-9:
            fail(i, f"time {e.t} goes backwards (previous {last_t})")
        last_t = e.t
        if e.kind == MOVE:
            if not (math.isfinite(e.x) and math.isfinite(e.y)):
                fail(i, "non-finite position")
            if buttons - initial_buttons and not timeline.drag:
                fail(i, "pointer moved while a button is down outside a drag")
            pos = (e.x, e.y)
        elif e.kind == DOWN:
            b = MouseButton(e.button)
            if b in buttons:
                fail(i, f"{b.value} pressed while already down")
            if e.click_count > 1:
                prev = last_up.get(b)
                if prev is None:
                    fail(i, f"click {e.click_count} without an earlier click")
                if e.t - prev[0] > double_click_time:
                    fail(i, f"multi-click gap {e.t - prev[0]:.3f}s exceeds {double_click_time}s")
                anchor = first_press.get(b)
                if anchor is not None and pos is not None and math.dist(anchor, pos) > slop:
                    fail(i, "multi-click moved beyond the double-click slop")
            else:
                first_press[b] = pos
            buttons.add(b)
        elif e.kind == UP:
            b = MouseButton(e.button)
            if b not in buttons:
                fail(i, f"{b.value} released while not down")
            buttons.discard(b)
            last_up[b] = (e.t, pos)
        elif e.kind == KEY_DOWN:
            if e.key in keys:
                fail(i, f"{e.key!r} pressed while already down")
            keys.add(e.key)
        elif e.kind == KEY_UP:
            if e.key not in keys:
                fail(i, f"{e.key!r} released while not down")
            keys.discard(e.key)
        elif e.kind == SCROLL:
            if buttons - initial_buttons and not timeline.drag:
                fail(i, "scrolled while a button is down outside a drag")
            if not (e.dx or e.dy):
                fail(i, "empty scroll")
    if not timeline.keep_held:
        left = sorted(b.value for b in buttons - initial_buttons) + sorted(keys - initial_keys)
        if left:
            raise EventOrderError(f"timeline ends with {left} still held")
