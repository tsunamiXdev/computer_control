"""Human performance laws used to time movements and decisions.

* Fitts's law, Shannon formulation (MacKenzie 1992): MT = a + b * log2(D / W + 1).
  Mouse pointing throughput (1 / b) is typically 3.7 to 4.9 bits/s (Soukoreff & MacKenzie 2004).
* Hick-Hyman law: RT = a + b * log2(n + 1) for a choice among n equally likely options.
* Effective width (Crossman, Welford): We = 4.133 * SD of the endpoints along the movement axis.
* Minimum-jerk profile (Flash & Hogan 1985): s(tau) = 10 tau^3 - 15 tau^4 + 6 tau^5.
"""

from __future__ import annotations

import math

EFFECTIVE_WIDTH_FACTOR = 4.133  # sqrt(2 * pi * e): a 96% hit rate for normally spread endpoints


def fitts_id(distance: float, width: float) -> float:
    """Index of difficulty in bits."""
    return math.log2(max(distance, 0.0) / max(width, 1.0) + 1.0)


def fitts_time(distance: float, width: float, a: float, b: float) -> float:
    """Movement time in seconds."""
    return a + b * fitts_id(distance, width)


def hick_bits(choices: int) -> float:
    return math.log2(max(int(choices), 0) + 1)


def hick_time(choices: int, a: float, b: float) -> float:
    """Choice reaction time in seconds."""
    return a + b * hick_bits(choices)


def effective_width(endpoint_sd: float) -> float:
    return EFFECTIVE_WIDTH_FACTOR * endpoint_sd


def throughput(effective_distance: float, effective_width_: float, movement_time: float) -> float:
    """ISO 9241-9 throughput in bits/s."""
    return fitts_id(effective_distance, effective_width_) / movement_time if movement_time > 0 else 0.0


def min_jerk(tau: float) -> float:
    """Normalised minimum-jerk position (0..1) at normalised time tau (clamped to 0..1)."""
    t = min(max(tau, 0.0), 1.0)
    return t * t * t * (10.0 + t * (-15.0 + 6.0 * t))


def min_jerk_velocity(tau: float) -> float:
    """d s / d tau of the minimum-jerk profile; peaks at 1.875 when tau = 0.5."""
    t = min(max(tau, 0.0), 1.0)
    return 30.0 * t * t * (1.0 - t) * (1.0 - t)
