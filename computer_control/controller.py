"""The Controller: the public action API, input modes, route selection and fallback.

Targets
-------
Most actions take a ``target``:

* an element id string from the latest observation (``"e12"`` from the tree, ``"v3"`` visual),
* an ``Element`` from the latest observation,
* an ``(x, y)`` tuple in pixels of the latest observation's screenshot (in hybrid detection ask
  for one with ``observe(screenshot=True)``; by default it is only taken when the tree is thin),
* or, with ``screen=True``, an ``(x, y)`` tuple in raw screen units,
* or a ``Rect`` in screen units: a target region. Pointer actions aim inside it the way they aim
  inside an element's bounds (with the advance-movement motor, off-center within the region).

Stability rules (adapted from DeepSeek Harness)
-----------------------------------------------
* Element ids and screenshot points belong to one observation. Using them after a newer
  observation, or before any, raises ``StaleObservation`` / ``ObservationRequired``.
* An action is dispatched once per route. Only in hybrid action mode does a failed or timed-out
  route fall back to the next one. After a timeout the Controller observes again and finds the
  element by its stable key first, so the fallback never acts on stale state.
* Action modes never leak into each other: background actions use accessibility only (no pointer
  or keyboard input), pixel actions use pointer and keyboard only (no accessibility calls), and
  neither falls back to another route. ``_run`` enforces this for every action.
* Keys and buttons held down with the primitives are released on ``release_all()``,
  on ``close()`` and when a ``with`` block exits.

Motor layer
-----------
Pointer and keyboard routes do not send input directly: the ``motor`` plans a timed sequence of
events (see ``computer_control.motor``), the sequence is checked for valid ordering, then played.
``motor="direct"`` (default) jumps straight to the target; ``motor="advance-movement"``, ``profile="name"`` or a ``MotorProfile``
moves, clicks and types like one person for the whole session.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Sequence

from . import accessibility as ax
from .accessibility import Element, actionable_count, assign_ids
from .backends.base import Backend
from .errors import (AllRoutesFailed, ElementNotFound, InvalidArgument, ObservationRequired,
                     RouteFailed, RouteTimeout, StaleObservation, Unsupported)
from .observation import Observation
from .types import MODIFIERS, ActionResult, Mode, MouseButton, Rect, WindowInfo
from .killswitch import EmergencyStop, KillSwitch, default_kill_switch
from .motor import Aim, Motor, MotorProfile, Timeline, make_motor, play, validate
from .motor.player import Deadline
from .vision import VisualDetector, merge

_GUARDED = {"mouse_move", "mouse_button", "scroll", "key", "type_text", "perform", "focus_window",
            "open_app", "screenshot", "accessibility_tree", "list_windows"}


class _GuardedBackend:
    """Checks the kill switch before every call that reads or changes the desktop."""

    def __init__(self, backend: Backend, switch: KillSwitch) -> None:
        self._backend = backend
        self._switch = switch

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._backend, name)
        if name in _GUARDED and callable(attr):
            def guarded(*args: Any, **kwargs: Any) -> Any:
                self._switch.check()
                return attr(*args, **kwargs)
            return guarded
        return attr

Target = Any  # str | Element | tuple[float, float]

# Which action mode each route belongs to. ``None`` marks OS calls that are neither accessibility
# nor pointer/keyboard input (launching an app, raising a window) and are allowed in every mode.
# Every route name used by the Controller must be listed here.
ROUTE_FAMILY: dict[str, Mode | None] = {
    "accessibility": Mode.BACKGROUND,
    "pointer": Mode.PIXEL,
    "keyboard": Mode.PIXEL,
    "window": None,
    "app": None,
}


DEFAULT_DETECTION = Mode.HYBRID   # perception layer
DEFAULT_ACTION = Mode.PIXEL       # motor layer

# Names accepted by Controller.set_mode for each layer.
LAYERS = {"detection": "detection", "perception": "detection",
          "action": "action", "motor": "action",
          "both": "both", "all": "both"}


def _call_with_timeout(fn: Callable[[], Any], timeout: float | Deadline | None) -> Any:
    """Run ``fn`` with a time limit. A ``Deadline`` can be extended while ``fn`` runs (the motor
    player adds the length of its plan) and is cancelled on timeout so playback stops."""
    deadline = timeout if isinstance(timeout, Deadline) else Deadline(timeout)
    if deadline.end is None:
        return fn()
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # re-raised in the caller's thread
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    started = time.monotonic()
    while thread.is_alive():
        remaining = deadline.remaining()
        if remaining is None or remaining <= 0:
            break
        thread.join(min(remaining, 0.05))
    if thread.is_alive():
        deadline.cancelled.set()
        raise RouteTimeout(f"no result after {time.monotonic() - started:.1f}s; "
                           "input may already have been delivered")
    if "error" in box:
        raise box["error"]
    return box.get("value")


FOCUS_SETTLE = 0.05  # seconds between a focusing click and the typing that follows it


class Controller:
    def __init__(self, backend: Backend | None = None, mode: Mode | str | None = None, *,
                 detection: Mode | str | None = None, action: Mode | str | None = None,
                 detector: VisualDetector | None = None, route_timeout: float | None = 5.0,
                 min_actionable: int = 3, settle_seconds: float = 0.05,
                 type_interval: float = 0.0, kill_switch: KillSwitch | bool = True,
                 motor: Motor | MotorProfile | str | None = None,
                 profile: MotorProfile | str | None = None) -> None:
        if backend is None:
            from .backends import default_backend
            backend = default_backend()
        # Emergency stop: True uses the shared Ctrl+Shift+P switch (listener started for native
        # backends), a KillSwitch uses that one, False disables it.
        if kill_switch is True:
            kill_switch = default_kill_switch()
            if backend.capabilities().platform in ("windows", "macos", "linux"):
                kill_switch.start()
        self.kill_switch: KillSwitch | None = kill_switch or None
        self.raw_backend = backend
        self.backend = _GuardedBackend(backend, self.kill_switch) if self.kill_switch else backend
        # Detection (perception: reading the screen) and action (motor: input) each have their own
        # mode. Defaults: detection hybrid, action pixel. ``mode`` sets both; ``detection`` /
        # ``action`` override one side.
        self.detection_mode = Mode(detection if detection is not None else mode if mode is not None else DEFAULT_DETECTION)
        self.action_mode = Mode(action if action is not None else mode if mode is not None else DEFAULT_ACTION)
        if self.detection_mode is Mode.PIXEL and self.action_mode is Mode.BACKGROUND:
            import warnings
            warnings.warn("pixel detection finds no accessibility elements, so background actions "
                          "will have nothing to act on", stacklevel=2)
        self.detector = detector
        self.route_timeout = route_timeout
        self.min_actionable = min_actionable
        self.settle_seconds = settle_seconds
        self.type_interval = type_interval
        # How pointer and keyboard input is shaped: "direct" (default), "advance-movement", a
        # MotorProfile or a Motor. ``profile`` picks a saved profile by name (implies advance-movement);
        # advance-movement without one uses the saved default profile.
        self.motor: Motor = make_motor(motor, type_interval=type_interval, profile=profile)
        self._deadline: Deadline | None = None
        self.last_timeline: Timeline | None = None
        # Bounds each pointer press aimed at (None for a raw point), for metrics.summarize(targets=...)
        self.click_targets: list[Rect | None] = []
        self.observation: Observation | None = None
        self.log: list[ActionResult] = []
        self._serial = 0
        self._held_keys: list[str] = []
        self._held_buttons: list[MouseButton] = []

    # ------------------------------------------------------------------ lifecycle
    def __enter__(self) -> "Controller":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.release_all()
        finally:
            self.raw_backend.close()

    @property
    def mode(self) -> Mode:
        """The shared mode when detection and action match; setting it changes both."""
        if self.detection_mode is not self.action_mode:
            raise AttributeError("detection and action modes differ; use detection_mode / action_mode")
        return self.action_mode

    @mode.setter
    def mode(self, value: Mode | str) -> None:
        self.detection_mode = self.action_mode = Mode(value)

    @property
    def capabilities(self):
        return self.backend.capabilities()

    # ------------------------------------------------------------------ runtime settings
    def set_mode(self, layer: str, mode: Mode | str) -> dict[str, Any]:
        """Switch one layer's mode at runtime and return the new ``settings()``.

        ``layer``: "detection" / "perception", "action" / "motor", or "both" / "all".
        ``mode``: "background", "pixel" or "hybrid". Takes effect from the next observe() or
        action; held keys and buttons stay held.
        """
        key = LAYERS.get(str(layer).lower())
        if key is None:
            raise InvalidArgument(f"unknown layer {layer!r}; use one of {sorted(LAYERS)}")
        try:
            new = Mode(mode)
        except ValueError:
            raise InvalidArgument(f"unknown mode {mode!r}; use {[m.value for m in Mode]}") from None
        if key in ("detection", "both"):
            self.detection_mode = new
        if key in ("action", "both"):
            self.action_mode = new
        return self.settings()

    def set_motor(self, motor: Motor | MotorProfile | str | None = "direct", *,
                  profile: MotorProfile | str | None = None) -> dict[str, Any]:
        """Switch how input is shaped: ``"direct"``, ``"advance-movement"`` (with ``profile``, a
        saved profile's name, or the saved default), a ``MotorProfile`` or a ``Motor``."""
        self.motor = make_motor(motor, type_interval=self.type_interval, profile=profile)
        return self.settings()

    def load_profile(self, name: str = "default") -> dict[str, Any]:
        """Use the saved behavior profile ``name`` (advance-movement motor)."""
        return self.set_motor("advance-movement", profile=name)

    def create_profile(self, name: str, *, seed: int | None = None, overwrite: bool = False,
                       use: bool = True, **overrides: Any) -> dict[str, Any]:
        """Shuffle a new behavior profile, save it as ``name`` and, with ``use``, switch to it."""
        from .motor.profiles import new_profile
        new_profile(name, seed=seed, overwrite=overwrite, **overrides)
        return self.load_profile(name) if use else self.settings()

    def settings(self) -> dict[str, Any]:
        """Current modes, motor and profile, as plain values (JSON-friendly)."""
        motor = getattr(self.motor, "name", type(self.motor).__name__)
        return {"detection": self.detection_mode.value, "action": self.action_mode.value, "motor": motor,
                "profile": getattr(self.motor, "profile_name", None)}

    # ------------------------------------------------------------------ observation
    def observe(self, window_id: str | None = None, *, screenshot: bool | None = None, tree: bool = True,
                visual: bool | None = None) -> Observation:
        """Take a fresh observation. Element ids and points from earlier observations stop working.

        Detection modes: background reads the accessibility tree only; pixel takes a screenshot and
        runs visual detection, with no tree; hybrid reads the tree first and falls back to a
        screenshot plus visual detection only when the tree is missing or thin (fewer than
        ``min_actionable`` usable controls, see ``accessibility.actionable_count``).

        ``screenshot``: None (default) follows the mode as above, True also takes one when the tree
        is enough (needed for pixel coordinates), False never takes one. ``visual``: None runs the
        visual detector only when needed, True forces it (and the screenshot it reads), False skips
        it. Background detection never takes a screenshot, whatever is asked.
        """
        caps = self.backend.capabilities()
        self._serial += 1
        notes: list[str] = []
        window: WindowInfo | None = None
        if caps.window_list:
            try:
                windows = self.backend.list_windows()
                window = next((w for w in windows if w.window_id == window_id), None) if window_id else \
                    next((w for w in windows if w.focused), None)
            except Exception as exc:  # window info is a nice-to-have
                notes.append(f"window list unavailable: {exc}")

        root: Element | None = None
        elements: dict[str, Element] = {}
        if tree and caps.accessibility and self.detection_mode is not Mode.PIXEL:
            try:
                root = self.backend.accessibility_tree(window_id)
                elements = assign_ids(root, prefix="e")
            except Unsupported as exc:
                notes.append(f"accessibility tree unavailable: {exc}")
            except Exception as exc:
                notes.append(f"accessibility tree failed: {exc}")

        thin = root is None or actionable_count(root) < self.min_actionable
        if screenshot is None:
            want_shot = self.detection_mode is Mode.PIXEL or thin or bool(visual)
        else:
            want_shot = screenshot
        shot = None
        if self.detection_mode is Mode.BACKGROUND:
            if screenshot or visual:
                notes.append("No screenshot: background detection reads the accessibility tree only.")
        elif want_shot and caps.screenshot:
            region = window.bounds if window is not None else None
            shot = self.backend.screenshot(region)
        elif screenshot is None and caps.screenshot:
            notes.append("No screenshot taken: the accessibility tree has enough controls. If what you need "
                         "is not in it, observe again with screenshot=true.")

        visual_elements: list[Element] = []
        if self.detection_mode is Mode.PIXEL:
            need_visual = visual is not False
        else:
            need_visual = visual if visual is not None else thin
        if need_visual and self.detector is not None and shot is not None and self.detection_mode is not Mode.BACKGROUND:
            found = self.detector.detect(shot)
            for e in found:
                if e.bounds is not None:  # pixels -> screen units
                    x, y = shot.to_screen(e.bounds.x, e.bounds.y)
                    e.bounds = Rect(x, y, e.bounds.width / shot.scale, e.bounds.height / shot.scale)
                e.source = "visual"
            visual_elements = merge(list(elements.values()), found)
            for i, e in enumerate(visual_elements, start=1):
                e.id = f"v{i}"
                e.key = f"visual:{e.role}:{e.name}"
                elements[e.id] = e

        self.observation = Observation(serial=self._serial, screenshot=shot, tree=root, elements=elements,
                                       visual=visual_elements, window=window, notes=notes)
        return self.observation

    # ------------------------------------------------------------------ target resolution
    def _require_observation(self) -> Observation:
        if self.observation is None:
            raise ObservationRequired("call observe() before using element ids or screenshot points")
        return self.observation

    def _element(self, target: Target) -> Element | None:
        if isinstance(target, Element):
            obs = self._require_observation()
            if obs.elements.get(target.id) is not target:
                raise StaleObservation(f"element {target.id or target.name!r} is from an older observation")
            return target
        if isinstance(target, str):
            obs = self._require_observation()
            element = obs.element(target)
            if element is None:
                raise ElementNotFound(f"no element {target!r} in observation {obs.serial}; observe again")
            return element
        return None

    def _point(self, target: Target, *, screen: bool = False) -> tuple[float, float] | None:
        """Screen-unit point for a target, or None when it has no bounds."""
        if isinstance(target, Rect):
            return target.center
        element = self._element(target)
        if element is not None:
            return element.bounds.center if element.bounds is not None else None
        if not (isinstance(target, Sequence) and len(target) == 2):
            raise InvalidArgument(f"target must be an element id, Element or (x, y); got {target!r}")
        x, y = float(target[0]), float(target[1])
        if screen:
            return (x, y)
        obs = self._require_observation()
        if obs.screenshot is None:
            raise ObservationRequired("pixel coordinates need an observation with a screenshot; "
                                      "observe with screenshot=true first, or use an element id")
        w, h = obs.screenshot.size
        if not (0 <= x < w and 0 <= y < h):
            raise InvalidArgument(f"({x}, {y}) is outside the {w}x{h} screenshot")
        return obs.screenshot.to_screen(x, y)

    def _refind(self, element: Element) -> Element | None:
        """Observe again and return the element with the same stable key, if it still exists."""
        obs = self.observe(self.observation.window.window_id if self.observation and self.observation.window else None)
        for candidate in obs.elements.values():
            if candidate.key == element.key:
                return candidate
        return None

    # ------------------------------------------------------------------ route runner
    def _run(self, action: str, routes: list[tuple[str, Callable[[Element | None], Any]]],
             element: Element | None = None) -> ActionResult:
        routes = self._mode_routes(routes)
        if not routes:
            raise Unsupported(f"{action} is not possible with {self.action_mode.value} action mode, this target and backend")
        failures: list[tuple[str, Exception]] = []
        current = element
        for name, route in routes:
            try:
                self._deadline = Deadline(self.route_timeout)
                outcome = _call_with_timeout(lambda: route(current), self._deadline)
                if outcome is False:
                    raise RouteFailed("the element did not accept the action")
                result = ActionResult(action=action, ok=True, route=name,
                                      fallbacks=[(r, str(e)) for r, e in failures])
                self.log.append(result)
                if self.settle_seconds:
                    time.sleep(self.settle_seconds)
                return result
            except EmergencyStop:
                self._on_emergency_stop()
                raise
            except (Unsupported, RouteFailed) as exc:
                failures.append((name, exc))
                if isinstance(exc, RouteTimeout) and current is not None:
                    current = self._refind(current)
                    if current is None:
                        failures.append(("refind", ElementNotFound(
                            "target is gone after the timeout; the first route may have worked")))
                        break
        result = ActionResult(action=action, ok=False, fallbacks=[(r, str(e)) for r, e in failures])
        self.log.append(result)
        raise AllRoutesFailed(action, failures)

    def _route_allowed(self, name: str) -> bool:
        family = ROUTE_FAMILY[name]  # KeyError: a new route must be classified first
        return family is None or self.action_mode is Mode.HYBRID or family is self.action_mode

    def _mode_routes(self, routes: list[tuple[str, Callable[[Element | None], Any]]]):
        """Drop routes the action mode forbids; outside hybrid mode keep only the first route,
        so a failure never falls back to another route."""
        allowed = [(name, route) for name, route in routes if self._route_allowed(name)]
        return allowed if self.action_mode is Mode.HYBRID else allowed[:1]

    def _ax_route(self, element: Element | None, action: str | None, value: Any = None):
        if element is None or element.source != "accessibility" or action is None:
            return None
        if self.action_mode is Mode.PIXEL:
            return None
        return lambda el: self.backend.perform(el or element, action, value)

    # ------------------------------------------------------------------ pointer helpers
    def _check_modifiers(self, modifiers: Sequence[str]) -> list[str]:
        mods = [m.lower() for m in modifiers]
        for m in mods:
            if m not in MODIFIERS:
                raise InvalidArgument(f"unknown modifier {m!r}; use {MODIFIERS}")
        return mods

    def _pointer_allowed(self) -> bool:
        return self.action_mode is not Mode.BACKGROUND and self.backend.capabilities().pointer

    def _keyboard_allowed(self) -> bool:
        return self.action_mode is not Mode.BACKGROUND and self.backend.capabilities().keyboard

    def _choices(self) -> int:
        """How many things the person could act on now (for Hick-Hyman thinking time)."""
        if self.observation is None:
            return 1
        return max(1, sum(1 for e in self.observation.elements.values() if e.actions or e.settable))

    def _play(self, timeline: Timeline, *, think: bool = True) -> None:
        """Validate a motor plan against what is held now, then perform it."""
        validate(timeline, held_buttons=self._held_buttons, held_keys=self._held_keys,
                 double_click_time=self.motor.double_click_time)
        if think:
            timeline = timeline.delayed(self.motor.think(self._choices()))
        self.last_timeline = timeline  # for logging and movement statistics
        play(timeline, self.backend, self.raw_backend, kill_switch=self.kill_switch, deadline=self._deadline)

    def _start(self) -> tuple[float, float]:
        return self.backend.cursor_position()

    def _aim(self, el: Element | None, target: Target, screen: bool = False) -> Aim:
        """Point and bounds to aim at: the element's bounds when known, else the exact point."""
        if el is not None and el.bounds is not None:
            return Aim(el.bounds.center, el.bounds)
        if isinstance(target, Rect):
            return Aim(target.center, target)
        point = self._point(target, screen=screen)
        if point is None:
            raise Unsupported("target has no on-screen bounds")
        element = self._element(target)
        return Aim(point, element.bounds if element is not None else None)

    def _pointer_click(self, aim: Aim, button: MouseButton, count: int,
                       modifiers: Sequence[str], hold_ms: int) -> None:
        self._play(self._plan_click(aim, button, count, modifiers, hold_ms))

    def _plan_click(self, aim: Aim, button: MouseButton = MouseButton.LEFT, count: int = 1,
                    modifiers: Sequence[str] = (), hold_ms: int = 0) -> Timeline:
        self.click_targets.extend([aim.rect] * count)
        return self.motor.click(self._start(), aim, button, count, modifiers, hold_ms)

    # ------------------------------------------------------------------ mouse actions
    def click(self, target: Target, *, button: MouseButton | str = MouseButton.LEFT, count: int = 1,
              modifiers: Sequence[str] = (), hold_ms: int = 0, screen: bool = False) -> ActionResult:
        """Click an element or point. In hybrid mode an element's default accessibility action
        is tried first and the pointer is the fallback."""
        button = MouseButton(button)
        if count not in (1, 2, 3):
            raise InvalidArgument("count must be 1, 2 or 3")
        mods = self._check_modifiers(modifiers)
        element = self._element(target)
        routes: list[tuple[str, Callable]] = []
        plain = count == 1 and not mods and not hold_ms
        if plain and button is MouseButton.LEFT:
            r = self._ax_route(element, element.default_action if element else None)
            if r:
                routes.append(("accessibility", r))
        if plain and button is MouseButton.RIGHT and element is not None and ax.SHOW_MENU in element.actions:
            r = self._ax_route(element, ax.SHOW_MENU)
            if r:
                routes.append(("accessibility", r))
        if self._pointer_allowed():
            def pointer(el: Element | None) -> None:
                self._pointer_click(self._aim(el, target, screen), button, count, mods, hold_ms)
            routes.append(("pointer", pointer))
        name = {1: "click", 2: "double_click", 3: "triple_click"}[count]
        if button is not MouseButton.LEFT:
            name = f"{button.value}_{name}"
        return self._run(name, routes, element)

    def double_click(self, target: Target, **kw) -> ActionResult:
        return self.click(target, count=2, **kw)

    def right_click(self, target: Target, **kw) -> ActionResult:
        return self.click(target, button=MouseButton.RIGHT, **kw)

    def middle_click(self, target: Target, **kw) -> ActionResult:
        return self.click(target, button=MouseButton.MIDDLE, **kw)

    def hover(self, target: Target, *, screen: bool = False) -> ActionResult:
        if not self._pointer_allowed():
            raise Unsupported(f"hover needs pointer input, not available in {self.action_mode.value} action mode")
        aim = self._aim(None, target, screen)
        return self._run("hover", [("pointer", lambda el: self._play(self.motor.move(self._start(), aim)))])

    def drag(self, start: Target, end: Target, *, button: MouseButton | str = MouseButton.LEFT,
             modifiers: Sequence[str] = (), steps: int = 12, duration: float = 0.3,
             screen: bool = False) -> ActionResult:
        if not self._pointer_allowed():
            raise Unsupported(f"drag needs pointer input, not available in {self.action_mode.value} action mode")
        button = MouseButton(button)
        mods = self._check_modifiers(modifiers)
        a, b = self._aim(None, start, screen), self._aim(None, end, screen)

        def go(_: Element | None) -> None:
            self._play(self.motor.drag(self._start(), a, b, button, mods, steps=steps, duration=duration))
        return self._run("drag", [("pointer", go)])

    def scroll(self, dy: int = 0, dx: int = 0, *, at: Target | None = None, screen: bool = False) -> ActionResult:
        """Scroll by lines. Positive ``dy`` scrolls up (reveals content above)."""
        if not self._pointer_allowed():
            raise Unsupported(f"scroll needs pointer input, not available in {self.action_mode.value} action mode")
        if not dx and not dy:
            raise InvalidArgument("dx or dy must be nonzero")
        aim = self._aim(None, at, screen) if at is not None else None

        def go(_: Element | None) -> None:
            self._play(self.motor.scroll(self._start(), aim, int(dx), int(dy)))
        return self._run("scroll", [("pointer", go)])

    # ------------------------------------------------------------------ mouse primitives
    def mouse_move(self, target: Target, *, screen: bool = False) -> ActionResult:
        return self.hover(target, screen=screen)

    def mouse_down(self, button: MouseButton | str = MouseButton.LEFT) -> ActionResult:
        if not self._pointer_allowed():
            raise Unsupported(f"mouse_down needs pointer input, not available in {self.action_mode.value} action mode")
        button = MouseButton(button)

        def go(_: Element | None) -> None:
            self._play(self.motor.button(button, True), think=False)
            self._held_buttons.append(button)
        return self._run("mouse_down", [("pointer", go)])

    def mouse_up(self, button: MouseButton | str = MouseButton.LEFT) -> ActionResult:
        if not self._pointer_allowed():
            raise Unsupported(f"mouse_up needs pointer input, not available in {self.action_mode.value} action mode")
        button = MouseButton(button)

        def go(_: Element | None) -> None:
            if button in self._held_buttons:
                self._play(self.motor.button(button, False), think=False)
            else:  # not ours to validate against; send it as asked
                self.backend.mouse_button(button, False)
            if button in self._held_buttons:
                self._held_buttons.remove(button)
        return self._run("mouse_up", [("pointer", go)])

    def cursor_position(self) -> tuple[float, float]:
        return self.backend.cursor_position()

    # ------------------------------------------------------------------ keyboard
    def press(self, key: str, modifiers: Sequence[str] = ()) -> ActionResult:
        """Press and release one key while holding ``modifiers``: press('tab', ['shift'])."""
        if not self._keyboard_allowed():
            raise Unsupported(f"press needs keyboard input, not available in {self.action_mode.value} action mode")
        mods = self._check_modifiers(modifiers)

        def go(_: Element | None) -> None:
            self._play(self.motor.press(key, mods))
        return self._run("press", [("keyboard", go)])

    def hotkey(self, *keys: str) -> ActionResult:
        """Press keys in order and release them in reverse: hotkey('ctrl', 'c')."""
        if not keys:
            raise InvalidArgument("hotkey needs at least one key")
        *mods, last = keys
        return self.press(last, mods)

    def key_down(self, key: str) -> ActionResult:
        if not self._keyboard_allowed():
            raise Unsupported(f"key_down needs keyboard input, not available in {self.action_mode.value} action mode")

        def go(_: Element | None) -> None:
            self._play(self.motor.key(key, True), think=False)
            self._held_keys.append(key)
        return self._run("key_down", [("keyboard", go)])

    def key_up(self, key: str) -> ActionResult:
        if not self._keyboard_allowed():
            raise Unsupported(f"key_up needs keyboard input, not available in {self.action_mode.value} action mode")

        def go(_: Element | None) -> None:
            if key in self._held_keys:
                self._play(self.motor.key(key, False), think=False)
            else:
                self.backend.key(key, False)
            if key in self._held_keys:
                self._held_keys.remove(key)
        return self._run("key_up", [("keyboard", go)])

    def type_text(self, text: str, target: Target | None = None) -> ActionResult:
        """Type text. With a ``target`` the text goes into that control: in background and hybrid
        mode by setting its value (replacing it), otherwise by clicking it and typing."""
        element = self._element(target) if target is not None else None
        routes: list[tuple[str, Callable]] = []
        if element is not None and element.settable:
            r = self._ax_route(element, ax.SET_VALUE, text)
            if r:
                routes.append(("accessibility", r))
        if self._keyboard_allowed():
            def keyboard(el: Element | None) -> None:
                plan = Timeline()
                if target is not None:
                    plan = self._plan_click(self._aim(el, target))
                # After the focusing click, give the app a moment to move keyboard focus: with no
                # gap, some toolkits (GTK on X11) still route the first keystrokes elsewhere.
                gap = max(self.motor.think(1), FOCUS_SETTLE) if plan.events else 0.0
                plan = plan.then(self.motor.type(text), gap=gap)
                self._play(plan)
            routes.append(("keyboard", keyboard))
        return self._run("type_text", routes, element)

    def paste(self, text: str) -> ActionResult:
        """Put ``text`` on the clipboard and send the platform paste shortcut."""
        import sys
        if not self._keyboard_allowed():
            raise Unsupported(f"paste needs keyboard input, not available in {self.action_mode.value} action mode")
        from .clipboard import set_clipboard
        set_clipboard(text)
        return self.press("v", ["cmd" if sys.platform == "darwin" else "ctrl"])

    # ------------------------------------------------------------------ accessibility actions
    def set_value(self, target: Target, value: Any) -> ActionResult:
        """Set a control's value directly (text fields, sliders, checkboxes)."""
        element = self._element(target)
        if element is None:
            raise InvalidArgument("set_value needs an element target")
        routes: list[tuple[str, Callable]] = []
        r = self._ax_route(element, ax.SET_VALUE, value)
        if r:
            routes.append(("accessibility", r))
        if self._keyboard_allowed() and isinstance(value, str):
            import sys
            select_all = "cmd" if sys.platform == "darwin" else "ctrl"

            def keyboard(el: Element | None) -> None:
                current = el or element
                if current.bounds is None:
                    raise Unsupported("target has no on-screen bounds to focus")
                plan = self._plan_click(Aim(current.bounds.center, current.bounds))
                plan = plan.then(self.motor.press("a", [select_all]), gap=self.motor.think(1))
                plan = plan.then(self.motor.type(value), gap=self.motor.think(1))
                self._play(plan)
            routes.append(("keyboard", keyboard))
        return self._run("set_value", routes, element)

    def invoke(self, target: Target, action: str = ax.PRESS, value: Any = None) -> ActionResult:
        """Run a named accessibility action (press, toggle, expand, collapse, select, focus,
        show_menu). Never moves the pointer. Not available in pixel action mode."""
        element = self._element(target)
        if element is None:
            raise InvalidArgument("invoke needs an element target")
        r = self._ax_route(element, action, value)
        return self._run(f"invoke:{action}", [("accessibility", r)] if r else [], element)

    # ------------------------------------------------------------------ windows and apps
    def list_windows(self) -> list[WindowInfo]:
        return self.backend.list_windows()

    def focus_window(self, window_id: str) -> ActionResult:
        """Bring a window to the front with the OS window manager. Backend helpers that need
        input are limited by the action mode: no keyboard in background mode (the Windows Alt
        unlock), no accessibility in pixel mode (the macOS AXRaise)."""
        keyboard = self.action_mode is not Mode.BACKGROUND
        accessibility = self.action_mode is not Mode.PIXEL
        return self._run("focus_window", [("window", lambda el: self.backend.focus_window(
            window_id, keyboard=keyboard, accessibility=accessibility))])

    def open_app(self, name: str) -> ActionResult:
        return self._run("open_app", [("app", lambda el: self.backend.open_app(name))])

    def screen_size(self) -> tuple[float, float]:
        return self.backend.screen_size()

    def screenshot(self):
        """A screenshot without replacing the current observation."""
        return self.backend.screenshot()

    def wait(self, seconds: float) -> ActionResult:
        seconds = max(0.0, min(float(seconds), 60.0))
        if self.kill_switch is not None:
            if self.kill_switch.wait(seconds):
                self.kill_switch.check()
        else:
            time.sleep(seconds)
        result = ActionResult(action="wait", ok=True, route="timer", detail=f"{seconds}s")
        self.log.append(result)
        return result

    # ------------------------------------------------------------------ cleanup
    def _on_emergency_stop(self) -> None:
        try:
            self.release_all()
        except Exception:
            pass
        self.log.append(ActionResult(action="emergency_stop", ok=True, route="kill_switch"))

    def release_all(self) -> None:
        """Release held keys and buttons in reverse order."""
        errors: list[Exception] = []
        while self._held_buttons:
            b = self._held_buttons.pop()
            try:
                self.raw_backend.mouse_button(b, False)
            except Exception as exc:
                errors.append(exc)
        while self._held_keys:
            k = self._held_keys.pop()
            try:
                self.raw_backend.key(k, False)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise RouteFailed(f"releasing held input failed: {errors}")

    @property
    def held_inputs(self) -> dict[str, list[str]]:
        return {"keys": list(self._held_keys), "buttons": [b.value for b in self._held_buttons]}
