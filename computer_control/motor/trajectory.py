"""Pointer trajectories: superposed minimum-jerk submovements along a gently curved path.

A reach is a ballistic primary submovement that lands near the aim point (usually a little
short) followed, when needed, by a small corrective submovement that starts before the first one
has stopped. Each submovement follows the minimum-jerk profile, so position, velocity and
acceleration are continuous and velocity is bell-shaped; the primary one bows slightly sideways
along a quadratic Bezier curve. A low-amplitude tremor is added during motion only, so the
pointer starts and ends exactly where planned.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable

from .laws import fitts_id, fitts_time, min_jerk
from .profile import MotorProfile

Point = tuple[float, float]


@dataclass(frozen=True)
class Submovement:
    start: float                               # seconds
    duration: float
    displacement: Callable[[float], Point]     # s in 0..1 -> (dx, dy) contributed so far

    def at(self, t: float) -> Point:
        return self.displacement(min_jerk((t - self.start) / self.duration))

    @property
    def end(self) -> float:
        return self.start + self.duration


def _straight(dx: float, dy: float) -> Callable[[float], Point]:
    return lambda s: (dx * s, dy * s)


def _bowed(dx: float, dy: float, bow: float) -> Callable[[float], Point]:
    """Quadratic Bezier from (0, 0) to (dx, dy) whose midpoint sits ``bow`` pixels to the side."""
    length = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / length, dx / length
    cx, cy = dx / 2 + nx * 2 * bow, dy / 2 + ny * 2 * bow

    def f(s: float) -> Point:
        u = 1.0 - s
        return (2 * s * u * cx + s * s * dx, 2 * s * u * cy + s * s * dy)
    return f


def lognormal(rng: random.Random, median: float, sigma: float) -> float:
    return median * math.exp(rng.gauss(0.0, sigma)) if sigma > 0 else median


def movement_time(distance: float, width: float, profile: MotorProfile, rng: random.Random,
                  *, drag: bool = False) -> float:
    mt = fitts_time(distance, width, profile.fitts_a, profile.fitts_b)
    if drag:
        mt *= profile.drag_slowdown
    return max(profile.min_move_s, lognormal(rng, mt, profile.time_jitter))


def plan_submovements(start: Point, aim: Point, width: float, profile: MotorProfile,
                      rng: random.Random, *, drag: bool = False) -> list[Submovement]:
    dx, dy = aim[0] - start[0], aim[1] - start[1]
    distance = math.hypot(dx, dy)
    if distance < 0.5:
        return []
    total = movement_time(distance, width, profile, rng, drag=drag)
    bow_sd = profile.curvature_jitter * distance
    bow = (profile.handedness * profile.curvature * distance + rng.gauss(0.0, bow_sd))
    bow = max(-0.2 * distance, min(0.2 * distance, bow))
    if fitts_id(distance, width) < profile.single_move_bits or distance < 12:
        return [Submovement(0.0, total, _bowed(dx, dy, bow))]

    reach = rng.gauss(profile.primary_reach, profile.primary_reach_sd)
    reach = max(0.75, min(1.1, reach))
    ux, uy = dx / distance, dy / distance
    lateral = rng.gauss(0.0, profile.primary_lateral_sd * distance)
    px = dx * reach - uy * lateral
    py = dy * reach + ux * lateral
    error = math.hypot(dx - px, dy - py)
    if error < profile.correction_px:
        return [Submovement(0.0, total, _bowed(dx, dy, bow))]
    t1 = total * profile.primary_time
    t2_start = t1 * (1.0 - profile.overlap)
    t2 = max(0.08, total - t2_start)
    return [Submovement(0.0, t1, _bowed(px, py, bow)),
            Submovement(t2_start, t2, _straight(dx - px, dy - py))]


def sample(start: Point, subs: list[Submovement], profile: MotorProfile,
           rng: random.Random) -> list[tuple[float, float, float]]:
    """(t, x, y) samples at the profile's report rate; the last sample is exactly the end point."""
    if not subs:
        return []
    end_t = max(s.end for s in subs)
    dt = 1.0 / profile.sample_hz
    n = max(1, math.ceil(end_t / dt))
    phase = rng.uniform(0.0, 2 * math.pi)
    # tremor runs perpendicular to the overall direction
    ex, ey = sum(s.displacement(1.0)[0] for s in subs), sum(s.displacement(1.0)[1] for s in subs)
    length = math.hypot(ex, ey) or 1.0
    nx, ny = -ey / length, ex / length
    out: list[tuple[float, float, float]] = []
    for k in range(1, n + 1):
        t = end_t if k == n else k * dt
        x, y = start
        for s in subs:
            ox, oy = s.at(t)
            x += ox
            y += oy
        if k < n and profile.tremor_px:
            amp = profile.tremor_px * math.sin(math.pi * t / end_t)
            w = amp * math.sin(2 * math.pi * profile.tremor_hz * t + phase)
            x += nx * w
            y += ny * w
        out.append((t, x, y))
    return out


def reach(start: Point, aim: Point, width: float, profile: MotorProfile, rng: random.Random,
          *, drag: bool = False) -> list[tuple[float, float, float]]:
    """Timed pointer samples from ``start`` to exactly ``aim``."""
    return sample(start, plan_submovements(start, aim, width, profile, rng, drag=drag), profile, rng)
