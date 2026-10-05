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

# Process-wide latch: once a provider rejects a forced ``tool_choice`` we
# stop sending it for the rest of the process (fallback F: the prompt alone
# asks for the commit call).
_FORCED_TOOL_CHOICE_DISABLED = False


def _is_tool_choice_unsupported(text: str) -> bool:
    """True only for provider errors that name ``tool_choice`` itself.

    Deliberately narrower than the post_processor's marker list (which also
    matches a bare "does not support") so an unrelated 4xx cannot flip the
    process-wide latch.
    """
    t = (text or "").lower()
    return "tool_choice" in t or "toolchoice" in t or "tool choice" in t


def _system_message(content: str | list[str]) -> dict[str, Any]:
    """Build the system message.

    A list of strings becomes a multi-block system message
    ``[{"type": "text", "text": ...}, ...]``. The provider places the
    prompt-cache breakpoint on the LAST block, so everything before and
    including it (instructions, engine schema, memory block) is cached
    as one prefix across every candidate of a batch.
    """
    if isinstance(content, str):
        return {"role": "system", "content": content}
    blocks = [{"type": "text", "text": t} for t in content if t]
    if not blocks:
        return {"role": "system", "content": ""}
    return {"role": "system", "content": blocks}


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
        props: dict[str, Any] = self._schema.get("properties", {})
        kept = {k: _unwrap_payload_value(k, v, props[k]) for k, v in kwargs.items() if k in props}
        missing = [r for r in self._schema.get("required", []) if r not in kept]
        if missing:
            # Not a commit: the driver keeps looping and the model sees why.
            return (
                f"Error: {self._name} is missing required field(s) {missing}; "
                f"call it again with the full payload."
            )
        self.captured_output = kept
        return f"{self._name}: committed ({len(kept)} fields)."


def _unwrap_payload_value(name: str, value: Any, prop_schema: dict[str, Any]) -> Any:
    """Normalize a structured commit field the model may have mangled.

    Observed with forced tool_choice on large payloads: the model emits the
    field as a JSON *string*, and sometimes double-wraps it —
    ``{"sections": "{\"sections\": [...]}"}``. ``Tool.cast_params`` already
    json.loads() string values for array/object props; this finishes the job
    by unwrapping ``{name: <value>}`` envelopes (repeatedly) so downstream
    code receives the declared shape. Values that cannot be normalized are
    returned as-is (the caller's parser will treat them as empty).
    """
    target = prop_schema.get("type")
    if target not in ("array", "object"):
        return value
    for _ in range(3):
        if isinstance(value, str):
            try:
                # strict=False: tolerate raw newlines / tabs inside strings,
                # which models leave in when they stringify nested JSON.
                value = json.loads(value, strict=False)
                continue
            except (TypeError, json.JSONDecodeError):
                return value
        if isinstance(value, dict) and target == "array":
            if set(value.keys()) == {name}:
                value = value[name]
                continue
            return value
        if isinstance(value, dict) and target == "object":
            if set(value.keys()) == {name} and isinstance(value[name], (dict, str)):
                value = value[name]
                continue
            return value
        return value
    return value


class SubAgentBase(ABC):
    """Shared driver for all sub-agents."""

    name: ClassVar[str]   # "primer" | "bank_synth" | "filter" | "critic" | "reviser" | "narrator" | ...

    # Single-call agents (filter / critic / reviser / narrator / consolidator)
    # set this: the FIRST turn forces ``tool_choice`` to the commit tool so
    # the model cannot spend a round trip on prose or optional tools. If the
    # provider rejects forced tool_choice, we retry once without it and
    # disable forcing process-wide.
    force_commit: ClassVar[bool] = False
    # With ``force_commit``, the turn index from which the commit tool is
    # forced. 0 = first turn (single-call agents); a verifier that may read
    # a source first sets it to the number of tool turns it is allowed.
    force_commit_after: ClassVar[int] = 0

    # Multi-turn research agents: when this many turns remain, the driver
    # appends a user message telling the model to write what it has and
    # commit, so a long investigation cannot end in "exhausted iterations"
    # with nothing persisted. 0 disables.
    wrap_up_turns: ClassVar[int] = 0

    def after_turn(self, tool_calls_made: list[str], remaining: int) -> str | None:
        """Hook for multi-turn agents: called after each turn's tool calls ran;
        a returned string is appended as a ``[driver]`` user message (a
        nudge). Default: nothing."""
        return None

    def __init__(self, deps: AgentDeps) -> None:
        self._deps = deps

    # ── Subclass contract ──────────────────────────────────────────

    @abstractmethod
    def build_system_prompt(self) -> str | list[str]:
        """Return the system prompt, or a list of text blocks (see
        :func:`_system_message` for why a list is preferable when a large
        stable prefix — engine schema, memory — should be cached)."""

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
        global _FORCED_TOOL_CHOICE_DISABLED
        registry, commit_tool = self.build_tools()
        messages: list[dict[str, Any]] = [
            _system_message(self.build_system_prompt()),
            {"role": "user", "content": self.build_user_prompt()},
        ]
        tool_defs = registry.get_definitions()
        max_iter = self._deps.max_iterations_for(self.name)
        tool_calls_made: list[str] = []
        truncated_once = False

        for iteration in range(max_iter):
            tool_choice: str | dict[str, Any] | None = None
            if (self.wrap_up_turns and iteration == max_iter - 1 and tool_defs
                    and not _FORCED_TOOL_CHOICE_DISABLED):
                # Last turn of a research agent: the only useful action left is
                # to commit what it has (its report is otherwise lost).
                tool_choice = {"type": "function", "function": {"name": commit_tool.name}}
            elif self.force_commit and tool_defs and not _FORCED_TOOL_CHOICE_DISABLED:
                if iteration >= self.force_commit_after:
                    tool_choice = {"type": "function", "function": {"name": commit_tool.name}}
                else:
                    # Reading turns before the forced commit: the model must
                    # still call *some* tool (a fetch or the commit), never
                    # answer in prose and stall the loop.
                    tool_choice = "required"
            try:
                try:
                    response = await self._chat(messages, tool_defs, tool_choice)
                except Exception as exc:
                    if tool_choice is not None and _is_tool_choice_unsupported(str(exc)):
                        logger.warning(
                            "%s: provider rejected forced tool_choice (%s); "
                            "disabling forced commit for this process",
                            self.name, exc,
                        )
                        _FORCED_TOOL_CHOICE_DISABLED = True
                        response = await self._chat(messages, tool_defs, None)
                    else:
                        raise
            except Exception as exc:
                logger.exception("%s: LLM call failed", self.name)
                return SubAgentResult(
                    committed=False,
                    error=f"LLM call failed: {exc}",
                    iterations_used=iteration,
                    tool_calls_made=tool_calls_made,
                )

            if str(response.finish_reason or "").lower() in ("length", "max_tokens"):
                cap = self._deps.max_tokens_for(self.name)
                if self.wrap_up_turns and not truncated_once and not response.has_tool_calls:
                    # A research agent's turn ran away (no tool call arrived).
                    # Tell it so and let it try once more with a short reply.
                    truncated_once = True
                    logger.warning("%s: output truncated at max_tokens=%s; asking for a short tool call", self.name, cap)
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[driver] Your last reply was cut off at {cap} output tokens and no tool call "
                            f"was received. Reply with ONE short tool call only (write what you have with "
                            f"the append tool, or call `{commit_tool.name}`)."
                        ),
                    })
                    continue
                # The tool-call args are cut off; retrying at the same cap
                # would only burn output tokens. Surface it instead.
                logger.warning("%s: output truncated at max_tokens=%s", self.name, cap)
                return SubAgentResult(
                    committed=False,
                    error=f"{self.name}: output truncated at max_tokens={cap}",
                    iterations_used=iteration + 1,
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

                remaining = max_iter - (iteration + 1)
                nudge = self.after_turn(tool_calls_made, remaining)
                if nudge:
                    messages.append({"role": "user", "content": f"[driver] {nudge}"})
                if self.wrap_up_turns and remaining == self.wrap_up_turns:
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[driver] Only {remaining} turns remain before this run is cut off "
                            f"and everything not persisted is lost. Stop researching: write every "
                            f"rule you already have a retrieved source for now, then call "
                            f"`{commit_tool.name}`."
                        ),
                    })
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

    async def _chat(
        self,
        messages: list[dict[str, Any]],
        tool_defs: list[dict[str, Any]],
        tool_choice: dict[str, Any] | None,
    ):
        return await self._deps.provider.chat_with_retry(
            messages=messages,
            tools=tool_defs if tool_defs else None,
            model=self._deps.model_for(self.name),
            max_tokens=self._deps.max_tokens_for(self.name),
            temperature=self._deps.temperature_for(self.name),
            tool_choice=tool_choice,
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
