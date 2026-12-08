"""A scripted adapter for tests and dry runs: returns pre-written replies in order."""

from __future__ import annotations

import itertools
from typing import Any, Callable, Union

from .base import GenerationAdapter, GenerationRequest, GenerationResult, Message, TextPart, ToolCall

Reply = Union[str, list[tuple[str, dict[str, Any]]], Callable[[GenerationRequest], Any]]


class ScriptedAdapter(GenerationAdapter):
    """Each reply is text, a list of (tool_name, arguments) calls, or a function of the request
    returning either. ``requests`` keeps every request for inspection."""

    name = "scripted"

    def __init__(self, replies: list[Reply]) -> None:
        self.replies = list(replies)
        self.requests: list[GenerationRequest] = []
        self._ids = itertools.count(1)

    def generate(self, request: GenerationRequest) -> GenerationResult:
        self.requests.append(GenerationRequest(messages=list(request.messages), system=request.system,
                                               tools=list(request.tools), max_tokens=request.max_tokens))
        if not self.replies:
            raise RuntimeError("ScriptedAdapter ran out of replies")
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply(request)
        if isinstance(reply, str):
            return GenerationResult(text=reply, tool_calls=[], stop_reason="end_turn",
                                    message=Message("assistant", [TextPart(reply)]))
        calls = [ToolCall(id=f"call_{next(self._ids)}", name=name, arguments=args) for name, args in reply]
        return GenerationResult(text="", tool_calls=calls, stop_reason="tool_use",
                                message=Message("assistant", list(calls)))
