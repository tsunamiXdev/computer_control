"""A motor profile: one simulated person's movement, clicking, typing and decision habits.

A profile is fixed for a session, so every action in that session comes from the same "hand".
``MotorProfile()`` gives a typical adult mouse user; ``MotorProfile.sample(seed)`` draws an
individual from published population ranges. Per-action variation comes from the motor's random
generator, seeded from the profile, so a seeded session is reproducible.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass, fields, replace
from typing import Any


@dataclass(frozen=True)
class MotorProfile:
    seed: int | None = None

    # ---- movement time: Fitts's law (seconds, seconds per bit)
    fitts_a: float = 0.10
    fitts_b: float = 0.22          # throughput 1 / b ~ 4.5 bits/s
    time_jitter: float = 0.10      # log-normal sigma on each movement time
    min_move_s: float = 0.08
    drag_slowdown: float = 1.3     # dragging is slower than pointing

    # ---- path shape
    curvature: float = 0.05        # mean peak sideways bow, as a fraction of the distance
    curvature_jitter: float = 0.03
    handedness: int = 1            # side the path tends to bow to (+1 / -1)
    tremor_px: float = 0.25        # physiological tremor amplitude during motion
    tremor_hz: float = 10.0
    sample_hz: float = 125.0       # pointer report rate

    # ---- submovements (Meyer et al. 1988 optimised-submovement model)
    primary_reach: float = 0.95    # the ballistic part covers this share of the distance
    primary_reach_sd: float = 0.04
    primary_lateral_sd: float = 0.02   # sideways endpoint error of the ballistic part, share of D
    primary_time: float = 0.72     # share of the movement time spent in the ballistic part
    overlap: float = 0.15          # the correction starts before the ballistic part stops
    correction_px: float = 1.5     # errors smaller than this need no correction
    single_move_bits: float = 1.5  # easy moves (low index of difficulty) have no correction

    # ---- where on a target the click lands
    endpoint_spread: float = 0.75  # endpoint SD = spread * W / 4.133 (1.0 = Fitts-task accuracy)
    max_spread_px: float = 25.0
    edge_margin: float = 0.15      # keep clicks out of this share of each edge
    point_target_px: float = 6.0   # nominal size of a raw (x, y) target

    # ---- clicks (milliseconds; held/paused times are log-normal around these medians)
    dwell_ms: float = 110.0        # pause between arriving and pressing
    click_hold_ms: float = 95.0
    double_click_gap_ms: float = 110.0
    double_click_time_ms: float = 500.0   # OS limit; gaps stay well under it
    timing_sigma: float = 0.25

    # ---- keyboard
    key_hold_ms: float = 95.0
    modifier_lead_ms: float = 60.0
    keystroke_interval_ms: float = 200.0  # median inter-key interval (~60 words per minute)
    keystroke_sigma: float = 0.35

    # ---- wheel
    scroll_notch_ms: float = 45.0
    scroll_burst: int = 4          # notches per flick of the finger
    scroll_pause_ms: float = 220.0

    # ---- thinking time: Hick-Hyman law (optional)
    think: bool = False
    hick_a: float = 0.20
    hick_b: float = 0.15
    hick_sigma: float = 0.20
    max_think_s: float = 3.0

    def rng(self) -> random.Random:
        return random.Random(self.seed)

    def with_(self, **changes: Any) -> "MotorProfile":
        return replace(self, **changes)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MotorProfile":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})

    @classmethod
    def sample(cls, seed: int | None = None, **overrides: Any) -> "MotorProfile":
        """Draw one individual from population ranges. ``overrides`` fix chosen fields."""
        if seed is None:
            seed = random.SystemRandom().randrange(2**31)
        r = random.Random(seed)
        wpm = r.uniform(35, 75)
        values: dict[str, Any] = dict(
            seed=seed,
            fitts_a=r.uniform(0.05, 0.15),
            fitts_b=1.0 / r.uniform(3.7, 4.9),
            time_jitter=r.uniform(0.07, 0.13),
            drag_slowdown=r.uniform(1.15, 1.45),
            curvature=r.uniform(0.02, 0.08),
            curvature_jitter=r.uniform(0.02, 0.04),
            handedness=r.choice((-1, 1)),
            tremor_px=r.uniform(0.1, 0.4),
            tremor_hz=r.uniform(8.0, 12.0),
            primary_reach=r.uniform(0.92, 0.97),
            primary_reach_sd=r.uniform(0.03, 0.05),
            primary_time=r.uniform(0.65, 0.8),
            endpoint_spread=r.uniform(0.5, 0.9),
            dwell_ms=r.uniform(60, 180),
            click_hold_ms=r.uniform(75, 135),
            double_click_gap_ms=r.uniform(80, 160),
            key_hold_ms=r.uniform(70, 120),
            modifier_lead_ms=r.uniform(30, 90),
            keystroke_interval_ms=60_000 / (wpm * 5),
            scroll_notch_ms=r.uniform(30, 60),
            scroll_burst=r.randint(3, 6),
            scroll_pause_ms=r.uniform(150, 300),
            hick_a=r.uniform(0.18, 0.30),
            hick_b=r.uniform(0.12, 0.18),
        )
        values.update(overrides)
        return cls(**values)
