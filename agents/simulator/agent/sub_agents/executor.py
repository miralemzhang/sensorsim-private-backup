"""EXECUTOR sub-agent — runs the engine and archives the param record.

Cost-mitigated: Haiku model + 4 max_iterations + low temperature. Allowed
tools are deliberately narrow (run_engine, save_param_record, commit_execution,
read_file, write_file).
"""

from __future__ import annotations

import json
from typing import ClassVar

from agents.simulator.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You have a validated narrative + params. In order:
  1. Call run_engine with the params from bb.params.data.
  2. Verify the output file exists (read_file on the reported output_path).
     If missing/empty, attempt one retry with the same params.
  3. Call save_param_record to archive the run for future dedup.
  4. Call commit_execution with the ExecutionArtifact.
Do not invent new parameters. Do not modify the narrative.

The blackboard snapshot below shows the validated params and the committed
critique verdict (which must be PASS for engine execution to proceed).
"""


class ExecutorAgent(SubAgentBase):
    name: ClassVar[str] = "executor"
    slot: ClassVar[str] = "execution"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "run_engine",
        "save_param_record",
        "commit_execution",
        "read_file",
        "write_file",
    })
    commit_tool: ClassVar[str] = "commit_execution"

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        bb = self._bb
        params = bb.params.data
        narrative = bb.narrative.data
        engine = bb.request.get("engine_name", "?")
        output_dir = bb.request.get("output_dir", "simulated_result")

        params_json = json.dumps(params.params, indent=2, default=str) if params else "{}"
        narrative_summary = (
            (narrative.narrative_text[:200] + "…")
            if narrative and len(narrative.narrative_text) > 200
            else (narrative.narrative_text if narrative else "")
        )

        return (
            f"Engine: {engine}\n"
            f"Output directory: {output_dir}\n\n"
            f"Validated params:\n```json\n{params_json}\n```\n\n"
            f"Narrative summary: {narrative_summary}\n\n"
            f"--- BLACKBOARD ---\n{bb.to_context_block(focused_slot=self.slot)}"
        )
