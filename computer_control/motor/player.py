"""Send a ``Timeline`` to a backend in real time.

The player waits on the kill switch between events, so Ctrl+Shift+P stops a movement within one
sample, and it releases anything it pressed if it stops early for any reason.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from ..errors import RouteFailed
from ..types import MouseButton
from .events import DOWN, KEY_DOWN, KEY_UP, MOVE, SCROLL, TEXT, UP, Timeline


class Deadline:
    """A route's time limit. The player extends it by the plan's length before starting, and
    stops when the caller cancels it after a timeout."""

    def __init__(self, timeout: float | None) -> None:
        self.end = None if timeout is None else time.monotonic() + timeout
        self.cancelled = threading.Event()

    def extend(self, seconds: float) -> None:
        if self.end is not None:
            self.end += seconds

    def remaining(self) -> float | None:
        return None if self.end is None else self.end - time.monotonic()


def play(timeline: Timeline, backend: Any, raw_backend: Any | None = None, *, kill_switch: Any = None,
         deadline: Deadline | None = None, clock=time.perf_counter) -> None:
    """Perform every event at its time. ``backend`` should be the kill-switch-guarded backend;
    ``raw_backend`` releases presses after a stop (defaults to ``backend``)."""
    raw = raw_backend or backend
    if deadline is not None:
        # the plan's own length, plus slack for OS timer granularity (about 15 ms per sleep on Windows)
        deadline.extend(timeline.duration * 1.25 + 0.25)
    pressed: list[tuple[str, Any]] = []
    t0 = clock()
    try:
        for e in timeline.events:
            delay = t0 + e.t - clock()
            if delay > 0:
                if kill_switch is not None:
                    if kill_switch.wait(delay):
                        kill_switch.check()
                elif deadline is not None:
                    if deadline.cancelled.wait(delay):
                        pass
                else:
                    time.sleep(delay)
            if deadline is not None and deadline.cancelled.is_set():
                raise RouteFailed("stopped: the route ran past its time limit")
            if e.kind == MOVE:
                backend.mouse_move(e.x, e.y)
            elif e.kind == DOWN:
                backend.mouse_button(MouseButton(e.button), True, click_count=e.click_count)
                pressed.append(("button", (MouseButton(e.button), e.click_count)))
            elif e.kind == UP:
                b = MouseButton(e.button)
                # Forget the press only once the release went out: if the emergency stop blocks the
                # release, the cleanup below still has to send it through the raw backend.
                backend.mouse_button(b, False, click_count=e.click_count)
                _forget(pressed, "button", lambda v: v[0] is b)
            elif e.kind == KEY_DOWN:
                backend.key(e.key, True)
                pressed.append(("key", e.key))
            elif e.kind == KEY_UP:
                backend.key(e.key, False)
                _forget(pressed, "key", lambda v: v == e.key)
            elif e.kind == SCROLL:
                backend.scroll(e.dx, e.dy)
            elif e.kind == TEXT:
                backend.type_text(e.text)
        if not timeline.keep_held:
            pressed.clear()
    except BaseException:
        _release(pressed, raw)
        raise
    finally:
        if timeline.keep_held:
            pressed.clear()


def _forget(pressed: list[tuple[str, Any]], kind: str, match) -> None:
    for i in range(len(pressed) - 1, -1, -1):
        if pressed[i][0] == kind and match(pressed[i][1]):
            del pressed[i]
            return


def _release(pressed: list[tuple[str, Any]], raw: Any) -> None:
    for kind, value in reversed(pressed):
        try:
            if kind == "button":
                raw.mouse_button(value[0], False, click_count=value[1])
            else:
                raw.key(value, False)
        except Exception:
            pass
    pressed.clear()
