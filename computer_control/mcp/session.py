"""The state behind the MCP server: one Controller, its latest observation and the image scale.

Kept free of the MCP SDK so it can be tested (and reused by other front ends) on its own. Every
method takes the session lock, so tool calls that arrive together run one at a time, and every
method checks the Ctrl+Shift+P emergency stop first.

Coordinates: ``observe`` may shrink the screenshot before sending it (``max_image_edge``). Points
the client sends back (``x``/``y``) are pixels of that image; the session maps them to pixels of
the full screenshot before handing them to the Controller.
"""

from __future__ import annotations

import io
import json
import threading
from typing import Any, Callable

from PIL import Image

from ..controller import Controller
from ..errors import ComputerControlError, InvalidArgument
from ..killswitch import EmergencyStop
from ..observation import Observation

STOPPED = ("Emergency stop (Ctrl+Shift+P) is active: computer control is halted. Input stays blocked "
           "until the user restarts the computer_control MCP server.")


class Session:
    def __init__(self, controller: Controller, *, max_image_edge: int | None = 1568, allow_agent: bool = True,
                 adapter_factory: Callable[[str | None], Any] | None = None) -> None:
        self.controller = controller
        self.max_image_edge = max_image_edge
        self.allow_agent = allow_agent
        self.adapter_factory = adapter_factory
        self._lock = threading.RLock()
        # Size of the image last sent for the current observation (None: no screenshot sent).
        self._sent_size: tuple[int, int] | None = None

    # ------------------------------------------------------------------ guards
    def _check_stop(self) -> None:
        switch = self.controller.kill_switch
        if switch is not None and switch.tripped:
            raise EmergencyStop(STOPPED)

    def _call(self, fn: Callable[[], Any]) -> Any:
        with self._lock:
            self._check_stop()
            try:
                return fn()
            except EmergencyStop as exc:
                raise EmergencyStop(STOPPED) from exc

    # ------------------------------------------------------------------ coordinates
    def _to_shot(self, x: float, y: float) -> tuple[float, float]:
        """Pixels of the image the client saw -> pixels of the controller's screenshot."""
        obs = self.controller.observation
        shot = obs.screenshot if obs else None
        if shot is None or self._sent_size is None:
            return (x, y)
        w, h = shot.size
        sw, sh = self._sent_size
        return (min(x * w / sw, w - 1), min(y * h / sh, h - 1))

    def target(self, element_id: str | None = None, x: float | None = None, y: float | None = None) -> Any:
        if element_id:
            return element_id
        if x is not None and y is not None:
            return self._to_shot(float(x), float(y))
        raise InvalidArgument("give element_id, or x and y in pixels of the latest observe() image")

    def _image(self, obs: Observation) -> Image.Image | None:
        self._sent_size = None
        if obs.screenshot is None:
            return None
        image = obs.screenshot.image
        w, h = image.size
        edge = self.max_image_edge
        if edge and max(w, h) > edge:
            f = edge / max(w, h)
            image = image.resize((max(1, round(w * f)), max(1, round(h * f))))
        self._sent_size = image.size
        return image.convert("RGB") if image.mode not in ("RGB", "L") else image

    # ------------------------------------------------------------------ observation
    def observe(self, window_id: str | None = None, *, visual: bool | None = None,
                screenshot: bool | None = None, tree: bool = True) -> tuple[str, bytes | None]:
        """Observe and return (text, PNG bytes or None)."""
        def go() -> tuple[str, bytes | None]:
            cc = self.controller
            obs = cc.observe(window_id, screenshot=screenshot, tree=tree, visual=visual)
            image = self._image(obs)
            text = obs.describe()
            if image is not None and obs.screenshot is not None and image.size != obs.screenshot.size:
                w, h = obs.screenshot.size
                text = text.replace(f"Screenshot: {w}x{h} pixels",
                                    f"Screenshot: {image.size[0]}x{image.size[1]} pixels")
            s = cc.settings()
            head = (f"Observation {obs.serial} (detection={s['detection']}, action={s['action']}, "
                    f"motor={s['motor']}{', profile=' + s['profile'] if s.get('profile') else ''})")
            png = None
            if image is not None:
                buf = io.BytesIO()
                image.save(buf, format="PNG")  # optimize=True is about 5x slower for ~1% smaller files
                png = buf.getvalue()
            return f"{head}\n{text}", png
        return self._call(go)

    # ------------------------------------------------------------------ actions
    def act(self, name: str, *args: Any, **kwargs: Any) -> str:
        """Run a Controller action by name and return its one-line summary."""
        def go() -> str:
            result = getattr(self.controller, name)(*args, **kwargs)
            return result.summary() if hasattr(result, "summary") else json.dumps(result)
        return self._call(go)

    def call(self, fn: Callable[[Controller], Any]) -> Any:
        """Run ``fn(controller)`` under the lock and the emergency-stop check."""
        return self._call(lambda: fn(self.controller))

    # ------------------------------------------------------------------ status (works while stopped)
    def status(self) -> dict[str, Any]:
        with self._lock:
            cc = self.controller
            caps = cc.capabilities
            switch = cc.kill_switch
            return {
                **cc.settings(),
                "platform": caps.platform,
                "capabilities": {"pointer": caps.pointer, "keyboard": caps.keyboard, "screenshot": caps.screenshot,
                                 "accessibility": caps.accessibility, "window_list": caps.window_list},
                "permissions": dict(caps.permissions),
                "emergency_stop": {"hotkey": "Ctrl+Shift+P", "enabled": switch is not None,
                                   "listening": bool(switch and switch.listening),
                                   "tripped": bool(switch and switch.tripped)},
                "held_inputs": cc.held_inputs,
                "agent_enabled": self.allow_agent,
            }

    # ------------------------------------------------------------------ agent mode
    def run_task(self, goal: str, *, provider: str | None = None, max_turns: int = 30,
                 max_seconds: float = 600.0) -> dict[str, Any]:
        if not self.allow_agent:
            raise InvalidArgument("agent mode is disabled on this server (started with --no-agent)")

        def go() -> dict[str, Any]:
            from ..agent import Agent
            if self.adapter_factory is not None:
                model = self.adapter_factory(provider)
            else:
                from ..generation import load_adapter
                model = load_adapter(provider)
            result = Agent(self.controller, model, max_turns=max_turns, max_seconds=max_seconds).run(goal)
            # The agent observed on its own; the client's coordinates no longer apply.
            self._sent_size = None
            return {"success": result.success, "summary": result.summary, "turns": result.turns,
                    "steps": [{"tool": s.call.name, "arguments": s.call.arguments, "ok": s.ok, "output": s.output}
                              for s in result.steps],
                    "usage": result.usage}
        return self._call(go)

    def close(self) -> None:
        with self._lock:
            self.controller.close()


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, ComputerControlError):
        return str(exc)  # already starts with the error code
    return f"{type(exc).__name__}: {exc}"
