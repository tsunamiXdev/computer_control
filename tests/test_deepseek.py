from types import SimpleNamespace

from PIL import Image

from computer_control.env import get_setting
from computer_control.generation import GenerationRequest, ImagePart, Message, TextPart, ToolResult, ToolSpec
from computer_control.generation.deepseek_adapter import DeepSeekAdapter, resized_size


class FakeClient:
    def __init__(self, responses):
        self.calls = []
        self.responses = list(responses)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        return self.responses.pop(0)


class Msg(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        out = {"role": "assistant", "content": self.content, "reasoning_content": self.reasoning_content}
        if self.tool_calls:
            out["tool_calls"] = [{"id": c.id, "type": "function",
                                  "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                 for c in self.tool_calls]
        return {k: v for k, v in out.items() if v is not None}


def response(content=None, calls=(), finish="stop"):
    tool_calls = [SimpleNamespace(id=i, function=SimpleNamespace(name=n, arguments=a)) for i, n, a in calls] or None
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish, message=Msg(
        content=content, tool_calls=tool_calls, reasoning_content="thinking..."))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))


def test_deepseek_tool_round_trip_with_images():
    client = FakeClient([response(None, [("call_1", "click", '{"element_id": "e2"}')], "tool_calls"),
                         response("done")])
    adapter = DeepSeekAdapter(client=client)
    assert adapter.model == "deepseek-flash"
    img = Image.new("RGB", (40, 30))
    req = GenerationRequest(messages=[Message("user", [TextPart("goal"), ImagePart(img)])], system="sys",
                            tools=[ToolSpec("click", "Click", {"type": "object", "properties": {}})])
    out = adapter.generate(req)
    assert out.tool_calls[0].arguments == {"element_id": "e2"}
    first = client.calls[0]
    assert first["messages"][0] == {"role": "system", "content": "sys"}
    assert first["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert first["tools"][0]["function"]["name"] == "click"

    req.messages.append(out.message)
    req.messages.append(Message("user", [ToolResult("call_1", [TextPart("ok"), ImagePart(img)], is_error=False)]))
    adapter.generate(req)
    sent = client.calls[1]["messages"]
    assert sent[2]["reasoning_content"] == "thinking..."  # assistant turn replayed unchanged
    assert sent[2]["tool_calls"][0]["id"] == "call_1"
    assert sent[3]["role"] == "tool" and sent[3]["tool_call_id"] == "call_1"
    assert sent[3]["content"][1]["type"] == "image_url"


def test_resize_rule():
    assert resized_size(1000, 800) == (1000, 800)
    w, h = resized_size(2880, 1800)
    assert w * h <= 1300 * 1300 and abs(w / h - 1.6) < 0.01


def test_env_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text('# comment\nexport DEEPSEEK_API_KEY="sk-test"\nOTHER=1\n')
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert get_setting("DEEPSEEK_API_KEY") == "sk-test"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "from-env")
    assert get_setting("DEEPSEEK_API_KEY") == "from-env"


def test_env_file_any_case(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("deepseek_api_key=sk-lower\n")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert get_setting("DEEPSEEK_API_KEY") == "sk-lower"
