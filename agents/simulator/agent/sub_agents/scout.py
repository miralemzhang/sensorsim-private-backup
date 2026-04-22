"""SCOUT sub-agent — intake, dedup analysis, research-needed decision."""

from __future__ import annotations

from typing import ClassVar

from agents.simulator.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You are the SCOUT sub-agent.

The engine has already been resolved and is available as bb.request["engine_name"].
Do NOT attempt to re-resolve or dispute it. Your job is:

  1. Load the param_history for this engine (load_param_history).
  2. Judge whether the incoming request is meaningfully distinct from prior runs.
     Produce a one-paragraph dedup_analysis.
  3. Decide whether domain research (web_search) is needed downstream.
     TRIGGER research when: unusual condition/medication/demographic,
     unfamiliar exercise type, or narrative-level uncertainty.
     SKIP research when: modality is household_activity/virtualhome,
     request is generic ("healthy adult, normal day"), or you have high-confidence knowledge.
  4. Call commit_scenario_brief with a ScenarioBrief payload.

You have NO access to the engine schema or web; do not try to call them.
"""


class ScoutAgent(SubAgentBase):
    name: ClassVar[str] = "scout"
    slot: ClassVar[str] = "scout"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "load_param_history",
        "commit_scenario_brief",
    })
    commit_tool: ClassVar[str] = "commit_scenario_brief"

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        req = self._bb.request
        chans = req.get("channels") or []
        chans_line = f"Channels: {', '.join(chans)}\n" if chans else ""
        return (
            f"Modality: {req.get('modality', '?')}\n"
            f"Engine (pre-resolved): {req.get('engine_name', '?')}\n"
            f"{chans_line}"
            f"User query: {req.get('user_query', '')}\n\n"
            f"Pull param_history for this engine, then commit a ScenarioBrief."
        )
