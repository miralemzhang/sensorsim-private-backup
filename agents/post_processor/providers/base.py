"""LLM provider base classes adapted from nanobot."""

from __future__ import annotations

import asyncio
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

_TRANSIENT_MARKERS = (
    "429", "rate limit", "500", "502", "503", "504",
    "overloaded", "timeout", "connection", "temporary",
)


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]
    provider_specific_fields: dict[str, Any] | None = None
    function_provider_specific_fields: dict[str, Any] | None = None

    def to_openai_tool_call(self) -> dict[str, Any]:
        tc: dict[str, Any] = {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments),
            },
        }
        if self.provider_specific_fields:
            tc.update(self.provider_specific_fields)
        if self.function_provider_specific_fields:
            tc["function"].update(self.function_provider_specific_fields)
        return tc


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict[str, int] = field(default_factory=dict)
    reasoning_content: str | None = None
    thinking_blocks: list[dict] | None = None
    model: str = ""

    @property
    def has_tool_calls(self) -> bool:
        return len(self.tool_calls) > 0


@dataclass(frozen=True)
class GenerationSettings:
    temperature: float = 0.3
    max_tokens: int = 4096
    reasoning_effort: str | None = None


class LLMProvider(ABC):
    """Abstract base for LLM providers."""

    _CHAT_RETRY_DELAYS = (1, 2, 4)

    @abstractmethod
    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.3,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse: ...

    @abstractmethod
    def get_default_model(self) -> str: ...

    async def chat_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.3,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        last_err: Exception | None = None
        for delay in self._CHAT_RETRY_DELAYS:
            try:
                return await self.chat(
                    messages, tools, model, max_tokens, temperature,
                    reasoning_effort, tool_choice,
                )
            except Exception as exc:
                err_str = str(exc).lower()
                if any(m in err_str for m in _TRANSIENT_MARKERS):
                    last_err = exc
                    logger.warning("Transient LLM error, retrying in %ds: %s", delay, exc)
                    await asyncio.sleep(delay)
                else:
                    raise
        raise last_err  # type: ignore[misc]
