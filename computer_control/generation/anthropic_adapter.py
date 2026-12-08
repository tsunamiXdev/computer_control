"""Claude adapter (Anthropic Python SDK).

Credentials: run ``ant auth login`` once, or set ``ANTHROPIC_API_KEY``. The client
constructor picks up either.
"""

from __future__ import annotations

import base64
import io
import math
from typing import Any

from .base import (GenerationAdapter, GenerationError, GenerationRequest, GenerationResult, ImagePart,
                   Message, TextPart, ToolCall, ToolResult)

DEFAULT_MODEL = "claude-opus-5-5"
# High-resolution vision tier (Claude 4.7 and later): images larger than this are downscaled.
MAX_EDGE, MAX_VISUAL_TOKENS = 2576, 4784


def resized_size(width: int, height: int, max_edge: int = MAX_EDGE, max_tokens: int = MAX_VISUAL_TOKENS) -> tuple[int, int]:
    """The size Claude resizes an image to (before padding)."""
    def fits(w: int, h: int) -> bool:
        return (math.ceil(w / 28) * 28 <= max_edge and math.ceil(h / 28) * 28 <= max_edge
                and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens)
    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


def _image_block(image) -> dict[str, Any]:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(buffer.getvalue()).decode("ascii")}}


class AnthropicAdapter(GenerationAdapter):
    """Claude through the Messages API with adaptive thinking.

    ``fallbacks=True`` turns on server-side refusal fallbacks, so a request a safety
    classifier declines is re-run on a fallback model chosen by the API instead of stopping.
    """

    name = "anthropic"

    def __init__(self, model: str = DEFAULT_MODEL, *, effort: str = "high", fallbacks: bool = True,
                 client: Any = None) -> None:
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.client = client
        self.model = model
        self.effort = effort
        self.fallbacks = fallbacks

    def image_size(self, width: int, height: int) -> tuple[int, int]:
        return resized_size(width, height)

    def _content(self, message: Message) -> list[dict[str, Any]]:
        if message.role == "assistant" and message.raw is not None and message.provider == self.name:
            return message.raw  # replay Claude's own blocks (including thinking) unchanged
        blocks: list[dict[str, Any]] = []
        for part in message.parts:
            if isinstance(part, TextPart):
                blocks.append({"type": "text", "text": part.text})
            elif isinstance(part, ImagePart):
                blocks.append(_image_block(part.image))
            elif isinstance(part, ToolCall):
                blocks.append({"type": "tool_use", "id": part.id, "name": part.name, "input": part.arguments})
            elif isinstance(part, ToolResult):
                content = [{"type": "text", "text": p.text} if isinstance(p, TextPart) else _image_block(p.image)
                           for p in part.content]
                blocks.append({"type": "tool_result", "tool_use_id": part.call_id, "content": content,
                               "is_error": part.is_error})
        return blocks

    def generate(self, request: GenerationRequest) -> GenerationResult:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens,
            "messages": [{"role": m.role, "content": self._content(m)} for m in request.messages],
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
        }
        if request.system:
            params["system"] = request.system
        if request.tools:
            params["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                               for t in request.tools]
        import anthropic
        try:
            if self.fallbacks:
                response = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
            else:
                response = self.client.messages.create(**params)
        except anthropic.RateLimitError as exc:
            raise GenerationError(f"rate limited: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise GenerationError(f"API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise GenerationError(f"could not reach the API: {exc}") from exc

        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise GenerationError(f"the model declined this request ({getattr(details, 'category', None)})")

        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {})))
        raw = [block.model_dump(exclude_none=True) for block in response.content]
        parts: list = [TextPart(t) for t in text_parts] + calls
        usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
        return GenerationResult(text="".join(text_parts), tool_calls=calls, stop_reason=response.stop_reason,
                                message=Message("assistant", parts, raw=raw, provider=self.name), usage=usage)
