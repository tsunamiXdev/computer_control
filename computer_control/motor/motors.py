"""Motor strategies: turn an intent (click this, drag that, type this) into a timed ``Timeline``.

* ``DirectMotor`` reproduces the original behaviour: jump to the exact center, press and release
  at once. Useful for fast scripts and tests.
* ``AdvancedMotor`` follows one ``MotorProfile``: Fitts-timed minimum-jerk reaches with curvature
  and corrective submovements, off-center landing points inside the target, human-range click, key and
  wheel timing, and optional Hick-Hyman thinking pauses.

Both only plan; ``player.play`` sends a timeline to a backend.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Sequence

from ..errors import InvalidArgument
from ..types import MouseButton, Rect
from . import aim as aiming
from .events import DOWN, KEY_DOWN, KEY_UP, MOVE, SCROLL, TEXT, UP, Event, Timeline
from .laws import hick_time
from .profile import MotorProfile
from .trajectory import lognormal, reach

Point = tuple[float, float]


@dataclass(frozen=True)
class Aim:
    """Where an action points: an exact point and, when known, the target's on-screen bounds."""

    point: Point
    rect: Rect | None = None


class Motor:
    """Interface shared by every motor. All coordinates are screen units."""

    name = "motor"
    double_click_time = 0.5

    def think(self, choices: int) -> float:
        return 0.0

    def move(self, start: Point, aim: Aim) -> Timeline:
        raise NotImplementedError

    def click(self, start: Point, aim: Aim, button: MouseButton, count: int = 1,
              modifiers: Sequence[str] = (), hold_ms: int = 0) -> Timeline:
        raise NotImplementedError

    def drag(self, start: Point, a: Aim, b: Aim, button: MouseButton, modifiers: Sequence[str] = (),
             *, steps: int = 12, duration: float = 0.3) -> Timeline:
        raise NotImplementedError

    def scroll(self, start: Point, at: Aim | None, dx: int, dy: int) -> Timeline:
        raise NotImplementedError

    def press(self, key: str, modifiers: Sequence[str] = ()) -> Timeline:
        raise NotImplementedError

    def type(self, text: str) -> Timeline:
        raise NotImplementedError

    def button(self, button: MouseButton, down: bool) -> Timeline:
        return Timeline([Event(0.0, DOWN if down else UP, button=MouseButton(button))], keep_held=True)

    def key(self, key: str, down: bool) -> Timeline:
        return Timeline([Event(0.0, KEY_DOWN if down else KEY_UP, key=key)], keep_held=True)


def _wrap_modifiers(body: Timeline, modifiers: Sequence[str], gaps: Sequence[float] | None = None,
                    lag: float = 0.0) -> Timeline:
    """Modifiers pressed in order before ``body`` and released in reverse after it. ``gaps[i]``
    is the pause after the i-th press (and between releases); ``lag`` the pause before releasing."""
    if not modifiers:
        return body
    gaps = list(gaps) if gaps else [0.0] * len(modifiers)
    downs, ups, t, u = [], [], 0.0, 0.0
    for i, m in enumerate(modifiers):
        t += gaps[i - 1] if i else 0.0
        downs.append(Event(t, KEY_DOWN, key=m))
    for i, m in enumerate(reversed(modifiers)):
        u += gaps[i - 1] if i else 0.0
        ups.append(Event(u, KEY_UP, key=m))
    return Timeline(downs).then(body, gap=gaps[-1]).then(Timeline(ups), gap=lag)


# ============================================================================== direct
class DirectMotor(Motor):
    """Exact, instant input: the behaviour before the motor layer existed."""

    name = "direct"

    def __init__(self, type_interval: float = 0.0) -> None:
        self.type_interval = type_interval

    def move(self, start: Point, aim: Aim) -> Timeline:
        return Timeline([Event(0.0, MOVE, x=aim.point[0], y=aim.point[1])])

    def click(self, start, aim, button, count=1, modifiers=(), hold_ms=0):
        button = MouseButton(button)
        t, hold = 0.0, hold_ms / 1000
        events = [Event(0.0, MOVE, x=aim.point[0], y=aim.point[1])]
        for i in range(count):
            events.append(Event(t, DOWN, button=button, click_count=i + 1))
            t += hold
            events.append(Event(t, UP, button=button, click_count=i + 1))
        return _wrap_modifiers(Timeline(events), modifiers)

    def drag(self, start, a, b, button, modifiers=(), *, steps=12, duration=0.3):
        button = MouseButton(button)
        (ax, ay), (bx, by) = a.point, b.point
        steps = max(1, int(steps))
        events = [Event(0.0, MOVE, x=ax, y=ay), Event(0.0, DOWN, button=button)]
        for i in range(1, steps + 1):
            f = i / steps
            events.append(Event(duration * (i - 1) / steps, MOVE, x=ax + (bx - ax) * f, y=ay + (by - ay) * f))
        events.append(Event(duration, UP, button=button))
        return _wrap_modifiers(Timeline(events, drag=True), modifiers)

    def scroll(self, start, at, dx, dy):
        events = [Event(0.0, MOVE, x=at.point[0], y=at.point[1])] if at is not None else []
        events.append(Event(0.0, SCROLL, dx=int(dx), dy=int(dy)))
        return Timeline(events)

    def press(self, key, modifiers=()):
        return _wrap_modifiers(Timeline([Event(0.0, KEY_DOWN, key=key), Event(0.0, KEY_UP, key=key)]), modifiers)

    def type(self, text):
        if self.type_interval:
            return Timeline([Event(i * self.type_interval, TEXT, text=ch) for i, ch in enumerate(text)])
        return Timeline([Event(0.0, TEXT, text=text[i:i + 16]) for i in range(0, len(text), 16)])


# ============================================================================== advanced movement
class AdvancedMotor(Motor):
    """Advanced movement: input shaped by one ``MotorProfile`` that stays fixed for the session."""

    name = "advance-movement"

    def __init__(self, profile: MotorProfile | None = None, *, rng: random.Random | None = None) -> None:
        self.profile = profile or MotorProfile()
        self.profile_name: str | None = None   # set when loaded from a saved profile
        self.rng = rng or self.profile.rng()
        self.double_click_time = self.profile.double_click_time_ms / 1000

    # ---- timing helpers
    def _ms(self, median_ms: float, sigma: float | None = None) -> float:
        return lognormal(self.rng, median_ms, self.profile.timing_sigma if sigma is None else sigma) / 1000

    def think(self, choices: int) -> float:
        p = self.profile
        if not p.think:
            return 0.0
        return min(p.max_think_s, lognormal(self.rng, hick_time(choices, p.hick_a, p.hick_b), p.hick_sigma))

    def _modifier_gaps(self, modifiers: Sequence[str]) -> list[float]:
        return [self._ms(self.profile.modifier_lead_ms) for _ in modifiers]

    def _with_modifiers(self, body: Timeline, modifiers: Sequence[str]) -> Timeline:
        if not modifiers:
            return body
        return _wrap_modifiers(body, modifiers, self._modifier_gaps(modifiers),
                               lag=self._ms(self.profile.modifier_lead_ms))

    # ---- pointer
    def _reach(self, start: Point, aim: Aim, *, drag: bool = False) -> tuple[Timeline, Point]:
        target = aiming.aim_point(aim.rect, aim.point, self.profile, self.rng)
        width = aiming.target_width(aim.rect, start, target, self.profile)
        samples = reach(start, target, width, self.profile, self.rng, drag=drag)
        return Timeline([Event(t, MOVE, x=x, y=y) for t, x, y in samples], drag=drag), target

    def move(self, start, aim):
        return self._reach(start, aim)[0]

    def click(self, start, aim, button, count=1, modifiers=(), hold_ms=0):
        button = MouseButton(button)
        p = self.profile
        path, end = self._reach(start, aim)
        events: list[Event] = []
        t = 0.0
        limit = 0.8 * self.double_click_time
        for i in range(count):
            if i:
                t += min(limit, self._ms(p.double_click_gap_ms))
            events.append(Event(t, DOWN, button=button, click_count=i + 1))
            t += hold_ms / 1000 if hold_ms else self._ms(p.click_hold_ms)
            events.append(Event(t, UP, button=button, click_count=i + 1))
        body = path.then(Timeline(events), gap=self._ms(p.dwell_ms) if path.events else 0.0)
        return self._with_modifiers(body, modifiers)

    def drag(self, start, a, b, button, modifiers=(), *, steps=12, duration=0.3):
        button = MouseButton(button)
        p = self.profile
        to_a, a_end = self._reach(start, a)
        carry, _ = self._reach(a_end, b, drag=True)
        press = Timeline([Event(0.0, DOWN, button=button)])
        release = Timeline([Event(0.0, UP, button=button)])
        body = to_a.then(press, gap=self._ms(p.dwell_ms) if to_a.events else 0.0)
        body = body.then(carry, gap=self._ms(p.click_hold_ms))
        body = body.then(release, gap=self._ms(p.dwell_ms))
        body.drag = True
        return self._with_modifiers(body, modifiers)

    def scroll(self, start, at, dx, dy):
        p = self.profile
        body = self._reach(start, at)[0] if at is not None else Timeline()
        notches: list[tuple[int, int]] = [(0, 1 if dy > 0 else -1)] * abs(int(dy)) + \
                                         [(1 if dx > 0 else -1, 0)] * abs(int(dx))
        events: list[Event] = []
        t = 0.0
        for i, (nx, ny) in enumerate(notches):
            if i:
                t += self._ms(p.scroll_pause_ms) if i % max(1, p.scroll_burst) == 0 else self._ms(p.scroll_notch_ms)
            events.append(Event(t, SCROLL, dx=nx, dy=ny))
        return body.then(Timeline(events), gap=self._ms(p.dwell_ms) if body.events else 0.0)

    # ---- keyboard
    def press(self, key, modifiers=()):
        hold = self._ms(self.profile.key_hold_ms)
        return self._with_modifiers(Timeline([Event(0.0, KEY_DOWN, key=key), Event(hold, KEY_UP, key=key)]),
                                    modifiers)

    def type(self, text):
        p = self.profile
        events: list[Event] = []
        t = 0.0
        prev = ""
        for i, ch in enumerate(text):
            if i:
                gap = lognormal(self.rng, p.keystroke_interval_ms, p.keystroke_sigma) / 1000
                if prev in " \n\t" or ch in " \n\t":
                    gap *= 1.25  # word boundaries are slower
                t += min(gap, 2.0)
            events.append(Event(t, TEXT, text=ch))
            prev = ch
        return Timeline(events)


def make_motor(spec: "Motor | MotorProfile | str | None", *, type_interval: float = 0.0,
               profile: "MotorProfile | str | None" = None) -> Motor:
    """Build a motor.

    * ``"direct"``: exact, instant input. ``None`` means direct unless a ``profile`` is given.
    * ``"advance-movement"``: the advanced motor with ``profile``: a ``MotorProfile``, the name of
      a saved profile, or None for the saved default profile (created on first use). Each session
      gets fresh per-action jitter around the profile's habits.
    * a ``MotorProfile``: the advanced motor, reproducible from the profile's seed.
    * a ready ``Motor``: used as is.
    """
    if isinstance(spec, Motor):
        return spec
    if isinstance(spec, MotorProfile):
        return AdvancedMotor(spec)
    if spec is None and profile is not None:
        spec = "advance-movement"
    if spec is None or spec == "direct":
        if profile is not None:
            raise InvalidArgument("a profile only applies to motor='advance-movement'")
        return DirectMotor(type_interval)
    if spec == "advance-movement":
        from .profiles import DEFAULT, resolve
        motor = AdvancedMotor(resolve(profile), rng=random.Random())
        motor.profile_name = DEFAULT if profile is None else profile if isinstance(profile, str) else None
        return motor
    raise ValueError(f"unknown motor {spec!r}; use 'direct', 'advance-movement', a MotorProfile or a Motor")


__all__ = ["Aim", "DirectMotor", "AdvancedMotor", "Motor", "make_motor"]
