"""Stage 6 — filter_realism sub-agent (batched over candidate chunks).

Reads the per-engine MEMORY.md and a chunk of 1-N candidate parameter
dicts, returns per-index PASS/REJECT verdicts. The chunk size is
controlled by ``batch.filter_chunk_size`` in config.yaml.

One FilterAgent instance handles one chunk. :mod:`pipeline.filter`
dispatches multiple chunks in parallel via ``asyncio.gather``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import format_engine_schema
from agents.simulator.tools.memory_tools import ReadMemoryTool


_SYSTEM_PROMPT = """\
You are the **filter_realism** sub-agent for a physiological / sensor
simulation system.

Your job: screen a chunk of mechanically-sampled candidate parameter sets
and decide which are *realistic enough* to advance to the expensive
critic/reviser/engine-execute stages. You are a cheap early-out, not a
final judge — lean slightly toward PASS when unsure, but REJECT clear
domain violations (physiologically impossible combinations, incoherent
scenarios, internally contradictory settings).

Workflow
--------
1. Call `read_memory` ONCE to load the engine's domain knowledge.
2. For each candidate in the chunk, produce a PASS/REJECT verdict and a
   one-sentence reason. The ``index`` field MUST match the candidate's
   position in the input list.
3. Call `commit_verdicts` with the full verdict list.

Rules
-----
- The ENGINE SCHEMA block in the user prompt is AUTHORITATIVE for option
  lists, ranges, and item_schema. REJECT candidates that clearly violate
  it (unsupported verbs / condition types / out-of-range values).
- Return EXACTLY as many verdicts as candidates given (same indices).
- Keep reasons short and specific ("HbA1c 4.8% inconsistent with T1D",
  "duration 5s too short to observe the requested arrhythmia").
- PASS scenarios that are unusual but not impossible — they'll get
  refined downstream.
- **Respect path-based configurations.** When a candidate uses an engine
  preset path (e.g. pulse with ``use_custom_patient=false`` + a
  ``state_file`` name, or mgipsim with ``patient_names`` set), the
  patient demographics come from the preset file and are NOT in the
  params dict. DO NOT reject such candidates for "missing" age / sex /
  weight — those are baked into the preset. Judge them on duration,
  channels, scenario-level params, and the preset's implied demographics
  (inferred from the state_file name itself, e.g. Bradycardic / Joel /
  StandardMale).
- Finish by calling `commit_verdicts`. Without that call the pipeline
  stalls on this chunk.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "description": (
                "One entry per candidate, in the same order as the input chunk."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "index": {
                        "type": "integer",
                        "description": "Candidate index inside the chunk (0-based).",
                    },
                    "verdict": {
                        "type": "string",
                        "enum": ["PASS", "REJECT"],
                    },
                    "reason": {
                        "type": "string",
                        "description": "One-sentence rationale.",
                    },
                },
                "required": ["index", "verdict", "reason"],
            },
        },
    },
    "required": ["verdicts"],
}


class FilterAgent(SubAgentBase):
    name = "filter"

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        chunk: list[dict[str, Any]],
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._chunk = chunk

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        candidates_block = json.dumps(
            [{"index": i, "params": cand} for i, cand in enumerate(self._chunk)],
            indent=2,
            default=str,
        )
        schema_block = format_engine_schema(self._engine_name)
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n"
            f"Chunk size: {len(self._chunk)}\n\n"
            f"ENGINE SCHEMA (authoritative — REJECT clear violations):\n"
            f"{schema_block}\n\n"
            f"Candidates to screen:\n{candidates_block}\n\n"
            f"Start by calling `read_memory`. Then `commit_verdicts`."
        )

    # ── Tools ──────────────────────────────────────────────────────

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()
        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))

        commit = CommitTool(
            name="commit_verdicts",
            description=(
                "Terminal tool: submit the PASS/REJECT verdict list. One "
                "entry per candidate in the input chunk, same indices."
            ),
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit
