"""Input recordings: a timestamped list of the primitive events sent to a backend.

Two sources produce the same ``Record`` list:

* ``RecordingBackend`` wraps any backend and logs every input primitive with the time it was
  actually sent (what the OS received, including timer jitter);
* ``from_timeline`` converts a planned motor ``Timeline`` (for example
  ``Controller.last_timeline``) without running it.

Recordings save to and load from JSON Lines.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

MOVE, DOWN, UP, KEY_DOWN, KEY_UP, SCROLL, TEXT = "move", "down", "up", "key_down", "key_up", "scroll", "text"


@dataclass(frozen=True)
class Record:
    t: float                    # seconds from the start of the recording
    kind: str                   # move | down | up | key_down | key_up | scroll | text
    x: float | None = None      # pointer position (for move, and for presses / scrolls where known)
    y: float | None = None
    button: str | None = None
    click_count: int = 1
    key: str | None = None
    text: str | None = None
    dx: int = 0
    dy: int = 0

    def to_json(self) -> str:
        defaults = {"click_count": 1, "dx": 0, "dy": 0}
        return json.dumps({k: v for k, v in asdict(self).items()
                           if v is not None and not (k in defaults and v == defaults[k])})


def save(records: Iterable[Record], path: str | Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(r.to_json() + "\n")


def load(path: str | Path) -> list[Record]:
    with open(path, encoding="utf-8") as f:
        return [Record(**json.loads(line)) for line in f if line.strip()]


def from_timeline(timeline: Any, start: tuple[float, float] | None = None) -> list[Record]:
    """Records for a motor ``Timeline`` (duck-typed: ``.events`` with t, kind, x, y, ...).
    ``start`` is the pointer position before the first event, if known."""
    out: list[Record] = []
    pos = start
    if start is not None:
        out.append(Record(0.0, MOVE, start[0], start[1]))
    for e in timeline.events:
        kind = e.kind
        if kind == MOVE:
            pos = (e.x, e.y)
            out.append(Record(e.t, MOVE, e.x, e.y))
        elif kind in (DOWN, UP):
            button = getattr(e.button, "value", e.button)
            out.append(Record(e.t, kind, *(pos or (None, None)), button=button, click_count=e.click_count))
        elif kind in (KEY_DOWN, KEY_UP):
            out.append(Record(e.t, kind, key=e.key))
        elif kind == SCROLL:
            out.append(Record(e.t, SCROLL, *(pos or (None, None)), dx=e.dx, dy=e.dy))
        elif kind == TEXT:
            out.append(Record(e.t, TEXT, text=e.text))
    return out


class RecordingBackend:
    """Wraps a backend and records every input primitive it sends, with send times.

        rec = RecordingBackend(default_backend())
        with Controller(rec, motor="advance-movement") as cc: ...
        report = summarize(rec.records)
    """

    def __init__(self, backend: Any, clock=time.perf_counter) -> None:
        self._backend = backend
        self._clock = clock
        self._t0: float | None = None
        self.records: list[Record] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._backend, name)

    @property
    def name(self) -> str:  # type: ignore[override]
        return f"recording:{getattr(self._backend, 'name', 'backend')}"

    def _now(self) -> float:
        now = self._clock()
        if self._t0 is None:
            self._t0 = now
        return now - self._t0

    def _pos(self) -> tuple[float | None, float | None]:
        try:
            x, y = self._backend.cursor_position()
            return float(x), float(y)
        except Exception:
            return None, None

    def clear(self) -> None:
        self.records.clear()
        self._t0 = None

    def mouse_move(self, x: float, y: float) -> None:
        self._backend.mouse_move(x, y)
        self.records.append(Record(self._now(), MOVE, float(x), float(y)))

    def mouse_button(self, button: Any, down: bool, *, click_count: int = 1) -> None:
        self._backend.mouse_button(button, down, click_count=click_count)
        self.records.append(Record(self._now(), DOWN if down else UP, *self._pos(),
                                   button=getattr(button, "value", button), click_count=click_count))

    def scroll(self, dx: int, dy: int) -> None:
        self._backend.scroll(dx, dy)
        self.records.append(Record(self._now(), SCROLL, *self._pos(), dx=int(dx), dy=int(dy)))

    def key(self, key: str, down: bool) -> None:
        self._backend.key(key, down)
        self.records.append(Record(self._now(), KEY_DOWN if down else KEY_UP, key=key))

    def type_text(self, text: str) -> None:
        self._backend.type_text(text)
        self.records.append(Record(self._now(), TEXT, text=text))
