"""Natural-language mode: a model plans and runs actions in an observe, act, verify loop.

    from computer_control import Agent, Controller

    result = Agent(Controller()).run("Open System Settings and turn on dark mode")  # DeepSeek by default
    print(result.success, result.summary)

Each step the model sees the current observation (accessibility tree and/or screenshot,
depending on the detection mode; hybrid adds the screenshot only when the tree is thin or the model
asks for it), picks actions as tool calls, and the Agent runs them through the
Controller, observes again and returns the new state with the results.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .controller import Controller
from .errors import ComputerControlError
from .killswitch import EmergencyStop
from .generation.base import (GenerationAdapter, GenerationRequest, ImagePart, Message, TextPart, ToolCall,
                              ToolResult, ToolSpec)
from .observation import Observation
from .types import Mode

_TARGET = {
    "element_id": {"type": "string", "description": "Element id from the latest observation, e.g. e12 or v3."},
    "x": {"type": "number", "description": "X in pixels of the latest screenshot (when no element_id)."},
    "y": {"type": "number", "description": "Y in pixels of the latest screenshot (when no element_id)."},
}


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


TOOLS = [
    ToolSpec("click", "Click an element or a point. Prefer element ids. count=2 double-clicks.", _schema({
        **_TARGET,
        "button": {"type": "string", "enum": ["left", "right", "middle"]},
        "count": {"type": "integer", "enum": [1, 2, 3]},
        "modifiers": {"type": "array", "items": {"type": "string", "enum": ["shift", "ctrl", "alt", "cmd"]}},
    })),
    ToolSpec("type_text", "Type text. With element_id, the text replaces that field's content; "
             "without it, text goes to the focused control.", _schema({
                 "text": {"type": "string"}, "element_id": _TARGET["element_id"]}, ["text"])),
    ToolSpec("set_value", "Set a control's value directly (text field, slider, checkbox).", _schema({
        "element_id": _TARGET["element_id"], "value": {"type": ["string", "number", "boolean"]}},
        ["element_id", "value"])),
    ToolSpec("invoke", "Run an accessibility action on an element without moving the pointer.", _schema({
        "element_id": _TARGET["element_id"],
        "action": {"type": "string", "enum": ["press", "toggle", "expand", "collapse", "select", "focus", "show_menu"]},
    }, ["element_id", "action"])),
    ToolSpec("press", "Press one key with optional modifiers, e.g. key='s', modifiers=['cmd'].", _schema({
        "key": {"type": "string", "description": "a-z, 0-9, enter, tab, esc, space, backspace, delete, up, "
                                                 "down, left, right, home, end, pageup, pagedown, f1-f12"},
        "modifiers": {"type": "array", "items": {"type": "string", "enum": ["shift", "ctrl", "alt", "cmd"]}},
    }, ["key"])),
    ToolSpec("scroll", "Scroll by lines at a point or element. Positive dy scrolls up.", _schema({
        **_TARGET, "dy": {"type": "integer"}, "dx": {"type": "integer"}})),
    ToolSpec("drag", "Drag from one screenshot point to another.", _schema({
        "from_x": {"type": "number"}, "from_y": {"type": "number"},
        "to_x": {"type": "number"}, "to_y": {"type": "number"}}, ["from_x", "from_y", "to_x", "to_y"])),
    ToolSpec("hover", "Move the pointer over an element or point.", _schema(dict(_TARGET))),
    ToolSpec("open_app", "Open or switch to an application by name.", _schema({"name": {"type": "string"}}, ["name"])),
    ToolSpec("list_windows", "List open windows with their ids.", _schema({})),
    ToolSpec("focus_window", "Bring a window to the front.", _schema({"window_id": {"type": "string"}}, ["window_id"])),
    ToolSpec("observe", "Observe again. screenshot=true adds a screenshot: slower, so only when the "
             "accessibility tree lacks what you need. visual=true also runs visual detection for controls "
             "the tree misses.", _schema({"screenshot": {"type": "boolean"}, "visual": {"type": "boolean"},
                                                    "window_id": {"type": "string"}})),
    ToolSpec("wait", "Wait for the UI to settle.", _schema({"seconds": {"type": "number"}}, ["seconds"])),
    ToolSpec("done", "Finish. Call when the goal is reached or cannot be reached.", _schema({
        "success": {"type": "boolean"}, "summary": {"type": "string"}}, ["success", "summary"])),
]

SYSTEM = """You operate a {platform} computer to reach the user's goal, using the tools provided.

Detection mode: {detection}. {detection_note}
Action mode: {action}. {action_note}

Each observation gives an accessibility tree of the focused window, where every line starts with an
element id like [e12], a screenshot, or both, depending on the detection mode. Prefer element ids over
coordinates. When you must use coordinates, give pixels of the latest screenshot. Ids and coordinates are
valid only for the latest observation; every action result includes a fresh one.

Work step by step: act, then check the new observation to confirm the effect before moving on. If an
action fails, read the error and try another way. Call done with success=false if the goal can't be
reached, and explain why."""

DETECTION_NOTES = {
    Mode.BACKGROUND: "You get the accessibility tree only, no screenshot; target elements by id.",
    Mode.PIXEL: "You get a screenshot and visually detected elements, no accessibility tree.",
    Mode.HYBRID: ("You get the accessibility tree first; a screenshot is added only when the tree is missing or "
                  "thin. Work from the tree, which is faster. Only if what you need is not in it (canvas, images, "
                  "unlabelled controls), call observe with screenshot=true. To see the effect of an action in a "
                  "screenshot, call that observe in the same turn, after the action."),
}
ACTION_NOTES = {
    Mode.BACKGROUND: "Only accessibility actions work: no pointer, keyboard or coordinates.",
    Mode.PIXEL: "Only pointer and keyboard input; element targets are clicked at their centre.",
    Mode.HYBRID: "Accessibility actions are tried first and pointer or keyboard input is the fallback.",
}


@dataclass
class AgentStep:
    call: ToolCall
    ok: bool
    output: str


@dataclass
class AgentResult:
    success: bool
    summary: str
    steps: list[AgentStep] = field(default_factory=list)
    turns: int = 0
    usage: dict[str, int] = field(default_factory=dict)


class Agent:
    def __init__(self, controller: Controller, model: GenerationAdapter | None = None, *, max_turns: int = 30,
                 max_seconds: float = 600.0, confirm: Callable[[ToolCall], bool] | None = None,
                 dry_run: bool = False, on_step: Callable[[AgentStep], None] | None = None) -> None:
        self.controller = controller
        if model is None:
            from .generation import default_adapter
            model = default_adapter()
        self.model = model
        self.max_turns = max_turns
        self.max_seconds = max_seconds
        self.confirm = confirm
        self.dry_run = dry_run
        self.on_step = on_step
        self._sent_size: tuple[int, int] | None = None

    # ------------------------------------------------------------------ observation -> prompt parts
    def _observation_parts(self, obs: Observation) -> list:
        parts: list = []
        self._sent_size = None
        if obs.screenshot is not None:
            w, h = obs.screenshot.size
            sw, sh = self.model.image_size(w, h)
            image = obs.screenshot.image if (sw, sh) == (w, h) else obs.screenshot.image.resize((sw, sh))
            self._sent_size = (sw, sh)
            parts.append(ImagePart(image))
        text = obs.describe()
        if self._sent_size is not None:
            text = text.replace(f"Screenshot: {obs.screenshot.size[0]}x{obs.screenshot.size[1]}",
                                f"Screenshot: {self._sent_size[0]}x{self._sent_size[1]}")
        parts.append(TextPart(f"Observation {obs.serial}:\n{text}"))
        return parts

    def _to_shot(self, x: float, y: float) -> tuple[float, float]:
        """Model pixels (image it was sent) -> pixels of the controller's screenshot."""
        shot = self.controller.observation.screenshot if self.controller.observation else None
        if shot is None or self._sent_size is None:
            return (x, y)
        w, h = shot.size
        sw, sh = self._sent_size
        return (min(x * w / sw, w - 1), min(y * h / sh, h - 1))

    def _target(self, args: dict[str, Any]) -> Any:
        if args.get("element_id"):
            return args["element_id"]
        if "x" in args and "y" in args:
            return self._to_shot(float(args["x"]), float(args["y"]))
        raise ComputerControlError("give element_id or x and y", code="INVALID_ARGUMENT")

    # ------------------------------------------------------------------ tool execution
    def _execute(self, call: ToolCall) -> str:
        cc, a = self.controller, call.arguments
        name = call.name
        if name == "click":
            return cc.click(self._target(a), button=a.get("button", "left"), count=int(a.get("count", 1)),
                            modifiers=a.get("modifiers", [])).summary()
        if name == "type_text":
            return cc.type_text(a["text"], a.get("element_id")).summary()
        if name == "set_value":
            return cc.set_value(a["element_id"], a["value"]).summary()
        if name == "invoke":
            return cc.invoke(a["element_id"], a["action"]).summary()
        if name == "press":
            return cc.press(a["key"], a.get("modifiers", [])).summary()
        if name == "scroll":
            at = self._target(a) if (a.get("element_id") or "x" in a) else None
            return cc.scroll(int(a.get("dy", 0)), int(a.get("dx", 0)), at=at).summary()
        if name == "drag":
            return cc.drag(self._to_shot(a["from_x"], a["from_y"]), self._to_shot(a["to_x"], a["to_y"])).summary()
        if name == "hover":
            return cc.hover(self._target(a)).summary()
        if name == "open_app":
            return cc.open_app(a["name"]).summary()
        if name == "list_windows":
            return json.dumps([{"window_id": w.window_id, "app": w.app_name, "title": w.title, "focused": w.focused}
                               for w in cc.list_windows()])
        if name == "focus_window":
            return cc.focus_window(a["window_id"]).summary()
        if name == "observe":
            return "observing"
        if name == "wait":
            return cc.wait(float(a["seconds"])).summary()
        raise ComputerControlError(f"unknown tool {name!r}", code="INVALID_ARGUMENT")

    # ------------------------------------------------------------------ loop
    def run(self, goal: str) -> AgentResult:
        cc = self.controller
        caps = cc.capabilities
        system = SYSTEM.format(platform=caps.platform, detection=cc.detection_mode.value,
                               detection_note=DETECTION_NOTES[cc.detection_mode], action=cc.action_mode.value,
                               action_note=ACTION_NOTES[cc.action_mode])
        tools = [t for t in TOOLS
                 if not (cc.action_mode is Mode.BACKGROUND and t.name in ("drag", "hover", "scroll", "press"))
                 and not (cc.action_mode is Mode.PIXEL and t.name == "invoke")]
        obs = cc.observe()
        messages = [Message("user", [TextPart(f"Goal: {goal}")] + self._observation_parts(obs))]
        result = AgentResult(success=False, summary="")
        started = time.monotonic()

        for turn in range(1, self.max_turns + 1):
            result.turns = turn
            if time.monotonic() - started > self.max_seconds:
                result.summary = f"stopped: time limit of {self.max_seconds:.0f}s reached"
                return result
            if cc.kill_switch is not None and cc.kill_switch.tripped:
                result.summary = "stopped by the emergency hotkey (Ctrl+Shift+P)"
                return result
            reply = self.model.generate(GenerationRequest(messages=messages, system=system, tools=tools))
            for k, v in reply.usage.items():
                result.usage[k] = result.usage.get(k, 0) + v
            messages.append(reply.message)
            if not reply.tool_calls:
                result.summary = reply.text or "the model stopped without calling done"
                return result

            tool_results: list[ToolResult] = []
            screenshot, visual, window_id, finished = None, None, None, None
            for call in reply.tool_calls:
                if call.name == "done":
                    finished = call
                    tool_results.append(ToolResult(call.id, [TextPart("ok")]))
                    continue
                if call.name == "observe":
                    screenshot = call.arguments.get("screenshot") or None  # false means "not needed": keep the fallback
                    visual = call.arguments.get("visual")
                    window_id = call.arguments.get("window_id")
                if self.confirm is not None and call.name not in ("observe", "list_windows", "wait") \
                        and not self.confirm(call):
                    step = AgentStep(call, False, "declined by the user")
                elif self.dry_run and call.name not in ("observe", "list_windows", "wait"):
                    step = AgentStep(call, True, f"dry run: {call.name} {call.arguments} not performed")
                else:
                    try:
                        step = AgentStep(call, True, self._execute(call))
                    except EmergencyStop as exc:
                        result.steps.append(AgentStep(call, False, str(exc)))
                        result.summary = "stopped by the emergency hotkey (Ctrl+Shift+P)"
                        return result
                    except ComputerControlError as exc:
                        step = AgentStep(call, False, str(exc))
                    except Exception as exc:  # backend crash: report it to the model, keep going
                        step = AgentStep(call, False, f"{type(exc).__name__}: {exc}")
                result.steps.append(step)
                if self.on_step:
                    self.on_step(step)
                tool_results.append(ToolResult(call.id, [TextPart(step.output)], is_error=not step.ok))

            if finished is not None:
                result.success = bool(finished.arguments.get("success"))
                result.summary = str(finished.arguments.get("summary", ""))
                messages.append(Message("user", list(tool_results)))
                return result

            try:
                obs = cc.observe(window_id, screenshot=screenshot, visual=visual)
            except EmergencyStop:
                result.summary = "stopped by the emergency hotkey (Ctrl+Shift+P)"
                return result
            tool_results[-1].content.extend(self._observation_parts(obs))
            messages.append(Message("user", list(tool_results)))

        result.summary = f"stopped: {self.max_turns} turns without finishing"
        return result
