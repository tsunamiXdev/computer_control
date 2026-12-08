"""Provider-neutral generation interface.

A generation adapter takes a prompt (system text, messages with text and images, and an
optional tool list) and returns the model's output (text and tool calls). Adapters for each
provider sit behind this one interface, just as input backends do.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Union

from PIL import Image


@dataclass
class TextPart:
    text: str


@dataclass
class ImagePart:
    image: Image.Image


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    content: list[Union[TextPart, ImagePart]]
    is_error: bool = False


Part = Union[TextPart, ImagePart, ToolCall, ToolResult]


@dataclass
class Message:
    role: str  # "user" or "assistant"
    parts: list[Part]
    raw: Any = None
    """Provider-native form of an assistant turn. Adapters replay it unchanged when the
    same provider produced it (some providers require their own blocks back verbatim)."""
    provider: str | None = None


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema object


@dataclass
class GenerationRequest:
    messages: list[Message]
    system: str = ""
    tools: list[ToolSpec] = field(default_factory=list)
    max_tokens: int = 16000


@dataclass
class GenerationResult:
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str
    message: Message  # the assistant turn, ready to append to the conversation
    usage: dict[str, int] = field(default_factory=dict)


class GenerationError(Exception):
    """The provider failed or declined the request."""


class GenerationAdapter(ABC):
    """Base class for model adapters."""

    name: str = "adapter"

    @abstractmethod
    def generate(self, request: GenerationRequest) -> GenerationResult: ...

    def complete(self, prompt: str, *, system: str = "", images: list[Image.Image] | None = None,
                 max_tokens: int = 4000) -> str:
        """One-shot convenience: prompt in, text out."""
        parts: list[Part] = [ImagePart(i) for i in images or []] + [TextPart(prompt)]
        return self.generate(GenerationRequest(messages=[Message("user", parts)], system=system,
                                               max_tokens=max_tokens)).text

    def image_size(self, width: int, height: int) -> tuple[int, int]:
        """The size this model sees an image at. Callers resize screenshots to this size first,
        so coordinates the model returns are exact pixels of the image it was sent."""
        return (width, height)
