"""Where on a target to click, and how wide the target is for Fitts's law.

People aim for the middle of a control and land in a spread around it that scales with its size.
Here the landing point is a 2D Gaussian around the center, with each axis's SD proportional to
the target's size on that axis (capped), redrawn until it falls inside the target's inner area.
"""

from __future__ import annotations

import math
import random

from ..types import Rect
from .laws import EFFECTIVE_WIDTH_FACTOR
from .profile import MotorProfile

Point = tuple[float, float]


def aim_point(rect: Rect | None, point: Point, profile: MotorProfile, rng: random.Random) -> Point:
    """A landing point inside ``rect`` (or near ``point`` when there is no rect)."""
    if rect is None or rect.width <= 0 or rect.height <= 0:
        sd = profile.endpoint_spread * profile.point_target_px / EFFECTIVE_WIDTH_FACTOR
        return (point[0] + rng.gauss(0.0, sd), point[1] + rng.gauss(0.0, sd))
    cx, cy = rect.center
    sx = min(profile.max_spread_px, profile.endpoint_spread * rect.width / EFFECTIVE_WIDTH_FACTOR)
    sy = min(profile.max_spread_px, profile.endpoint_spread * rect.height / EFFECTIVE_WIDTH_FACTOR)
    mx, my = rect.width * profile.edge_margin, rect.height * profile.edge_margin
    lo_x, hi_x = rect.x + mx, rect.x + rect.width - mx
    lo_y, hi_y = rect.y + my, rect.y + rect.height - my
    for _ in range(32):
        x, y = rng.gauss(cx, sx), rng.gauss(cy, sy)
        if lo_x <= x <= hi_x and lo_y <= y <= hi_y:
            return (x, y)
    return (min(max(rng.gauss(cx, sx), lo_x), hi_x), min(max(rng.gauss(cy, sy), lo_y), hi_y))


def target_width(rect: Rect | None, start: Point, aim: Point, profile: MotorProfile) -> float:
    """Target width along the approach direction (MacKenzie & Buxton 1992), for Fitts's law."""
    if rect is None or rect.width <= 0 or rect.height <= 0:
        return profile.point_target_px
    dx, dy = aim[0] - start[0], aim[1] - start[1]
    d = math.hypot(dx, dy)
    if d < 1e-6:
        return min(rect.width, rect.height)
    ux, uy = abs(dx) / d, abs(dy) / d
    along_x = rect.width / ux if ux > 1e-6 else math.inf
    along_y = rect.height / uy if uy > 1e-6 else math.inf
    return max(1.0, min(along_x, along_y))
