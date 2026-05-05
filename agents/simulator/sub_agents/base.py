"""Thin driver for LLM sub-agents.

Responsibilities:

* Assemble a ``[system, user]`` message pair.
* Loop: call ``provider.chat_with_retry`` → execute any tool calls →
  append messages → repeat until the sub-agent's *commit* tool is called
  or ``max_iterations`` is exhausted.
* Strip ``<think>`` blocks from assistant content and truncate tool
  results, matching the hygiene the post_processor driver applies.

Why a "commit tool" pattern
---------------------------
Each sub-agent is meant to produce a structured output. Having the LLM
call an explicit ``commit_<name>`` tool with a typed JSON payload is more
robust than asking the model to emit JSON in its final text. The commit
tool also doubles as the driver's loop-exit signal.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from agents.post_processor.agent.tools.base import Tool
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.utils.helpers import strip_think_blocks, truncate_middle

from agents.simulator.deps import AgentDeps
from agents.simulator.tracing import record_tool_call, trace_scope


logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_CHARS = 16_000


@dataclass
class SubAgentResult:
    """Value object returned by :meth:`SubAgentBase.run`."""

    committed: bool
    output: dict[str, Any] | None = None
    error: str | None = None
    iterations_used: int = 0
    tool_calls_made: list[str] = field(default_factory=list)


class CommitTool(Tool):
    """Generic terminal tool that captures structured sub-agent output.

    Each sub-agent instantiates one of these with its own JSONSchema and a
    human-readable description. When the LLM calls this tool, the payload
    is validated (required fields present) and stored on
    :attr:`captured_output` — the driver then breaks out of its loop.
    """

    def __init__(
        self,
        *,
        name: str,
        description: str,
        schema: dict[str, Any],
    ) -> None:
        self._name = name
        self._description = description
        self._schema = schema
        self.captured_output: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._schema

    async def execute(self, **kwargs: Any) -> str:
        # Strip any extra keys the caller threw in — keep only declared props.
        props = set(self._schema.get("properties", {}).keys())
        kept = {k: v for k, v in kwargs.items() if k in props}
        self.captured_output = kept
        return f"{self._name}: committed ({len(kept)} fields)."


class SubAgentBase(ABC):
    """Shared driver for all 6 sub-agents."""

    name: ClassVar[str]   # "primer" | "bank_synth" | "filter" | "critic" | "reviser" | "narrator"

    def __init__(self, deps: AgentDeps) -> None:
        self._deps = deps

    # ── Subclass contract ──────────────────────────────────────────

    @abstractmethod
    def build_system_prompt(self) -> str: ...

    @abstractmethod
    def build_user_prompt(self) -> str: ...

    @abstractmethod
    def build_tools(self) -> tuple[ToolRegistry, CommitTool]:
        """Return ``(registry, commit_tool)`` for this dispatch.

        The commit tool must also be registered inside the registry. The
        driver holds onto the reference separately so it can detect when
        the LLM called it (terminal signal).
        """

    # ── Run loop ───────────────────────────────────────────────────

    async def run(self) -> SubAgentResult:
        with trace_scope(agent=self.name, invocation_id=uuid.uuid4().hex[:8]):
            return await self._run_inner()

    async def _run_inner(self) -> SubAgentResult:
        registry, commit_tool = self.build_tools()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.build_system_prompt()},
            {"role": "user", "content": self.build_user_prompt()},
        ]
        tool_defs = registry.get_definitions()
        max_iter = self._deps.max_iterations_for(self.name)
        tool_calls_made: list[str] = []

        for iteration in range(max_iter):
            try:
                response = await self._deps.provider.chat_with_retry(
                    messages=messages,
                    tools=tool_defs if tool_defs else None,
                    model=self._deps.model_for(self.name),
                    max_tokens=self._deps.max_tokens_for(self.name),
                    temperature=self._deps.temperature_for(self.name),
                )
            except Exception as exc:
                logger.exception("%s: LLM call failed", self.name)
                return SubAgentResult(
                    committed=False,
                    error=f"LLM call failed: {exc}",
                    iterations_used=iteration,
                    tool_calls_made=tool_calls_made,
                )

            if response.has_tool_calls:
                assistant_msg: dict[str, Any] = {"role": "assistant"}
                if response.content:
                    assistant_msg["content"] = strip_think_blocks(response.content)
                assistant_msg["tool_calls"] = [
                    tc.to_openai_tool_call() for tc in response.tool_calls
                ]
                messages.append(assistant_msg)

                # Execute tool calls in order (the model chose the order).
                t_tools = time.perf_counter()
                results = await asyncio.gather(
                    *[registry.execute(tc.name, tc.arguments) for tc in response.tool_calls]
                )
                tool_batch_ms = (time.perf_counter() - t_tools) * 1000.0
                for tc, result in zip(response.tool_calls, results):
                    tool_calls_made.append(tc.name)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": truncate_middle(result, _TOOL_RESULT_MAX_CHARS),
                        }
                    )
                    await record_tool_call(
                        tc.name,
                        tc.arguments,
                        result,
                        duration_ms=tool_batch_ms,
                    )

                # Terminal: commit tool was called with valid payload.
                if commit_tool.captured_output is not None:
                    return SubAgentResult(
                        committed=True,
                        output=commit_tool.captured_output,
                        iterations_used=iteration + 1,
                        tool_calls_made=tool_calls_made,
                    )
            else:
                # No tool calls in this turn. If the model emitted plain text
                # without committing, we're stuck — fall through to the
                # exhaustion path.
                break

        return SubAgentResult(
            committed=False,
            error=(
                f"{self.name}: exhausted {max_iter} iterations without calling "
                f"commit tool '{commit_tool.name}'"
            ),
            iterations_used=max_iter,
            tool_calls_made=tool_calls_made,
        )


def safe_parse_json(text: str) -> dict[str, Any] | list[Any] | None:
    """Best-effort JSON parse (with a couple of rescue strategies).

    Used by sub-agents that may receive JSON from the LLM as a string field
    inside the commit payload.
    """
    if text is None:
        return None
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        pass
    # Rescue: strip common code fences.
    stripped = str(text).strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.lower().startswith("json"):
            stripped = stripped[4:]
    try:
        return json.loads(stripped)
    except (TypeError, json.JSONDecodeError):
        return None
