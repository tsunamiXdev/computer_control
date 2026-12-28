"""MCP tools for computer_control, on the official MCP Python SDK (``pip install computer_control[mcp]``).

``build_server(session)`` returns an ``MCPServer`` whose tools drive one Controller. Typical loop
for a client model: ``observe`` -> act with element ids (or x/y pixels of the observe image) ->
``observe`` again to check the effect.
"""

from __future__ import annotations

import functools
import json
from typing import Annotated, Any, Callable, Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from .. import __version__
from ..motor.profiles import list_profiles as _list_profiles
from ..motor.profiles import load_profile as _read_profile
from ..motor.profiles import default_profile, profiles_dir
from .session import Session, describe_error

INSTRUCTIONS = """Controls this computer's mouse, keyboard and apps through computer_control (CCM).

Work in a loop: call observe, act, then observe again to confirm the effect. Target elements by the
ids in the observation's accessibility tree (e.g. e12, or v3 for visually detected ones). In hybrid
detection (the default) observe reads the tree first, which is fast, and adds a screenshot only when
the tree is missing or thin. Leave screenshot unset; pass screenshot=true only when what you need is
not in the tree (canvas, images, unlabelled controls). When you must use coordinates, give x/y in
pixels of the latest observe image. Ids and coordinates are valid only for the latest observation.

Two layers each have a mode (background, pixel or hybrid): detection decides how the screen is read,
action decides how input is sent. For action, background acts through accessibility only,
pixel only through the real pointer and keyboard, hybrid tries accessibility first and falls back to pointer/keyboard.
Use get_status / set_mode to see or change them. set_motor / load_profile / create_profile choose how
pointer and keyboard input moves (direct, or advance-movement with a saved behavior profile).

The user can press Ctrl+Shift+P at any time to stop all control; after that every tool fails until
the user restarts this server. Do not try to work around it."""

Layer = Literal["detection", "perception", "action", "motor", "both", "all"]
ModeName = Literal["background", "pixel", "hybrid"]
Button = Literal["left", "right", "middle"]
Modifier = Literal["shift", "ctrl", "alt", "cmd", "win", "fn"]

ElementId = Annotated[str | None, Field(description="Element id from the latest observation, e.g. e12 or v3.")]
X = Annotated[float | None, Field(description="X in pixels of the latest observe image (when no element_id).")]
Y = Annotated[float | None, Field(description="Y in pixels of the latest observe image (when no element_id).")]

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
INPUT = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
CONFIG = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _safe(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Report library errors (bad target, unsupported in this mode, emergency stop...) to the
    model as tool errors with a readable message instead of a generic crash."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(describe_error(exc)) from exc
    return wrapper


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, default=str)


def build_server(session: Session, *, name: str = "computer_control") -> MCPServer:
    server = MCPServer(name=name, title="computer_control (CCM)", version=__version__, instructions=INSTRUCTIONS)

    def tool(annotations: ToolAnnotations, **kw: Any):
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            server.add_tool(_safe(fn), annotations=annotations, structured_output=False, **kw)
            return fn
        return deco

    # ------------------------------------------------------------------ status and observation
    @tool(READ)
    def get_status() -> str:
        """Platform, capabilities and permissions, detection/action modes, motor and profile, emergency
        stop state and held keys/buttons. Works even after an emergency stop."""
        return _json(session.status())

    @tool(READ)
    def observe(window_id: Annotated[str | None, Field(description="Window to observe; default the focused one.")] = None,
                visual: Annotated[bool | None, Field(description="true forces visual detection, false skips it; "
                                                     "default runs it only when the tree is thin.")] = None,
                screenshot: Annotated[bool | None, Field(description="Leave unset: a screenshot is added only when "
                                                         "the tree is missing or thin. true forces one (slower), "
                                                         "for content the tree lacks; false never takes one.")] = None,
                tree: bool = True) -> list[Any]:
        """Look at the screen: accessibility tree with element ids and/or a screenshot, depending on
        the detection mode (hybrid: tree first, screenshot as fallback). Call before
        acting and after each action to check the result."""
        text, png = session.observe(window_id, visual=visual, screenshot=screenshot, tree=tree)
        return [text, Image(data=png, format="png")] if png else [text]

    @tool(READ)
    def list_windows() -> str:
        """Open windows with their ids, apps and titles."""
        wins = session.call(lambda cc: cc.list_windows())
        return _json([{"window_id": w.window_id, "app": w.app_name, "title": w.title, "focused": w.focused}
                      for w in wins])

    @tool(READ)
    def cursor_position() -> str:
        """The pointer position in screen units."""
        x, y = session.call(lambda cc: cc.cursor_position())
        return _json({"x": x, "y": y})

    @tool(READ)
    def screen_size() -> str:
        """The main screen size in screen units."""
        w, h = session.call(lambda cc: cc.screen_size())
        return _json({"width": w, "height": h})

    # ------------------------------------------------------------------ pointer
    @tool(INPUT)
    def click(element_id: ElementId = None, x: X = None, y: Y = None, button: Button = "left",
              count: Annotated[int, Field(ge=1, le=3, description="2 double-clicks, 3 triple-clicks.")] = 1,
              modifiers: list[Modifier] | None = None) -> str:
        """Click an element or a point. Prefer element ids. In hybrid action mode an element's
        accessibility action is tried first and the pointer is the fallback."""
        return session.act("click", session.target(element_id, x, y), button=button, count=count,
                           modifiers=modifiers or [])

    @tool(INPUT)
    def hover(element_id: ElementId = None, x: X = None, y: Y = None) -> str:
        """Move the pointer over an element or point."""
        return session.act("hover", session.target(element_id, x, y))

    @tool(INPUT)
    def drag(from_x: float, from_y: float, to_x: float, to_y: float, button: Button = "left") -> str:
        """Drag between two points (pixels of the latest observe image)."""
        return session.act("drag", session.target(x=from_x, y=from_y), session.target(x=to_x, y=to_y),
                           button=button)

    @tool(INPUT)
    def scroll(dy: Annotated[int, Field(description="Lines; positive scrolls up.")] = 0,
               dx: Annotated[int, Field(description="Lines; positive scrolls left.")] = 0,
               element_id: ElementId = None, x: X = None, y: Y = None) -> str:
        """Scroll by lines, optionally over an element or point."""
        at = session.target(element_id, x, y) if (element_id or (x is not None and y is not None)) else None
        return session.act("scroll", dy, dx, at=at)

    @tool(INPUT)
    def mouse_down(button: Button = "left") -> str:
        """Press and hold a mouse button (release it with mouse_up)."""
        return session.act("mouse_down", button)

    @tool(INPUT)
    def mouse_up(button: Button = "left") -> str:
        """Release a held mouse button."""
        return session.act("mouse_up", button)

    # ------------------------------------------------------------------ keyboard
    @tool(INPUT)
    def type_text(text: str, element_id: ElementId = None) -> str:
        """Type text. With element_id the text replaces that field's content; without it, the text
        goes to the focused control."""
        return session.act("type_text", text, element_id)

    @tool(INPUT)
    def press(key: Annotated[str, Field(description="a-z, 0-9, enter, tab, esc, space, backspace, delete, up, "
                                        "down, left, right, home, end, pageup, pagedown, f1-f12")],
              modifiers: list[Modifier] | None = None) -> str:
        """Press one key with optional modifiers, e.g. key='s', modifiers=['cmd']."""
        return session.act("press", key, modifiers or [])

    @tool(INPUT)
    def hotkey(keys: Annotated[list[str], Field(min_length=1, description="e.g. ['ctrl', 'shift', 't']")]) -> str:
        """Press a key combination: modifiers first, then the key."""
        return session.act("hotkey", *keys)

    @tool(INPUT)
    def key_down(key: str) -> str:
        """Press and hold a key (release it with key_up)."""
        return session.act("key_down", key)

    @tool(INPUT)
    def key_up(key: str) -> str:
        """Release a held key."""
        return session.act("key_up", key)

    @tool(INPUT)
    def paste(text: str) -> str:
        """Put text on the clipboard and paste it into the focused control."""
        return session.act("paste", text)

    # ------------------------------------------------------------------ accessibility
    @tool(INPUT)
    def set_value(element_id: str, value: str | float | bool) -> str:
        """Set a control's value directly (text field, slider, checkbox)."""
        return session.act("set_value", element_id, value)

    @tool(INPUT)
    def invoke(element_id: str, action: Literal["press", "toggle", "expand", "collapse", "select", "focus",
                                                "show_menu"] = "press") -> str:
        """Run an accessibility action on an element without moving the pointer. Not available in
        pixel action mode."""
        return session.act("invoke", element_id, action)

    # ------------------------------------------------------------------ apps and windows
    @tool(INPUT)
    def open_app(name: str) -> str:
        """Open or switch to an application by name."""
        return session.act("open_app", name)

    @tool(INPUT)
    def focus_window(window_id: str) -> str:
        """Bring a window to the front (ids from list_windows)."""
        return session.act("focus_window", window_id)

    @tool(READ)
    def wait(seconds: Annotated[float, Field(ge=0, le=60)]) -> str:
        """Wait for the UI to settle (stops early on the emergency hotkey)."""
        return session.act("wait", seconds)

    # ------------------------------------------------------------------ modes, motor and profiles
    @tool(CONFIG)
    def set_mode(layer: Annotated[Layer, Field(description="detection (= perception), action (= motor) or both (= all).")],
                 mode: ModeName) -> str:
        """Switch a layer's mode. background: accessibility only (no pointer/keyboard); pixel: screenshot
        and real pointer/keyboard only; hybrid: accessibility first, screenshot and pointer/keyboard
        as fallback.
        Returns the new settings."""
        return _json(session.call(lambda cc: cc.set_mode(layer, mode)))

    @tool(CONFIG)
    def set_motor(motor: Literal["direct", "advance-movement"],
                  profile: Annotated[str | None, Field(description="Saved profile for advance-movement; "
                                                       "default: the saved 'default' profile.")] = None) -> str:
        """Choose how pointer and keyboard input is shaped: direct (instant, exact) or advance-movement
        (smooth paths, Fitts timing, off-center clicks, typing rhythm from a behavior profile)."""
        return _json(session.call(lambda cc: cc.set_motor(motor, profile=profile)))

    @tool(READ)
    def list_profiles() -> str:
        """Saved behavior profiles and the folder they live in."""
        return _json({"profiles": _list_profiles(), "folder": str(profiles_dir())})

    @tool(READ)
    def show_profile(name: str = "default") -> str:
        """A saved behavior profile's parameters ('default' is created if missing)."""
        @_safe
        def go() -> str:
            prof = default_profile() if name == "default" else _read_profile(name)
            return _json(prof.to_dict())
        return go()

    @tool(CONFIG)
    def load_profile(name: str = "default") -> str:
        """Switch to a saved behavior profile (implies motor=advance-movement). Returns the new settings."""
        return _json(session.call(lambda cc: cc.load_profile(name)))

    @tool(ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    def create_profile(name: Annotated[str, Field(description="1-64 letters, digits, '_', '-' or '.'.")],
                       seed: Annotated[int | None, Field(description="Seed for a reproducible profile.")] = None,
                       think: Annotated[bool, Field(description="Add Hick-Hyman thinking pauses.")] = False,
                       overwrite: bool = False,
                       use: Annotated[bool, Field(description="Switch to the new profile now.")] = True) -> str:
        """Shuffle a new behavior profile from population ranges, save it as name and (by default)
        switch to it. Refuses to replace an existing profile unless overwrite is true."""
        extra = {"think": True} if think else {}
        return _json(session.call(lambda cc: cc.create_profile(name, seed=seed, overwrite=overwrite, use=use,
                                                               **extra)))

    # ------------------------------------------------------------------ natural-language agent
    if session.allow_agent:
        @tool(INPUT)
        def run_task(goal: Annotated[str, Field(description="What to do, in plain language.")],
                     provider: Annotated[Literal["deepseek", "anthropic"] | None,
                                         Field(description="Generation model; default DeepSeek or "
                                                           "CC_GENERATION_PROVIDER.")] = None,
                     max_turns: Annotated[int, Field(ge=1, le=100)] = 30,
                     max_seconds: Annotated[float, Field(ge=5, le=1800)] = 600.0) -> str:
            """Hand a whole task to computer_control's own agent: its generation model (DeepSeek by
            default, key from the server's .env) plans and runs the steps itself, then reports
            success, a summary and each step. Uses the current modes and motor."""
            return _json(session.run_task(goal, provider=provider, max_turns=max_turns, max_seconds=max_seconds))

    return server
