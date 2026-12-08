"""Plug-and-play model adapters: a prompt goes in, the model's output comes out.

Write a new adapter by subclassing ``GenerationAdapter`` and implementing ``generate``.
"""

from .base import (GenerationAdapter, GenerationError, GenerationRequest, GenerationResult, ImagePart,
                   Message, TextPart, ToolCall, ToolResult, ToolSpec)
from .scripted import ScriptedAdapter


def __getattr__(name: str):
    if name == "AnthropicAdapter":
        from .anthropic_adapter import AnthropicAdapter
        return AnthropicAdapter
    if name == "DeepSeekAdapter":
        from .deepseek_adapter import DeepSeekAdapter
        return DeepSeekAdapter
    raise AttributeError(name)


ADAPTERS = {"deepseek": "DeepSeekAdapter", "anthropic": "AnthropicAdapter"}
DEFAULT_PROVIDER = "deepseek"


def load_adapter(provider: str | None = None, **options) -> GenerationAdapter:
    """Create an adapter by provider name. The default is DeepSeek, or the
    ``CC_GENERATION_PROVIDER`` setting (environment or .env)."""
    from ..env import get_setting
    name = provider or get_setting("CC_GENERATION_PROVIDER", DEFAULT_PROVIDER)
    if name not in ADAPTERS:
        raise ValueError(f"unknown provider {name!r}; choose from {sorted(ADAPTERS)}")
    return __getattr__(ADAPTERS[name])(**options)


def default_adapter(**options) -> GenerationAdapter:
    return load_adapter(None, **options)


__all__ = ["ADAPTERS", "AnthropicAdapter", "DeepSeekAdapter", "default_adapter", "load_adapter", "GenerationAdapter", "GenerationError", "GenerationRequest", "GenerationResult",
           "ImagePart", "Message", "ScriptedAdapter", "TextPart", "ToolCall", "ToolResult", "ToolSpec"]
