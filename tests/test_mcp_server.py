"""The MCP tools over an in-process MCP client (needs the mcp extra)."""

import asyncio
import json

import pytest

pytest.importorskip("mcp")

from mcp_helpers import make_session  # noqa: E402

def run(session, calls):
    """Run ``calls(client)`` against the server for ``session`` and return its result."""
    from mcp import Client

    from computer_control.mcp import build_server

    async def main():
        async with Client(build_server(session)) as client:
            return await calls(client)
    return asyncio.run(main())


def text(result):
    return result.content[0].text


def test_lists_the_tools():
    session, _, _ = make_session()
    tools = run(session, lambda c: c.list_tools()).tools
    names = {t.name for t in tools}
    assert {"observe", "click", "type_text", "press", "hotkey", "scroll", "drag", "set_mode", "set_motor",
            "list_profiles", "create_profile", "load_profile", "get_status", "run_task"} <= names
    by_name = {t.name: t for t in tools}
    assert by_name["observe"].annotations.read_only_hint is True
    assert by_name["click"].annotations.destructive_hint is True


def test_no_agent_hides_run_task():
    session, _, _ = make_session(allow_agent=False)
    names = {t.name for t in run(session, lambda c: c.list_tools()).tools}
    assert "run_task" not in names


def test_observe_then_click_by_element_id():
    session, backend, _ = make_session()

    async def calls(c):
        obs = await c.call_tool("observe", {})
        click = await c.call_tool("click", {"element_id": "e2"})
        return obs, click
    obs, click = run(session, calls)
    kinds = [type(b).__name__ for b in obs.content]
    assert kinds == ["TextContent", "ImageContent"]
    assert "[e2]" in text(obs)
    assert not click.is_error and "click: ok via pointer" in text(click)  # pixel action mode by default
    assert ("button", "left", "down") in backend.events


def test_library_errors_come_back_as_tool_errors():
    session, _, _ = make_session()

    async def calls(c):
        return await c.call_tool("click", {"element_id": "e1"})  # no observation yet
    result = run(session, calls)
    assert result.is_error and "OBSERVATION_REQUIRED" in text(result)


def test_set_mode_and_profiles():
    session, _, _ = make_session()

    async def calls(c):
        mode = await c.call_tool("set_mode", {"layer": "perception", "mode": "background"})
        bad = await c.call_tool("set_mode", {"layer": "elbow", "mode": "pixel"})
        created = await c.call_tool("create_profile", {"name": "careful", "seed": 7, "think": True})
        listed = await c.call_tool("list_profiles", {})
        direct = await c.call_tool("set_motor", {"motor": "direct"})
        loaded = await c.call_tool("load_profile", {"name": "careful"})
        missing = await c.call_tool("load_profile", {"name": "nobody"})
        shown = await c.call_tool("show_profile", {"name": "careful"})
        return mode, bad, created, listed, direct, loaded, missing, shown
    mode, bad, created, listed, direct, loaded, missing, shown = run(session, calls)
    assert json.loads(text(mode))["detection"] == "background"
    assert bad.is_error
    assert json.loads(text(created))["profile"] == "careful"
    assert "careful" in json.loads(text(listed))["profiles"]
    assert json.loads(text(direct))["motor"] == "direct"
    assert json.loads(text(loaded)) == {"detection": "background", "action": "pixel",
                                        "motor": "advance-movement", "profile": "careful"}
    assert missing.is_error and "PROFILE_NOT_FOUND" in text(missing)
    assert json.loads(text(shown))["think"] is True


def test_emergency_stop_over_mcp():
    session, _, switch = make_session()
    switch.trip()

    async def calls(c):
        return await c.call_tool("press", {"key": "a"}), await c.call_tool("get_status", {})
    pressed, status = run(session, calls)
    assert pressed.is_error and "EMERGENCY_STOP" in text(pressed)
    assert json.loads(text(status))["emergency_stop"]["tripped"] is True


def test_observe_leaves_out_the_image_when_the_tree_is_enough():
    from computer_control import Rect
    from computer_control.accessibility import Element
    session, backend, _ = make_session()
    backend.tree.children.append(Element(role="button", name="Sound", bounds=Rect(100, 140, 80, 20),
                                         actions=("press",)))

    async def calls(c):
        return await c.call_tool("observe", {}), await c.call_tool("observe", {"screenshot": True})
    plain, forced = run(session, calls)
    assert [type(b).__name__ for b in plain.content] == ["TextContent"] and "Sound" in text(plain)
    assert [type(b).__name__ for b in forced.content] == ["TextContent", "ImageContent"]
