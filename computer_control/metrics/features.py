"""Descriptive features of recorded input: pointer movements, clicks, keys, scrolling, ordering.

The feature set follows what open-source motion-analysis tools measure (path shape, speed,
jerk, tremor, turn statistics, click landing, key hold and flight times, scroll cadence, event
ordering). Every value is a plain measurement; nothing here scores or classifies.
Units: pixels, seconds, radians, bits.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Sequence

from ..types import Rect
from .record import DOWN, KEY_DOWN, KEY_UP, MOVE, SCROLL, TEXT, UP, Record

Sample = tuple[float, float, float]


# ============================================================================== helpers
def entropy(values: Sequence[float], bin_width: float, lo: float | None = None) -> float:
    """Shannon entropy (bits) of values histogrammed into bins of ``bin_width``."""
    if not values:
        return 0.0
    base = min(values) if lo is None else lo
    counts = Counter(int((v - base) // bin_width) for v in values)
    n = len(values)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def cv(values: Sequence[float]) -> float:
    """Coefficient of variation (SD / mean)."""
    if len(values) < 2:
        return 0.0
    m = statistics.fmean(values)
    return statistics.pstdev(values) / m if m else 0.0


def _deriv(values: list[float], times: list[float]) -> tuple[list[float], list[float]]:
    out, mids = [], []
    for i in range(1, len(values)):
        dt = times[i] - times[i - 1]
        if dt > 0:
            out.append((values[i] - values[i - 1]) / dt)
            mids.append((times[i] + times[i - 1]) / 2)
    return out, mids


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


# ============================================================================== movements
@dataclass(frozen=True)
class Movement:
    """Features of one pointer movement (a run of moves with no long pause or button change)."""

    t_start: float
    duration: float
    samples: int
    distance: float
    path_length: float
    straightness: float        # distance / path length
    max_deviation: float       # largest distance from the start-end line
    peak_speed: float
    mean_speed: float
    speed_cv: float
    time_to_peak: float        # when speed peaks, as a share of the duration (0..1)
    end_ratio: float           # speed over the last step / peak speed (braking into the target)
    submovements: int          # speed peaks above 20 % of the peak, prominent by 10 % of it
    ldlj: float                # log dimensionless jerk, -ln(T^5/A^2 * integral |jerk|^2); higher = smoother
    turn_mean: float           # mean |direction change| per step
    turn_entropy: float        # entropy of direction changes (15 degree bins)
    curvature_entropy: float   # entropy of log curvature (0.5 bins)
    fast_turns: float          # share of >30 degree turns made above half the peak speed
    micro_energy: float        # mean squared second difference of position per step
    tremor_rms: float          # RMS sideways distance from a 5-sample moving-average path
    teleports: int             # steps faster than the teleport threshold, or in zero time
    periodicity: float         # largest speed autocorrelation after it first falls to zero (0..1)
    start: tuple[float, float] = (0.0, 0.0)
    end: tuple[float, float] = (0.0, 0.0)


def movement_features(samples: Sequence[Sample], *, teleport_speed: float = 20000.0) -> Movement:
    """Features of one movement given (t, x, y) samples, the first one being the start at rest."""
    if len(samples) < 3:
        raise ValueError("a movement needs at least three samples")
    ts = [s[0] for s in samples]
    xs = [s[1] for s in samples]
    ys = [s[2] for s in samples]
    duration = ts[-1] - ts[0]
    distance = math.hypot(xs[-1] - xs[0], ys[-1] - ys[0])
    steps = [math.hypot(xs[i] - xs[i - 1], ys[i] - ys[i - 1]) for i in range(1, len(xs))]
    length = sum(steps)
    ux, uy = ((xs[-1] - xs[0]) / distance, (ys[-1] - ys[0]) / distance) if distance else (0.0, 0.0)
    deviation = max(abs((x - xs[0]) * uy - (y - ys[0]) * ux) for x, y in zip(xs, ys))

    teleports = 0
    for i, d in enumerate(steps, start=1):
        dt = ts[i] - ts[i - 1]
        if (dt <= 0 and d > 0) or (dt > 0 and d / dt > teleport_speed):
            teleports += 1

    # Time derivatives use a uniform grid and a 40 ms window, so jitter in when each sample was
    # sent (a few ms on a real OS) does not show up as speed wobble or extra submovements.
    gt, gx, gy = _resample(ts, xs, ys, GRID_DT)
    k = SPEED_HALF_WINDOW
    speeds, tv = [], []
    for i in range(len(gt)):
        lo, hi = max(0, i - k), min(len(gt) - 1, i + k)
        if hi > lo:
            speeds.append(math.hypot(gx[hi] - gx[lo], gy[hi] - gy[lo]) / (gt[hi] - gt[lo]))
            tv.append(gt[i])
    peak = max(speeds) if speeds else 0.0
    t_peak = (tv[speeds.index(peak)] - ts[0]) / duration if speeds and duration else 0.0
    peaks = _count_peaks(speeds, floor=0.2 * peak, prominence=0.1 * peak)

    # log dimensionless jerk from the position's third derivative (vector, so sideways shake counts),
    # with a moving-average low-pass at each derivative stage
    sx, sy = _smooth(gx, k), _smooth(gy, k)
    vx, tvx = _deriv(sx, gt)
    vy, _ = _deriv(sy, gt)
    vx, vy = _smooth(vx, k), _smooth(vy, k)            # each derivative amplifies noise: smooth again
    ax_, tax = _deriv(vx, tvx)
    ay_, _ = _deriv(vy, tvx)
    ax_, ay_ = _smooth(ax_, k), _smooth(ay_, k)
    jx, _ = _deriv(ax_, tax)
    jy, _ = _deriv(ay_, tax)
    amplitude = distance or length
    if jx and amplitude and duration:
        integral = sum(a * a + b * b for a, b in zip(jx, jy)) * GRID_DT
        ldlj = -math.log(max(integral * duration ** 5 / (amplitude * amplitude), 1e-12))
    else:
        ldlj = 0.0

    headings = [math.atan2(ys[i] - ys[i - 1], xs[i] - xs[i - 1]) for i in range(1, len(xs)) if steps[i - 1] > 1e-9]
    turns = [_wrap(headings[i] - headings[i - 1]) for i in range(1, len(headings))]
    moving = [d for d in steps if d > 1e-9]
    curv = [abs(a) / moving[i + 1] for i, a in enumerate(turns) if i + 1 < len(moving) and abs(a) > 1e-9]
    big = [i for i, a in enumerate(turns) if abs(a) > math.radians(30)]
    fast = sum(1 for i in big if i + 1 < len(speeds) and speeds[i + 1] > 0.5 * peak)

    second = [(xs[i + 1] - 2 * xs[i] + xs[i - 1]) ** 2 + (ys[i + 1] - 2 * ys[i] + ys[i - 1]) ** 2
              for i in range(1, len(xs) - 1)]
    tremor = []
    for i in range(2, len(xs) - 2):
        # sideways distance from a 5-sample moving average (along-path speed changes excluded)
        mx, my = sum(xs[i - 2:i + 3]) / 5, sum(ys[i - 2:i + 3]) / 5
        hx, hy = xs[i + 2] - xs[i - 2], ys[i + 2] - ys[i - 2]
        h = math.hypot(hx, hy)
        if h > 1e-9:
            tremor.append(((xs[i] - mx) * -hy / h + (ys[i] - my) * hx / h) ** 2)

    return Movement(
        t_start=ts[0], duration=duration, samples=len(samples), distance=distance, path_length=length,
        straightness=distance / length if length else 1.0, max_deviation=deviation, peak_speed=peak,
        mean_speed=length / duration if duration else 0.0, speed_cv=cv(speeds), time_to_peak=t_peak,
        end_ratio=speeds[-1] / peak if speeds and peak else 0.0, submovements=peaks, ldlj=ldlj,
        turn_mean=statistics.fmean(abs(a) for a in turns) if turns else 0.0,
        turn_entropy=entropy(turns, math.radians(15), lo=-math.pi),
        curvature_entropy=entropy([math.log(c) for c in curv], 0.5),
        fast_turns=fast / len(big) if big else 0.0,
        micro_energy=statistics.fmean(second) if second else 0.0,
        tremor_rms=math.sqrt(statistics.fmean(tremor)) if tremor else 0.0,
        teleports=teleports, periodicity=_periodicity(speeds),
        start=(xs[0], ys[0]), end=(xs[-1], ys[-1]))


GRID_DT = 0.01            # s, resampling step for time derivatives
SPEED_HALF_WINDOW = 2     # grid steps each side: a 40 ms speed window


def _resample(ts: list[float], xs: list[float], ys: list[float], dt: float):
    """Positions linearly interpolated on a uniform time grid from ts[0] to ts[-1]."""
    n = max(2, int(round((ts[-1] - ts[0]) / dt)) + 1)
    step = (ts[-1] - ts[0]) / (n - 1) if n > 1 else dt
    gt, gx, gy, j = [], [], [], 0
    for i in range(n):
        t = ts[0] + i * step
        while j < len(ts) - 2 and ts[j + 1] < t:
            j += 1
        t0, t1 = ts[j], ts[j + 1]
        f = (t - t0) / (t1 - t0) if t1 > t0 else 1.0
        f = min(max(f, 0.0), 1.0)
        gt.append(t)
        gx.append(xs[j] + (xs[j + 1] - xs[j]) * f)
        gy.append(ys[j] + (ys[j + 1] - ys[j]) * f)
    return gt, gx, gy


def _smooth(values: list[float], k: int) -> list[float]:
    out = []
    for i in range(len(values)):
        lo, hi = max(0, i - k), min(len(values), i + k + 1)
        out.append(sum(values[lo:hi]) / (hi - lo))
    return out


def _count_peaks(speeds: list[float], *, floor: float, prominence: float) -> int:
    """Speed peaks above ``floor`` that stand out by ``prominence`` from the dip before them."""
    count, rising_from, top = 0, speeds[0] if speeds else 0.0, None
    for i in range(1, len(speeds)):
        v = speeds[i]
        if top is None:
            if v - rising_from >= prominence and v > floor:
                top = v
            rising_from = min(rising_from, v)
        else:
            if v > top:
                top = v
            elif top - v >= prominence:
                count += 1
                top, rising_from = None, v
    if top is not None:
        count += 1
    return count


def _periodicity(speeds: list[float]) -> float:
    n = len(speeds)
    if n < 8:
        return 0.0
    m = statistics.fmean(speeds)
    d = [v - m for v in speeds]
    var = sum(v * v for v in d)
    if var <= 0:
        return 0.0
    # A smooth single movement is strongly correlated with itself at short lags, so look only
    # past the first lag where the autocorrelation drops to zero: a repeat after that is periodic.
    best, crossed = 0.0, False
    for lag in range(1, n // 2):
        r = sum(d[i] * d[i + lag] for i in range(n - lag)) / var
        if not crossed:
            crossed = r <= 0
            continue
        best = max(best, r)
    return best


def split_movements(records: Sequence[Record], *, pause: float = 0.1, min_samples: int = 3) -> list[list[Sample]]:
    """Pointer samples grouped into movements. A movement ends at a pause longer than ``pause``,
    a button press or release, or a scroll. Each movement starts at the last known position."""
    groups: list[list[Sample]] = []
    current: list[Sample] = []
    last_pos: tuple[float, float] | None = None
    last_t = None
    step = _sample_interval(records)

    def close() -> None:
        if len(current) >= min_samples:
            groups.append(list(current))
        current.clear()

    for r in records:
        if r.kind == MOVE:
            if current and last_t is not None and r.t - last_t > pause:
                close()
            if not current and last_pos is not None and (r.x, r.y) != last_pos:
                current.append((max(0.0, r.t - step), last_pos[0], last_pos[1]))
            current.append((r.t, r.x, r.y))
            last_pos, last_t = (r.x, r.y), r.t
        elif r.kind in (DOWN, UP, SCROLL):
            close()
    close()
    return groups


def _sample_interval(records: Sequence[Record]) -> float:
    """Estimated sample interval, used to timestamp the rest position before a movement."""
    moves = [x.t for x in records if x.kind == MOVE]
    gaps = sorted(b - a for a, b in zip(moves, moves[1:]) if b > a)
    return gaps[len(gaps) // 2] if gaps else 0.008


# ============================================================================== clicks
@dataclass(frozen=True)
class Click:
    t: float
    button: str
    click_count: int
    hold: float                # press to release
    dwell: float | None        # last pointer move to press
    x: float | None
    y: float | None
    moved_while_down: float    # pointer travel between press and release
    offset: tuple[float, float] | None = None       # from the target center, px
    offset_norm: tuple[float, float] | None = None  # offset / (target width, height)


def clicks(records: Sequence[Record], targets: Sequence[Rect | None] | None = None) -> list[Click]:
    """Clicks (matched press/release pairs) in order. ``targets[i]``, if given, is the bounds the
    i-th click was aimed at, for landing offsets."""
    out: list[Click] = []
    open_: dict[str, tuple[Record, float | None, float]] = {}
    last_move_t: float | None = None
    travel: dict[str, float] = {}
    pos: tuple[float, float] | None = None
    for r in records:
        if r.kind == MOVE:
            if pos is not None:
                for b in travel:
                    travel[b] += math.hypot(r.x - pos[0], r.y - pos[1])
            pos = (r.x, r.y)
            last_move_t = r.t
        elif r.kind == DOWN:
            dwell = r.t - last_move_t if last_move_t is not None else None
            x, y = (r.x, r.y) if r.x is not None else (pos or (None, None))
            open_[r.button] = (Record(r.t, DOWN, x, y, r.button, r.click_count), dwell, r.t)
            travel[r.button] = 0.0
        elif r.kind == UP and r.button in open_:
            down, dwell, _ = open_.pop(r.button)
            target = targets[len(out)] if targets is not None and len(out) < len(targets) else None
            off = norm = None
            if target is not None and down.x is not None:
                cx, cy = target.center
                off = (down.x - cx, down.y - cy)
                norm = (off[0] / target.width if target.width else 0.0, off[1] / target.height if target.height else 0.0)
            out.append(Click(down.t, down.button, down.click_count, r.t - down.t, dwell, down.x, down.y,
                             travel.pop(r.button, 0.0), off, norm))
    return out


def pre_press_speed(records: Sequence[Record], window: float = 0.1) -> list[float]:
    """Mean pointer speed in the ``window`` seconds before each press (px/s)."""
    out = []
    moves = [r for r in records if r.kind == MOVE]
    for r in records:
        if r.kind != DOWN:
            continue
        seg = [m for m in moves if r.t - window <= m.t <= r.t]
        prev = [m for m in moves if m.t < r.t - window]
        if prev:
            seg = [prev[-1]] + seg
        if len(seg) < 2:
            out.append(0.0)
            continue
        dist = sum(math.hypot(b.x - a.x, b.y - a.y) for a, b in zip(seg, seg[1:]))
        out.append(dist / window)
    return out


# ============================================================================== keyboard
@dataclass(frozen=True)
class Keys:
    holds: list[float] = field(default_factory=list)        # key down to up
    flights: list[float] = field(default_factory=list)      # key up to the next key down
    intervals: list[float] = field(default_factory=list)    # keystroke to keystroke
    multi_char_events: int = 0     # text events carrying more than one character at once
    rhythm_entropy: float = 0.0    # bits, 20 ms bins of the intervals
    uniformity: float = 0.0        # coefficient of variation of the intervals (0 = mechanical)


def keys(records: Sequence[Record], *, max_interval: float = 2.0) -> Keys:
    holds, flights, strokes = [], [], []
    down: dict[str, float] = {}
    last_up: float | None = None
    multi = 0
    for r in records:
        if r.kind == KEY_DOWN:
            down[r.key] = r.t
            if last_up is not None and r.t - last_up <= max_interval:
                flights.append(r.t - last_up)
            strokes.append(r.t)
        elif r.kind == KEY_UP and r.key in down:
            holds.append(r.t - down.pop(r.key))
            last_up = r.t
        elif r.kind == TEXT:
            strokes.append(r.t)
            if r.text and len(r.text) > 1:
                multi += 1
    intervals = [b - a for a, b in zip(strokes, strokes[1:]) if b - a <= max_interval]
    return Keys(holds, flights, intervals, multi, entropy(intervals, 0.02, lo=0.0), cv(intervals))


# ============================================================================== scrolling
@dataclass(frozen=True)
class Scrolling:
    events: int = 0
    intervals: list[float] = field(default_factory=list)   # within a burst
    bursts: list[int] = field(default_factory=list)        # notches per burst
    pauses: list[float] = field(default_factory=list)      # gaps between bursts
    reversals: int = 0
    step_sizes: dict[int, int] = field(default_factory=dict)


def scrolling(records: Sequence[Record], *, burst_gap: float = 0.15) -> Scrolling:
    ev = [r for r in records if r.kind == SCROLL]
    if not ev:
        return Scrolling()
    intervals, pauses, bursts = [], [], [abs(ev[0].dy) + abs(ev[0].dx)]
    reversals = 0
    for a, b in zip(ev, ev[1:]):
        gap = b.t - a.t
        if gap > burst_gap:
            pauses.append(gap)
            bursts.append(0)
        else:
            intervals.append(gap)
        bursts[-1] += abs(b.dy) + abs(b.dx)
        if (a.dy > 0 > b.dy) or (a.dy < 0 < b.dy) or (a.dx > 0 > b.dx) or (a.dx < 0 < b.dx):
            reversals += 1
    sizes = Counter(abs(r.dy) + abs(r.dx) for r in ev)
    return Scrolling(len(ev), intervals, bursts, pauses, reversals, dict(sizes))


# ============================================================================== ordering
@dataclass(frozen=True)
class Ordering:
    problems: list[str] = field(default_factory=list)   # physically impossible steps
    zero_time_pairs: int = 0       # press and release (button or key) within 1 ms
    simultaneous_events: int = 0   # consecutive events with the same timestamp
    min_gap: float | None = None   # smallest gap between consecutive input events
    drags: int = 0                 # presses during which the pointer moved
    held_at_end: list[str] = field(default_factory=list)


def ordering(records: Sequence[Record]) -> Ordering:
    problems: list[str] = []
    buttons: dict[str, float] = {}
    keys_down: dict[str, float] = {}
    zero = same = drags = 0
    moved: set[str] = set()
    gaps = []
    for i, r in enumerate(records):
        if i:
            g = r.t - records[i - 1].t
            if g < 0:
                problems.append(f"#{i}: time goes backwards")
            gaps.append(g)
            if g == 0:
                same += 1
        if r.kind == MOVE:
            moved |= set(buttons)
        elif r.kind == DOWN:
            if r.button in buttons:
                problems.append(f"#{i}: {r.button} pressed while down")
            buttons[r.button] = r.t
        elif r.kind == UP:
            if r.button not in buttons:
                problems.append(f"#{i}: {r.button} released while up")
                continue
            if r.t - buttons.pop(r.button) < 0.001:
                zero += 1
            if r.button in moved:
                drags += 1
                moved.discard(r.button)
        elif r.kind == KEY_DOWN:
            if r.key in keys_down:
                problems.append(f"#{i}: {r.key!r} pressed while down")
            keys_down[r.key] = r.t
        elif r.kind == KEY_UP:
            if r.key not in keys_down:
                problems.append(f"#{i}: {r.key!r} released while up")
                continue
            if r.t - keys_down.pop(r.key) < 0.001:
                zero += 1
    return Ordering(problems, zero, same, min(gaps) if gaps else None, drags,
                    sorted(buttons) + sorted(keys_down))
