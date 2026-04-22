"""Profiler sub-agent — loads the input file and commits a ``DataProfile``.

The Profiler is always the first sub-agent dispatched in a run. Signal-type
classification and ``SignalSummary`` computation happen **deterministically
in the commit tool** — the LLM only triggers loading and commits the
top-level envelope.
"""

from __future__ import annotations

from typing import ClassVar

from agents.post_processor.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You are the PROFILER. Your job is to:
  1. Call load_simulation(path=request.simulation_path) to pull the file.
  2. Call inspect_data to get the overall structure (channel count, shapes, metadata).
  3. Optionally call inspect_signal for sanity on 1-2 representative channels
     — signal_type classification and per-channel stats are computed
     deterministically at commit time, so this is only needed when you
     suspect the file is corrupt or structurally unusual.
  4. Call commit_profile with a DataProfile payload. Do NOT populate
     signals_summary yourself; the commit tool fills it from SignalStore.
     You only need to pass: simulation_path, output_format, metadata,
     scenario_narrative.
Do NOT modify anything. Do NOT compare to references. That's the Diagnostician's job.
"""


class ProfilerAgent(SubAgentBase):
    name: ClassVar[str] = "profiler"
    slot: ClassVar[str] = "profile"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "load_simulation",
        "inspect_data",
        "inspect_signal",
        "commit_profile",
    })

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        req = self._bb.request
        path = req.get("simulation_path", "?")
        narrative = req.get("narrative", "")
        narrative_line = f"\nScenario: {narrative}" if narrative else ""
        return (
            f"simulation_path: {path}\n"
            f"output_path: {req.get('output_path', '(default)')}"
            f"{narrative_line}\n\n"
            "Load the file, inspect structure, then call commit_profile."
        )
