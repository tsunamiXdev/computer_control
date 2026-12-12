"""The MCP server's session logic (no MCP SDK needed)."""

import pytest

from computer_control import EmergencyStop, InvalidArgument
from computer_control.generation import ScriptedAdapter
from mcp_helpers import make_session


# ---------------------------------------------------------------------- session (no MCP SDK)
def test_observe_shrinks_image_and_maps_points_back():
    session, backend, _ = make_session(max_image_edge=1000)
    text, png = session.observe()
    assert png and png.startswith(b"\x89PNG")
    assert "Screenshot: 1000x500 pixels" in text
    assert "detection=hybrid, action=pixel" in text  # the library defaults
    session.act("click", session.target(x=50, y=25))
    moves = [e for e in backend.events if e[0] == "move"]
    assert moves[-1][1:] == (100.0, 50.0)  # image pixel x2 -> screenshot pixel


def test_target_needs_id_or_point():
    session, _, _ = make_session()
    assert session.target("e2") == "e2"
    with pytest.raises(InvalidArgument):
        session.target(x=5)


def test_emergency_stop_blocks_input_but_not_status():
    session, backend, switch = make_session()
    session.observe()
    switch.trip()
    before = list(backend.events)
    with pytest.raises(EmergencyStop, match="restarts"):
        session.act("press", "a")
    with pytest.raises(EmergencyStop):
        session.observe()
    assert backend.events == before
    status = session.status()
    assert status["emergency_stop"]["tripped"] is True
    assert status["emergency_stop"]["hotkey"] == "Ctrl+Shift+P"


def test_run_task_uses_the_agent_and_its_adapter():
    script = ScriptedAdapter([[("press", {"key": "a"})],
                              [("done", {"success": True, "summary": "pressed a"})]])
    session, backend, _ = make_session(adapter_factory=lambda provider: script)
    out = session.run_task("press a")
    assert out["success"] is True and out["summary"] == "pressed a"
    assert out["steps"][0]["tool"] == "press" and out["steps"][0]["ok"]
    assert ("key", "a", "down") in backend.events


def test_run_task_can_be_disabled():
    session, _, _ = make_session(allow_agent=False)
    with pytest.raises(InvalidArgument):
        session.run_task("anything")
