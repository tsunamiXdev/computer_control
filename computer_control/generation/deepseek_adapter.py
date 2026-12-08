"""DeepSeek adapter (OpenAI-compatible Chat Completions API).

Key: ``DEEPSEEK_API_KEY`` from the environment or the nearest ``.env`` file.
Default model ``deepseek-flash`` accepts images (screenshots), which the agent needs.
API docs: https://api-docs.deepseek.com/guides/vision
"""

from __future__ import annotations

import base64
import io
import json
import math
from typing import Any

from ..env import get_setting
from .base import (GenerationAdapter, GenerationError, GenerationRequest, GenerationResult, ImagePart,
                   Message, TextPart, ToolCall, ToolResult)

DEFAULT_MODEL = "deepseek-flash"
BASE_URL = "https://api.deepseek.com"
# DeepSeek scales images above ~1300x1300 total pixels down to that pixel count (aspect kept).
MAX_PIXELS = 1300 * 1300


def resized_size(width: int, height: int, max_pixels: int = MAX_PIXELS) -> tuple[int, int]:
    """Size to send so DeepSeek doesn't rescale the image again (coordinates stay exact)."""
    if width * height <= max_pixels:
        return width, height
    factor = math.sqrt(max_pixels / (width * height))
    return max(1, int(width * factor)), max(1, int(height * factor))


def _data_url(image) -> str:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _content(parts: list) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for part in parts:
        if isinstance(part, TextPart):
            out.append({"type": "text", "text": part.text})
        elif isinstance(part, ImagePart):
            out.append({"type": "image_url", "image_url": {"url": _data_url(part.image), "detail": "high"}})
    return out


class DeepSeekAdapter(GenerationAdapter):
    name = "deepseek"

    def __init__(self, model: str | None = None, *, api_key: str | None = None, base_url: str | None = None,
                 client: Any = None, temperature: float | None = None, timeout: float = 120.0) -> None:
        self.model = model or get_setting("DEEPSEEK_MODEL", DEFAULT_MODEL)
        self.temperature = temperature
        if client is None:
            key = api_key or get_setting("DEEPSEEK_API_KEY")
            if not key:
                raise GenerationError("DEEPSEEK_API_KEY is not set (environment or .env)")
            from openai import OpenAI
            client = OpenAI(api_key=key, base_url=base_url or get_setting("DEEPSEEK_BASE_URL", BASE_URL),
                            timeout=timeout, max_retries=2)
        self.client = client

    def image_size(self, width: int, height: int) -> tuple[int, int]:
        return resized_size(width, height)

    def _messages(self, request: GenerationRequest) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if request.system:
            out.append({"role": "system", "content": request.system})
        for message in request.messages:
            if message.role == "assistant":
                if message.raw is not None and message.provider == self.name:
                    out.append(message.raw)  # replay DeepSeek's own turn unchanged
                    continue
                text = "".join(p.text for p in message.parts if isinstance(p, TextPart))
                calls = [p for p in message.parts if isinstance(p, ToolCall)]
                entry: dict[str, Any] = {"role": "assistant", "content": text or None}
                if calls:
                    entry["tool_calls"] = [{"id": c.id, "type": "function", "function": {
                        "name": c.name, "arguments": json.dumps(c.arguments)}} for c in calls]
                out.append(entry)
                continue
            # user turn: tool results become tool messages (in call order), other parts one user message
            results = [p for p in message.parts if isinstance(p, ToolResult)]
            for result in results:
                content = _content(result.content)
                if result.is_error and content and content[0]["type"] == "text":
                    content[0]["text"] = "ERROR: " + content[0]["text"]
                out.append({"role": "tool", "tool_call_id": result.call_id, "content": content})
            rest = [p for p in message.parts if isinstance(p, (TextPart, ImagePart))]
            if rest:
                out.append({"role": "user", "content": _content(rest)})
        return out

    def generate(self, request: GenerationRequest) -> GenerationResult:
        params: dict[str, Any] = {"model": self.model, "messages": self._messages(request),
                                  "max_tokens": min(request.max_tokens, 8192)}
        if request.tools:
            params["tools"] = [{"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.parameters}} for t in request.tools]
        if self.temperature is not None:
            params["temperature"] = self.temperature
        import openai
        try:
            response = self.client.chat.completions.create(**params)
        except openai.AuthenticationError as exc:
            raise GenerationError("DeepSeek rejected the API key (check DEEPSEEK_API_KEY)") from exc
        except openai.RateLimitError as exc:
            raise GenerationError(f"DeepSeek rate limit or balance: {exc.message}") from exc
        except openai.APIStatusError as exc:
            raise GenerationError(f"DeepSeek API error {exc.status_code}: {exc.message}") from exc
        except openai.APIConnectionError as exc:
            raise GenerationError(f"could not reach DeepSeek: {exc}") from exc

        choice = response.choices[0]
        msg = choice.message
        calls: list[ToolCall] = []
        for call in msg.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {"_invalid_json": call.function.arguments}
            calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))
        raw = msg.model_dump(exclude_none=True)
        raw.setdefault("content", msg.content)
        text = msg.content or ""
        usage = {}
        if response.usage is not None:
            usage = {"input_tokens": response.usage.prompt_tokens, "output_tokens": response.usage.completion_tokens}
        return GenerationResult(text=text, tool_calls=calls, stop_reason=choice.finish_reason or "",
                                message=Message("assistant", [TextPart(text)] + calls, raw=raw, provider=self.name),
                                usage=usage)
