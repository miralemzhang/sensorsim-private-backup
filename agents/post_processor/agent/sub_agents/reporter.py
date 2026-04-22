"""Reporter sub-agent — saves processed signals and commits the OutputArtifact."""

from __future__ import annotations

from typing import ClassVar

from agents.post_processor.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You have a validated processing run. In order:
  1. Call save_processed (output_path from bb.request.output_path or default).
  2. Optionally call export_report for a human-readable summary.
  3. Verify the file exists (read_file on its path — header is enough).
  4. Call commit_output with an OutputArtifact payload.
Do NOT modify signals further. Do NOT re-validate.
"""


class ReporterAgent(SubAgentBase):
    name: ClassVar[str] = "reporter"
    slot: ClassVar[str] = "output"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "save_processed",
        "export_report",
        "read_file",
        "commit_output",
    })

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        bb = self._bb
        req = bb.request
        mods = bb.modifications.data.records if bb.modifications.data else []
        verdict = bb.validation.data.verdict if bb.validation.data else "(unknown)"
        return (
            f"output_path (user-requested): {req.get('output_path', '(default)')}\n"
            f"modification_count: {len(mods)}\n"
            f"verdict_at_save: {verdict}\n\n"
            "Save the processed file, optionally export a report, then call "
            "commit_output."
        )
