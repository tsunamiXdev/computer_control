"""Kinematic measures of a pointer path: velocity, acceleration, jerk and path shape.

Used by the tests now and by the statistics phase later, to compare generated movement with
published human data.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Sample = tuple[float, float, float]  # (t, x, y)


@dataclass(frozen=True)
class Kinematics:
    duration: float
    distance: float            # straight-line start to end
    path_length: float
    straightness: float        # distance / path length (1 = straight)
    max_deviation: float       # largest perpendicular distance from the straight line
    peak_speed: float          # px/s
    time_to_peak: float        # share of the duration at which speed peaks
    speeds: list[float]
    accelerations: list[float]
    jerks: list[float]
    speed_peaks: int           # local maxima above 20 % of the peak (submovements)

    @property
    def mean_squared_jerk(self) -> float:
        return sum(j * j for j in self.jerks) / len(self.jerks) if self.jerks else 0.0


def _diff(values: list[float], times: list[float]) -> tuple[list[float], list[float]]:
    out, mids = [], []
    for i in range(1, len(values)):
        dt = times[i] - times[i - 1]
        if dt > 0:
            out.append((values[i] - values[i - 1]) / dt)
            mids.append((times[i] + times[i - 1]) / 2)
    return out, mids


def kinematics(samples: list[Sample], start: tuple[float, float] | None = None) -> Kinematics:
    if start is not None:
        samples = [(0.0, start[0], start[1])] + list(samples)
    if len(samples) < 3:
        raise ValueError("need at least three samples")
    ts = [s[0] for s in samples]
    (x0, y0), (x1, y1) = samples[0][1:], samples[-1][1:]
    distance = math.hypot(x1 - x0, y1 - y0)
    steps = [math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(samples, samples[1:])]
    length = sum(steps)
    ux, uy = ((x1 - x0) / distance, (y1 - y0) / distance) if distance else (0.0, 0.0)
    deviation = max(abs((s[1] - x0) * uy - (s[2] - y0) * ux) for s in samples)
    speeds, t_v = [], []
    for (a, b, d) in zip(samples, samples[1:], steps):
        dt = b[0] - a[0]
        if dt > 0:
            speeds.append(d / dt)
            t_v.append((a[0] + b[0]) / 2)
    acc, t_a = _diff(speeds, t_v)
    jerk, _ = _diff(acc, t_a)
    peak = max(speeds)
    duration = ts[-1] - ts[0]
    t_peak = (t_v[speeds.index(peak)] - ts[0]) / duration if duration else 0.0
    peaks = sum(1 for i in range(1, len(speeds) - 1)
                if speeds[i] > 0.2 * peak and speeds[i] >= speeds[i - 1] and speeds[i] > speeds[i + 1])
    return Kinematics(duration, distance, length, distance / length if length else 1.0, deviation, peak,
                      t_peak, speeds, acc, jerk, peaks)
