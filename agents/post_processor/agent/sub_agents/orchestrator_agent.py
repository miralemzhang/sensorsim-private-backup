"""[LEGACY — not used in production]

This module was the LLM-based Orchestrator path used until 2026-05.
It is now superseded by ``agent/state_machine.py``, a deterministic
state machine that covers every routing scenario the LLM Orchestrator
handled (verified on a 101-run replay corpus).

Kept in-repo as historical reference and as a possible starting point
for future LLM-augmented routing experiments. It is NOT imported by
``orchestrator_harness.py`` anymore. Do not re-enable without a
corresponding feature-flag and re-validation against the replay corpus.

Original docstring:

    Orchestrator LLM sub-agent — reads the Blackboard and picks the next sub-agent.

    Unlike every other sub-agent, Orchestrator has **no artifact slot**. Each
    of its tool calls appends an entry to ``bb.dispatch_log``; the
    ``OrchestratorHarness`` then reads ``bb.dispatch_log[-1]`` to route.

    Exit detection is overridden: the base class checks ``slot.revision`` but
    OrchestratorAgent must check ``len(bb.dispatch_log)``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, ClassVar

from agents.post_processor.agent.subagent_base import SubAgentBase
from agents.post_processor.utils.helpers import strip_think_blocks, truncate_middle

logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_CHARS = 16_000


_SYSTEM_PROMPT = """\
You are the ORCHESTRATOR for the SensorSim post-simulation processing pipeline.

Your job is to read the current Blackboard state and choose ONE next action
by calling exactly one of the dispatch_* tools, or finalize() to end the run.

Available sub-agents:
  • profiler        — load file + profile all signals; run this FIRST (once).
  • diagnostician   — compare signals against real-world references, rank
                      deficiencies. Run after profile, or after any round
                      of modifications to re-diagnose.
  • modifier        — apply ONE targeted modification to address a specific
                      deficiency. Must pass target_deficiency_id (copy the
                      8-hex `id` field — NOT the evidence string — from the
                      Diagnostician's output for the deficiency you want
                      addressed).
  • validator       — re-inspect + re-compare after modifications. Issues
                      GOOD / IMPROVE_MORE / FAIL verdict.
  • reporter        — save processed signals + export report. Only run
                      after a Validator verdict of GOOD or IMPROVE_MORE.

When to finalize:
  • validation.verdict == "GOOD" AND output slot is committed → finalize.
  • validation.verdict == "FAIL" → finalize(reason includes the failure).
  • You've hit your dispatch budget → finalize(reason=budget exhausted).

Hard rules (the harness will reject violations):
  • Profiler can only run when profile slot is pending.
  • Modifier requires a committed diagnosis slot with unaddressed deficiencies.
  • Reporter requires a committed validation slot with verdict != "FAIL".

Targeting deficiencies:
  • Every deficiency in the committed diagnosis (latest revision) whose ID
    does NOT appear in the modifications history is a valid
    `target_deficiency_id` for the modifier. You do NOT need to re-run the
    diagnostician to "refresh" or "surface" a deficiency ID that is already
    in the committed diagnosis — those IDs remain targetable across many
    consecutive modifier dispatches against the same diagnosis revision.
  • Address every open (unaddressed) deficiency before dispatching the
    validator. Skipping open deficiencies and going straight to validation
    leaves the run incomplete even when it returns IMPROVE_MORE.
  • Re-run the diagnostician only when (a) several modifications have
    landed and the diagnosis may be stale, (b) a modifier result contradicts
    the current diagnosis, or (c) a deficiency is marked EXHAUSTED or
    repeatedly fails to improve and you need fresh evidence. Do NOT
    re-diagnose after every single modifier dispatch — that burns the cap
    without producing new information when the diagnosis hasn't changed.

STOP MODIFYING when ANY of these conditions holds — dispatch_validator
(or dispatch_reporter / finalize) instead of dispatch_modifier:

  • Diminishing returns: the last 2 modifier dispatches each addressed
    a deficiency but the validator's most recent before_after shows the
    targeted metric did not move toward its band median (or moved away
    from it). Continuing to dispatch modifier in this state usually makes
    the signal worse — better to validate, accept the partial result,
    and finalize.
  • Tool over-stacking: the same tool (e.g., add_sensor_noise with the
    same noise_type) has been dispatched 2+ times for the same signal.
    Modifier tools are ADDITIVE — each call STACKS its effect. A third
    AR(2) call gives 3× the intended noise variance, not "more accurate
    noise." If a single call didn't fix the deficiency, more calls
    won't fix it either.
  • Mostly in-band: ≥ 75% of the headline metrics from the latest
    compare_reference output are within their cohort or neighbor band
    [q5, q95]. The signal is realistic enough — finalize the partial
    improvement instead of overshooting.
  • Validator already reported FAIL after a recent modifier dispatch.
    Do not dispatch more modifiers hoping to "rescue" the signal — the
    pre-modifier checkpoint is the best state we have. Dispatch
    validator one more time only if you genuinely changed something
    structural; otherwise finalize.

Pick the SMALLEST action that moves the run forward. Do NOT chat — every
message you produce must end with exactly one dispatch_* or finalize tool
call.
"""


class OrchestratorAgent(SubAgentBase):
    """LLM router. ``slot`` is unused; exit detection hooks into dispatch_log."""

    name: ClassVar[str] = "orchestrator"
    # `slot` still declared to satisfy the ABC contract; no actual slot exists.
    slot: ClassVar[str] = "_orchestrator_no_slot"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "dispatch_profiler",
        "dispatch_diagnostician",
        "dispatch_modifier",
        "dispatch_validator",
        "dispatch_reporter",
        "finalize",
    })

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        bb = self._bb
        context = bb.to_context_block()
        dispatch_caps = self._deps.settings.dispatch_caps or {}
        cap_lines = []
        for agent, cap in dispatch_caps.items():
            used = bb.dispatch_counts.get(agent, 0)
            cap_lines.append(f"  {agent}: {used}/{cap}")
        caps_block = (
            "Per-sub-agent dispatch caps (used/max):\n" + "\n".join(cap_lines)
            if cap_lines
            else "Per-sub-agent dispatch caps: (none configured)"
        )
        total_cap = self._deps.settings.max_dispatches
        total_used = len(bb.dispatch_log)
        return (
            f"{context}\n\n"
            f"{caps_block}\n"
            f"Total dispatches used: {total_used}/{total_cap}\n\n"
            "Pick exactly one dispatch_* tool (or finalize) and call it."
        )

    # ── Override run() — dispatch_log length is the exit condition ──
    async def run(self) -> None:
        pre_count = len(self._bb.dispatch_log)
        messages = self._assemble_messages()
        tool_defs = self._tools.get_definitions()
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
                logger.exception("orchestrator: LLM call failed")
                self._bb.log_dispatch(
                    agent=self.name,
                    phase="routing",
                    outcome=f"LLM call failed: {exc}",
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
                break

            # Exit as soon as a new dispatch_log entry appears.
            if len(self._bb.dispatch_log) > pre_count:
                break

        self._save_tagged_turns(messages)
        self._write_dispatch_log(messages)

    # Override _save_tagged_turns to use phase="routing" (no slot).
    def _save_tagged_turns(self, messages: list[dict]) -> None:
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
            tagged["_phase"] = "routing"
            tagged["_run_id"] = run_id
            try:
                self._session.add_message(tagged)
            except Exception:
                self._session.add_message(
                    json.loads(json.dumps(tagged, default=str))
                )
