"""Session reports: distributions of every feature, plus literature context.

``summarize(records)`` describes what was recorded. It does not score, classify or compare
against a pass mark. Where a published human value exists it is listed alongside, labelled as a
literature reference, because no human data was collected to compare against.
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Sequence

from ..types import Rect
from . import features as F
from .record import MOVE, Record

# Published values for context only (approximate; conditions differ between studies).
LITERATURE: dict[str, tuple[str, str]] = {
    "fitts_throughput": ("3.7-4.9 bits/s for a mouse", "Soukoreff & MacKenzie 2004, ISO 9241-9 studies"),
    "time_to_peak": ("about 0.4-0.5 of movement time for aimed movements",
                     "Flash & Hogan 1985; MacKenzie et al. 1987"),
    "submovements": ("one primary submovement plus 0-2 corrections", "Meyer et al. 1988"),
    "key_interval": ("mean about 0.24 s (about 52 wpm) across 168,000 typists", "Dhakal et al. 2018"),
    "hick_hyman": ("about 0.15 s per bit of choice", "Hick 1952; Hyman 1953"),
}


@dataclass(frozen=True)
class Dist:
    """Summary of a sample of values."""

    n: int
    mean: float | None = None
    sd: float | None = None
    min: float | None = None
    p10: float | None = None
    median: float | None = None
    p90: float | None = None
    max: float | None = None

    @classmethod
    def of(cls, values: Sequence[float]) -> "Dist":
        v = sorted(float(x) for x in values if x is not None and math.isfinite(x))
        if not v:
            return cls(0)

        def q(p: float) -> float:
            k = (len(v) - 1) * p
            lo, hi = math.floor(k), math.ceil(k)
            return v[lo] + (v[hi] - v[lo]) * (k - lo)
        return cls(len(v), statistics.fmean(v), statistics.pstdev(v) if len(v) > 1 else 0.0,
                   v[0], q(0.1), q(0.5), q(0.9), v[-1])


MOVEMENT_FIELDS = [f.name for f in fields(F.Movement) if f.name not in ("t_start", "start", "end")]


@dataclass
class Report:
    duration: float
    time_to_first_input: float | None
    movements: dict[str, Dist] = field(default_factory=dict)
    clicks: dict[str, Any] = field(default_factory=dict)
    keys: dict[str, Any] = field(default_factory=dict)
    scrolling: dict[str, Any] = field(default_factory=dict)
    ordering: dict[str, Any] = field(default_factory=dict)
    fitts: dict[str, Any] = field(default_factory=dict)
    literature: dict[str, tuple[str, str]] = field(default_factory=lambda: dict(LITERATURE))

    def to_dict(self) -> dict[str, Any]:
        return json.loads(json.dumps(asdict(self), default=lambda o: asdict(o) if hasattr(o, "__dataclass_fields__") else str(o)))

    def to_json(self, **kw: Any) -> str:
        return json.dumps(self.to_dict(), **kw)

    def to_markdown(self) -> str:
        lines = ["# Input motion report", "",
                 "Descriptive measurements only. Literature values are context, not targets or pass marks.", "",
                 f"Duration {self.duration:.2f} s; first input at "
                 f"{'n/a' if self.time_to_first_input is None else f'{self.time_to_first_input:.3f} s'}.", ""]

        def table(title: str, dists: dict[str, Any]) -> None:
            rows = [(k, v) for k, v in dists.items() if isinstance(v, Dist) and v.n]
            if not rows:
                return
            lines.extend([f"## {title}", "", "| metric | n | mean | sd | p10 | median | p90 |", "|---|---|---|---|---|---|---|"])
            for k, d in rows:
                lines.append(f"| {k} | {d.n} | {d.mean:.4g} | {d.sd:.4g} | {d.p10:.4g} | {d.median:.4g} | {d.p90:.4g} |")
            others = {k: v for k, v in dists.items() if not isinstance(v, Dist)}
            if others:
                lines.append("")
                lines.extend(f"- {k}: {v}" for k, v in others.items())
            lines.append("")

        table("Pointer movements", self.movements)
        table("Clicks", self.clicks)
        table("Fitts's law (clicks with known targets)", self.fitts)
        table("Keyboard", self.keys)
        table("Scrolling", self.scrolling)
        lines.extend(["## Event ordering", ""] + [f"- {k}: {v}" for k, v in self.ordering.items()] + [""])
        lines.extend(["## Literature reference values (context only)", "", "| metric | published value | source |",
                      "|---|---|---|"] + [f"| {k} | {v} | {s} |" for k, (v, s) in self.literature.items()])
        return "\n".join(lines) + "\n"


def summarize(records: Sequence[Record], *, targets: Sequence[Rect | None] | None = None,
              pause: float = 0.1) -> Report:
    """Describe a recording. ``targets[i]`` (optional) is the bounds the i-th click aimed at."""
    records = sorted(records, key=lambda r: r.t)
    if not records:
        return Report(0.0, None)
    moves = [F.movement_features(s) for s in F.split_movements(records, pause=pause)]
    movement = {name: Dist.of([getattr(m, name) for m in moves]) for name in MOVEMENT_FIELDS}
    movement["count"] = len(moves)  # type: ignore[assignment]

    cl = F.clicks(records, targets)
    single = [c for c in cl if c.click_count == 1]
    multi_gaps = []
    for a, b in zip(cl, cl[1:]):
        if b.click_count > 1 and b.button == a.button:
            multi_gaps.append(b.t - (a.t + a.hold))
    click = {
        "hold": Dist.of([c.hold for c in cl]),
        "dwell": Dist.of([c.dwell for c in single if c.dwell is not None]),
        "multi_click_gap": Dist.of(multi_gaps),
        "travel_while_down": Dist.of([c.moved_while_down for c in cl]),
        "pre_press_speed": Dist.of(F.pre_press_speed(records)),
        "offset_x_norm": Dist.of([c.offset_norm[0] for c in cl if c.offset_norm]),
        "offset_y_norm": Dist.of([c.offset_norm[1] for c in cl if c.offset_norm]),
        "offset_px": Dist.of([math.hypot(*c.offset) for c in cl if c.offset]),
        "count": len(cl),
        "zero_duration": sum(1 for c in cl if c.hold < 0.001),
        "outside_target": sum(1 for c in cl if c.offset_norm and (abs(c.offset_norm[0]) > 0.5 or abs(c.offset_norm[1]) > 0.5)),
    }

    fitts = _fitts(moves, cl, targets) if targets else {}

    k = F.keys(records)
    key = {"hold": Dist.of(k.holds), "flight": Dist.of(k.flights), "interval": Dist.of(k.intervals),
           "rhythm_entropy_bits": round(k.rhythm_entropy, 3), "interval_cv": round(k.uniformity, 3),
           "multi_char_events": k.multi_char_events}

    sc = F.scrolling(records)
    scroll = {"interval": Dist.of(sc.intervals), "burst_notches": Dist.of(sc.bursts), "pause": Dist.of(sc.pauses),
              "events": sc.events, "reversals": sc.reversals, "step_sizes": sc.step_sizes}

    o = F.ordering(records)
    order = {"problems": o.problems, "zero_time_pairs": o.zero_time_pairs,
             "simultaneous_events": o.simultaneous_events, "min_gap_s": o.min_gap, "drags": o.drags,
             "held_at_end": o.held_at_end}
    first_input = next((r.t for r in records if r.kind != MOVE), None)
    return Report(records[-1].t - records[0].t, None if first_input is None else first_input - records[0].t,
                  movement, click, key, scroll, order, fitts)


def _fitts(moves: list[F.Movement], cl: list[F.Click], targets: Sequence[Rect | None]) -> dict[str, Any]:
    """Nominal Fitts index and throughput for each click whose target is known, using the movement
    that ended at it and the target width along the approach direction."""
    ids, tps, mts = [], [], []
    for i, c in enumerate(cl):
        rect = targets[i] if i < len(targets) else None
        if rect is None or c.x is None:
            continue
        before = [m for m in moves if m.t_start + m.duration <= c.t + 1e-9]
        if not before:
            continue
        m = before[-1]
        sx, sy = m.start
        cx, cy = rect.center
        d = math.hypot(cx - sx, cy - sy)
        if d < 1:
            continue
        ux, uy = abs(cx - sx) / d, abs(cy - sy) / d
        w = min(rect.width / ux if ux > 1e-6 else math.inf, rect.height / uy if uy > 1e-6 else math.inf)
        idx = math.log2(d / max(w, 1.0) + 1)
        ids.append(idx)
        mts.append(m.duration)
        tps.append(idx / m.duration if m.duration else 0.0)
    out: dict[str, Any] = {"index_of_difficulty": Dist.of(ids), "movement_time": Dist.of(mts),
                           "throughput": Dist.of(tps)}
    if len(ids) >= 3 and len(set(round(i, 3) for i in ids)) >= 2:
        slope, intercept = statistics.linear_regression(ids, mts)
        out["regression"] = {"a_s": round(intercept, 4), "b_s_per_bit": round(slope, 4),
                             "r": round(statistics.correlation(ids, mts), 4)}
    return out
