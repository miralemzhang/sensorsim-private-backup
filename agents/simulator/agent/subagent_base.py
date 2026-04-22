"""Abstract base class for the six simulator sub-agents.

Each concrete sub-agent exposes a role-specific system prompt and an
``allowed_tools`` whitelist. The shared ``run`` method drives the
provider→tool→commit loop and enforces exit semantics:

- Commit detection uses a ``pre_revision`` snapshot captured *before* any LLM
  call, so revise cycles (where the slot was committed previously) still
  know whether *this* dispatch produced a new commit.
- Tool results are ``truncate_middle``-bounded to 16 000 chars.
- Assistant content is ``strip_think_blocks``-filtered before being appended
  to the message history so ``<think>`` noise does not leak into subsequent
  turns.
- LLM exceptions are converted to ``mark_failed`` — they never bubble up to
  the Orchestrator.
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, ClassVar, TYPE_CHECKING

from agents.post_processor.utils.helpers import strip_think_blocks, truncate_middle

if TYPE_CHECKING:
    from agents.post_processor.agent.tools.registry import ToolRegistry
    from agents.post_processor.session.manager import Session

    from agents.simulator.agent.blackboard import Blackboard
    from agents.simulator.agent.deps import AgentDeps

logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_CHARS = 16_000


class SubAgentBase(ABC):
    """Shared machinery for every sub-agent dispatch."""

    # Class-level metadata provided by subclasses.
    name: ClassVar[str]
    slot: ClassVar[str]                    # "scout" | "research" | "narrative" | ...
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

    # ── Driver loop ─────────────────────────────────────────────────

    async def run(self) -> None:
        """Run the provider→tool loop until the slot is committed or budget exhausts."""
        pre_revision = getattr(self._bb, self.slot).revision

        messages = self._assemble_messages()
        tool_defs = self._tools.get_definitions()
        max_iter = self._deps.max_iterations_for(self.name)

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
                self._bb.mark_failed(
                    self.slot, reason=f"LLM call failed: {exc}", agent=self.name
                )
                self._save_tagged_turns(messages)
                return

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

        final = getattr(self._bb, self.slot)
        if final.revision == pre_revision and final.status != "failed":
            # Exhausted iterations (or returned text) without committing.
            self._bb.mark_failed(
                self.slot,
                reason=f"{self.name} finished without committing "
                f"(iterations={max_iter}, last_status={final.status})",
                agent=self.name,
            )

    # ── Helpers ─────────────────────────────────────────────────────

    def _assemble_messages(self) -> list[dict]:
        return [
            {"role": "system", "content": self.build_system_prompt()},
            {"role": "user", "content": self.build_user_prompt()},
        ]

    def _save_tagged_turns(self, messages: list[dict]) -> None:
        """Append this dispatch's messages to the shared session, tagged."""
        run_id = self._bb.run_id
        now = datetime.now(timezone.utc).isoformat()
        for msg in messages:
            if msg.get("role") == "system":
                continue
            if msg.get("role") == "assistant" and not msg.get("content") and not msg.get("tool_calls"):
                continue
            tagged = dict(msg)
            tagged.setdefault("timestamp", now)
            tagged["_agent"] = self.name
            tagged["_phase"] = self.slot
            tagged["_run_id"] = run_id
            # Session expects JSON-serialisable content; arguments inside
            # tool_calls may be dicts — the SessionManager already uses
            # ``default=str`` when writing, so no further conversion needed.
            try:
                self._session.add_message(tagged)
            except Exception:
                # Last-resort JSON-round-trip to guarantee serialisability.
                self._session.add_message(
                    json.loads(json.dumps(tagged, default=str))
                )
