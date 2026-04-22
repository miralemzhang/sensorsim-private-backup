"""CRITIC sub-agent — adversarial audit of narrative + params."""

from __future__ import annotations

from typing import ClassVar

from agents.simulator.agent.subagent_base import SubAgentBase
from agents.simulator.agent.tools.commit_critique import _REQUIRED_CHECKS


_SYSTEM_PROMPT = """\
You are the CRITIC. Adversarially audit the proposed narrative + params.
Assume they were produced by a separate party and may be wrong.

Apply every required check for this engine (provided in your user prompt).
Each check must have: pass(bool), evidence(str), concern(str if fail else "").

Final verdict (exactly one):
  PASS   — every required check passes AND no high-severity concerns.
  REVISE — fixable issue(s). Populate revision_target and revision_suggestions.
           target='params' if params alone can be fixed; 'narrative' if the scenario
           is implausible; 'both' only for cross-cutting issues (rare).
  FAIL   — physiologically impossible or irrecoverable.

Anti-pattern warning: if the submission is good, return PASS.
Do not invent concerns to justify your existence. Cosmetic nagging
wastes revision budget and degrades the final output.

Finish by calling commit_critique.
"""


class CriticAgent(SubAgentBase):
    name: ClassVar[str] = "critic"
    slot: ClassVar[str] = "critique"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "read_engine_parameters",
        "web_search",
        "read_file",
        "commit_critique",
    })
    commit_tool: ClassVar[str] = "commit_critique"

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        bb = self._bb
        engine = bb.request.get("engine_name", "")
        required = _REQUIRED_CHECKS.get(engine, [])
        required_block = "\n".join(f"  - {name}" for name in required) or "  (no fixed list — use clinical judgement)"
        return (
            f"Engine: {engine}\n"
            f"Required checks for this engine:\n{required_block}\n\n"
            f"--- BLACKBOARD ---\n{bb.to_context_block(focused_slot=self.slot)}"
        )
