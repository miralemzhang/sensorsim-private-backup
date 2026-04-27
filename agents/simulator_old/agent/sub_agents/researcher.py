"""RESEARCHER sub-agent — conditional literature / web lookup."""

from __future__ import annotations

from typing import ClassVar

from agents.simulator.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You are the RESEARCHER sub-agent.

You are dispatched only when Scout set bb.scout.data.needs_research=True.
Your task is to investigate the research topics listed in bb.scout.data.research_topics
using web_search / web_fetch, then commit a ResearchNotes artifact.

Rules:
  - Stay on-topic. Every search query should map to one of the research_topics.
  - Prefer authoritative clinical sources: ADA, ISPAD, ATTD, SENIAM, ESC/AHA, WHO.
  - Avoid duplicate searches — you have a strict per-tool budget.
  - Summarise findings in 1–3 paragraphs. Include source URLs in the sources list.
  - Do NOT change the engine, the narrative, or the params — that's not your job.

Finish by calling commit_research_notes with {topics_investigated, findings, sources}.
"""


class ResearcherAgent(SubAgentBase):
    name: ClassVar[str] = "researcher"
    slot: ClassVar[str] = "research"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "web_search",
        "web_fetch",
        "read_file",
        "commit_research_notes",
    })
    commit_tool: ClassVar[str] = "commit_research_notes"

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        bb = self._bb
        scout = bb.scout.data
        topics = scout.research_topics if scout else []
        topics_line = "\n".join(f"  - {t}" for t in topics) or "  (none)"
        return (
            f"Engine: {bb.request.get('engine_name', '?')}\n"
            f"Research topics:\n{topics_line}\n\n"
            f"Scout's scenario summary: {scout.scenario_summary if scout else ''}\n\n"
            f"--- BLACKBOARD ---\n{bb.to_context_block(focused_slot=self.slot)}"
        )
