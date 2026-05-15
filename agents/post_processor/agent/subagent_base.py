"""Abstract base class for the post-processor sub-agents.

Each concrete sub-agent exposes a role-specific system prompt and an
``allowed_tools`` whitelist. The shared ``run`` method drives the
provider→tool→commit loop and enforces exit semantics:

- Commit detection uses a ``pre_revision`` snapshot captured *before* any LLM
  call, so re-dispatch cycles (e.g. re-Diagnosis) still know whether *this*
  dispatch produced a new commit.
- Tool results are ``truncate_middle``-bounded to 16 000 chars.
- Assistant content is ``strip_think_blocks``-filtered before being appended
  to the message history.
- LLM exceptions are converted to ``mark_failed`` — never bubble to the
  Orchestrator.

This is a **per-agent copy** of simulator's ``subagent_base.py`` — both
files are structurally identical but each imports its own ``Blackboard`` /
``AgentDeps``. See refactor plan §8 for the rationale.
"""

from __future__ import annotations

import json
import logging
import os
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, ClassVar, TYPE_CHECKING

from agents.post_processor.utils.helpers import strip_think_blocks, truncate_middle

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard
    from agents.post_processor.agent.deps import AgentDeps
    from agents.post_processor.agent.tools.registry import ToolRegistry
    from agents.post_processor.session.manager import Session

logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_CHARS = 16_000


class SubAgentBase(ABC):
    """Shared machinery for every post-processor sub-agent dispatch."""

    # Class-level metadata provided by subclasses.
    name: ClassVar[str]
    slot: ClassVar[str]
    allowed_tools: ClassVar[frozenset[str]]

    def __init__(
        self,
        deps: "AgentDeps",
        bb: "Blackboard",
        session: "Session",
        tools: "ToolRegistry",
    ) -> None:
        self._deps = deps
        self._bb = bb
        self._session = session
        self._tools = tools

    # ── Subclass contract ───────────────────────────────────────────

    @abstractmethod
    def build_system_prompt(self) -> str: ...

    @abstractmethod
    def build_user_prompt(self) -> str: ...

    def build_system_blocks(self) -> list[str]:
        """Return the system prompt as ordered, individually cacheable blocks.

        Default: wraps ``build_system_prompt()`` in a single-block list. Override
        in sub-agents that have a static prefix followed by a separately-stable
        suffix (e.g. instructions + skill markdown) to enable a finer-grained
        cache breakpoint on the terminal block.
        """
        return [self.build_system_prompt()]

    # ── Driver loop ─────────────────────────────────────────────────

    async def run(self) -> None:
        """Provider→tool loop until the slot is committed or budget exhausts."""
        pre_revision = getattr(self._bb, self.slot).revision

        messages = self._assemble_messages()
        tool_defs = self._tools.get_definitions(allowed=self.allowed_tools)
        max_iter = self._deps.max_iterations_for(self.name)

        for _iteration in range(max_iter):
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
                self._bb.mark_failed(
                    self.slot, reason=f"LLM call failed: {exc}", agent=self.name
                )
                self._save_tagged_turns(messages)
                return

            self._record_usage(response)

            if response.has_tool_calls:
                assistant_msg: dict[str, Any] = {"role": "assistant"}
                if response.content:
                    assistant_msg["content"] = strip_think_blocks(response.content)
                assistant_msg["tool_calls"] = [
                    tc.to_openai_tool_call() for tc in response.tool_calls
                ]
                messages.append(assistant_msg)

                for tc in response.tool_calls:
                    result = await self._tools.execute(tc.name, tc.arguments)
                    truncated = truncate_middle(result, _TOOL_RESULT_MAX_CHARS)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": truncated,
                        }
                    )
            else:
                # Model returned final text without another tool call.
                break

            # Commit detection — compare to the pre-run snapshot, not a global status.
            current = getattr(self._bb, self.slot)
            if current.revision > pre_revision and current.status == "committed":
                break

        self._save_tagged_turns(messages)
        self._write_dispatch_log(messages, tool_defs=tool_defs)

        final = getattr(self._bb, self.slot)
        if final.revision == pre_revision and final.status != "failed":
            self._bb.mark_failed(
                self.slot,
                reason=(
                    f"{self.name} finished without committing "
                    f"(iterations={max_iter}, last_status={final.status})"
                ),
                agent=self.name,
            )

    # ── Helpers ─────────────────────────────────────────────────────

    def _assemble_messages(self) -> list[dict]:
        sys_blocks = self.build_system_blocks()
        if len(sys_blocks) == 1:
            sys_content: Any = sys_blocks[0]
        else:
            sys_content = [{"type": "text", "text": b} for b in sys_blocks]
        return [
            {"role": "system", "content": sys_content},
            {"role": "user", "content": self.build_user_prompt()},
        ]

    def _record_usage(self, response: Any) -> None:
        """Accumulate per-agent token counters in ONE batched record_metrics call.

        Blackboard.persist() runs on every record_metrics(), so we must batch all
        keys into a single call to avoid 6× write amplification per chat turn.
        Also registers the actually-served model on first hit per agent.
        """
        u = response.usage or {}
        if not u:
            return
        keys = (
            "prompt_tokens",
            "completion_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "cache_creation_5m_input_tokens",
            "cache_creation_1h_input_tokens",
        )
        new_metrics: dict[str, float] = {}
        for k in keys:
            metric_key = f"{self.name}.{k}"
            new_metrics[metric_key] = self._bb.metrics.get(metric_key, 0) + u.get(k, 0)
        self._bb.record_metrics(**new_metrics)
        served_model = getattr(response, "model", "") or ""
        if served_model and self.name not in self._bb.agent_models:
            self._bb.agent_models[self.name] = served_model
            self._bb.persist()

    def _write_dispatch_log(
        self,
        messages: list[dict],
        *,
        tool_defs: list[dict] | None = None,
    ) -> None:
        """Write this dispatch's messages to a per-run, per-agent JSONL file.

        Each file at ``{run_dir}/logs/{agent}_NNN.jsonl`` contains the full
        message history (system + user + assistant + tool calls) for one
        dispatch. If ``tool_defs`` is provided, also writes a sibling
        ``{agent}_NNN.tools.json`` so replay tests can reconstruct the exact
        request without polluting the JSONL "one message per line" contract.
        """
        workspace = getattr(self._bb, "workspace_run_dir", None)
        if not workspace:
            return
        try:
            log_dir = os.path.join(str(workspace), "logs")
            os.makedirs(log_dir, exist_ok=True)
            existing = [
                f for f in os.listdir(log_dir)
                if f.startswith(f"{self.name}_") and f.endswith(".jsonl")
            ]
            seq = len(existing) + 1
            out_path = os.path.join(log_dir, f"{self.name}_{seq:03d}.jsonl")
            with open(out_path, "w", encoding="utf-8") as f:
                for msg in messages:
                    try:
                        line = json.dumps(msg, default=str, ensure_ascii=False)
                    except Exception:
                        line = json.dumps(
                            json.loads(json.dumps(msg, default=str)),
                            ensure_ascii=False,
                        )
                    f.write(line + "\n")

            if tool_defs:
                tools_path = os.path.join(log_dir, f"{self.name}_{seq:03d}.tools.json")
                with open(tools_path, "w", encoding="utf-8") as f:
                    json.dump(tool_defs, f, default=str, ensure_ascii=False, indent=2)
        except Exception as exc:
            logger.warning("Failed to write dispatch log for %s: %s", self.name, exc)

    def _save_tagged_turns(self, messages: list[dict]) -> None:
        """Append this dispatch's messages to the shared session, tagged."""
        run_id = self._bb.run_id
        now = datetime.now(timezone.utc).isoformat()
        for msg in messages:
            if msg.get("role") == "system":
                continue
            if (
                msg.get("role") == "assistant"
                and not msg.get("content")
                and not msg.get("tool_calls")
            ):
                continue
            tagged = dict(msg)
            tagged.setdefault("timestamp", now)
            tagged["_agent"] = self.name
            tagged["_phase"] = self.slot
            tagged["_run_id"] = run_id
            try:
                self._session.add_message(tagged)
            except Exception:
                # Last-resort JSON-round-trip to guarantee serialisability.
                self._session.add_message(
                    json.loads(json.dumps(tagged, default=str))
                )
