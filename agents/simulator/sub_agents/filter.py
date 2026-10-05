"""Stage 6 — filter_realism sub-agent (batched over candidate chunks, single call).

Reads the batch's injected domain-memory block and a chunk of 1-N
candidate parameter dicts, returns per-index PASS/REJECT verdicts. The
chunk size is controlled by ``batch.filter_chunk_size`` in config.yaml.

One FilterAgent instance handles one chunk in ONE LLM turn (no memory
tools, ``force_commit``). :mod:`pipeline.filter` dispatches multiple
chunks in parallel via ``asyncio.gather``; all chunks share the same
system blocks, so the prompt cache serves schema + memory after the
first call.
"""

from __future__ import annotations

import json
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.sub_agents.critic import memory_system_block, schema_system_block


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
1. The DOMAIN MEMORY block (below) already holds every memory section
   relevant to this batch. There are no memory tools. Apply conditional
   rules ("If the scenario involves X ...") only when the user scenario
   query involves X. ONLY `[HARD]` rules (and untagged bullets of
   curated `Constraint:` sections) can justify REJECT; `[SOFT]` rules
   (preferences, "typical" values, diversity strategies) never do.
2. List ONLY the candidates you REJECT in `rejects`; every candidate not
   listed PASSes implicitly (do not write PASS entries — latency is
   proportional to what you write). Each reject carries the candidate's
   ``index`` (its position in the input list), a reason of at most 80
   characters and `rule`: a verbatim quote (12+ characters, copied
   exactly) of the memory bullet or ENGINE SCHEMA line the rejection is
   based on. A REJECT whose quote cannot be found in what you were shown
   is discarded (counts as PASS).
3. Call `commit_verdicts` — your only tool and your only turn. An empty
   `rejects` list means every candidate passes.

Rules
-----
- Every candidate you see has ALREADY passed the engine's own validation
  of the ENGINE SCHEMA (ranges, options, dependencies). Do not re-check
  numeric ranges yourself — you are not reliable at it and it is already
  done. Use the schema only to understand what a parameter means, and
  reject on schema grounds only for cross-parameter incompatibilities the
  schema text states explicitly (e.g. a model that does not support a
  controller).
- Indices refer to the input list of THIS chunk (0-based).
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
  scenario-level params, and the preset's implied demographics
  (inferred from the state_file name itself, e.g. Bradycardic / Joel /
  StandardMale).
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "rejects": {
            "type": "array",
            "description": (
                "ONLY the rejected candidates; every candidate not listed passes. "
                "Empty list = all pass."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "index": {
                        "type": "integer",
                        "description": "Candidate index inside the chunk (0-based).",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Max 80 characters.",
                    },
                    "rule": {
                        "type": "string",
                        "description": (
                            "Verbatim quote (12+ chars) of the memory bullet or schema "
                            "line the rejection relies on."
                        ),
                    },
                },
                "required": ["index", "reason", "rule"],
            },
        },
    },
    "required": ["rejects"],
}


class FilterAgent(SubAgentBase):
    name = "filter"
    force_commit = True

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        chunk: list[dict[str, Any]],
        memory_block: str = "",
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._chunk = chunk
        self._memory_block = memory_block

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> list[str]:
        return [
            _SYSTEM_PROMPT,
            schema_system_block(self._engine_name),
            memory_system_block(self._memory_block),
        ]

    def build_user_prompt(self) -> str:
        candidates_block = json.dumps(
            [{"index": i, "params": cand} for i, cand in enumerate(self._chunk)],
            indent=2,
            default=str,
        )
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n"
            f"Chunk size: {len(self._chunk)}\n\n"
            f"Candidates to screen:\n{candidates_block}\n\n"
            f"Screen every candidate and call `commit_verdicts`."
        )

    # ── Tools ──────────────────────────────────────────────────────

    def build_tools(self):
        registry = ToolRegistry()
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
