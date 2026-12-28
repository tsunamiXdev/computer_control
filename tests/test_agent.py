from types import SimpleNamespace

from computer_control import Controller, Mode, Rect
from computer_control.accessibility import Element
from computer_control.agent import Agent
from computer_control.backends import FakeBackend
from computer_control.generation import GenerationRequest, Message, ScriptedAdapter, TextPart, ToolResult
from computer_control.generation.anthropic_adapter import AnthropicAdapter, resized_size


def backend():
    tree = Element(role="window", name="Settings", bounds=Rect(0, 0, 1920, 1080), children=[
        Element(role="button", name="Display", bounds=Rect(100, 100, 80, 20), actions=("press",)),
        Element(role="checkbox", name="Dark mode", bounds=Rect(100, 200, 20, 20), actions=("toggle",)),
    ])
    return FakeBackend(width=1920, height=1080, tree=tree)


def test_agent_runs_tools_and_finishes():
    b = backend()
    model = ScriptedAdapter([
        [("open_app", {"name": "System Settings"})],
        [("click", {"element_id": "e2"})],
        [("invoke", {"element_id": "e3", "action": "toggle"})],
        [("done", {"success": True, "summary": "Dark mode is on"})],
    ])
    result = Agent(Controller(b, "hybrid", settle_seconds=0), model).run("turn on dark mode")
    assert result.success and result.summary == "Dark mode is on"
    assert [s.call.name for s in result.steps] == ["open_app", "click", "invoke"]
    assert ("open_app", "System Settings") in b.events
    assert any(e[:3] == ("perform", "Dark mode", "toggle") for e in b.events)
    # first request carries goal, screenshot and tree; later ones carry tool results with a fresh observation
    first = model.requests[0].messages[0]
    assert "Goal: turn on dark mode" in first.parts[0].text
    last_user = model.requests[-1].messages[-1]
    assert isinstance(last_user.parts[-1], ToolResult)
    assert any("Observation 4" in p.text for p in last_user.parts[-1].content if isinstance(p, TextPart))


def test_agent_reports_errors_to_model_and_scales_coordinates():
    b = backend()
    seen = {}

    def check(request: GenerationRequest):
        seen["error"] = request.messages[-1].parts[0]
        return [("done", {"success": False, "summary": "gave up"})]

    model = ScriptedAdapter([[("click", {"element_id": "e99"})], [("click", {"x": 728, "y": 409})], check])
    model.image_size = lambda w, h: (w // 2, h // 2)  # model sees a half-size screenshot
    result = Agent(Controller(b, Mode.PIXEL, settle_seconds=0), model).run("x")
    assert not result.steps[0].ok and "ELEMENT_NOT_FOUND" in result.steps[0].output
    assert ("move", 1456.0, 818.0) in b.events  # 728,409 in a 960x540 image -> 1456,818 on screen
    assert not result.success


def test_agent_confirm_and_dry_run():
    b = backend()
    model = ScriptedAdapter([[("click", {"element_id": "e2"})], [("done", {"success": True, "summary": "ok"})]])
    result = Agent(Controller(b, settle_seconds=0), model, confirm=lambda call: False).run("x")
    assert result.steps[0].output == "declined by the user"
    assert not any(e[0] == "perform" for e in b.events)

    model = ScriptedAdapter([[("click", {"element_id": "e2"})], [("done", {"success": True, "summary": "ok"})]])
    result = Agent(Controller(b, settle_seconds=0), model, dry_run=True).run("x")
    assert result.steps[0].output.startswith("dry run")


def test_agent_turn_limit():
    model = ScriptedAdapter([[("wait", {"seconds": 0})]] * 3)
    result = Agent(Controller(backend(), settle_seconds=0), model, max_turns=3).run("x")
    assert not result.success and "3 turns" in result.summary


def test_resized_size_matches_documented_example():
    assert resized_size(1000, 800) == (1000, 800)
    w, h = resized_size(3840, 2160)
    assert (w * h) <= 4784 * 28 * 28 and abs(w / h - 16 / 9) < 0.01


def test_anthropic_adapter_request_and_replay():
    calls = []

    class Block(SimpleNamespace):
        def model_dump(self, exclude_none=True):
            return {k: v for k, v in vars(self).items() if v is not None}

    response = SimpleNamespace(
        stop_reason="tool_use", stop_details=None,
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        content=[Block(type="thinking", thinking="", signature="sig"), Block(type="text", text="Clicking."),
                 Block(type="tool_use", id="tu_1", name="click", input={"element_id": "e2"})])

    class Client:
        class beta:
            class messages:
                @staticmethod
                def create(**kw):
                    calls.append(kw)
                    return response

    adapter = AnthropicAdapter(client=Client())
    req = GenerationRequest(messages=[Message("user", [TextPart("hi")])], system="sys")
    out = adapter.generate(req)
    assert out.tool_calls[0].name == "click" and out.text == "Clicking."
    sent = calls[0]
    assert sent["model"] == "claude-opus-5-5" and sent["thinking"] == {"type": "adaptive"}
    assert sent["fallbacks"] == "default" and sent["betas"] == ["server-side-fallback-2026-07-01"]
    # the assistant turn, thinking block included, is replayed unchanged
    req.messages.append(out.message)
    req.messages.append(Message("user", [ToolResult("tu_1", [TextPart("ok")])]))
    adapter.generate(req)
    replay = calls[1]["messages"]
    assert replay[1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    assert replay[2]["content"][0]["type"] == "tool_result"


def test_agent_ends_on_kill_switch():
    from computer_control import KillSwitch
    switch = KillSwitch()
    b = backend()

    def trip_then_click(request):
        switch.trip()
        return [("click", {"element_id": "e2"})]

    model = ScriptedAdapter([trip_then_click, [("done", {"success": True, "summary": "never"})]])
    result = Agent(Controller(b, settle_seconds=0, kill_switch=switch), model).run("x")
    assert not result.success and "Ctrl+Shift+P" in result.summary
    assert not any(e[0] == "perform" for e in b.events)


def test_agent_sends_a_screenshot_only_when_asked_or_needed():
    from computer_control.generation.base import ImagePart
    b = backend()
    b.tree.children.append(Element(role="text_field", name="Search", settable=True))  # 3 usable controls
    model = ScriptedAdapter([
        [("click", {"element_id": "e2"})],
        [("click", {"element_id": "e2"}), ("observe", {"screenshot": True})],
        [("click", {"x": 5, "y": 5})],
        [("done", {"success": True, "summary": "ok"})],
    ])
    result = Agent(Controller(b, settle_seconds=0), model).run("x")
    assert result.success and all(s.ok for s in result.steps)
    users = [m for m in model.requests[-1].messages if m.role == "user"]
    images = [sum(isinstance(p, ImagePart) for part in m.parts
                  for p in (part.content if isinstance(part, ToolResult) else [part])) for m in users]
    assert images[:4] == [0, 0, 1, 0]  # only the observation the model asked to see
    assert "screenshot=true" in model.requests[0].system
