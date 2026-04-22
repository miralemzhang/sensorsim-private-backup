"""Persistent parameter history for deduplication across sessions.

Phase 3 refactor: ``SaveParamRecordTool`` now reads its inputs from a
``Blackboard`` when one is supplied, falling back to the legacy ``_sim_data``
dict otherwise. ``LoadParamHistoryTool`` is unchanged — it only depends on
the workspace path.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard

logger = logging.getLogger(__name__)


def _is_blackboard(state: object) -> bool:
    from agents.simulator.agent.blackboard import Blackboard
    return isinstance(state, Blackboard)


class SaveParamRecordTool(Tool):
    """Save a parameter record to persistent history for deduplication."""

    name = "save_param_record"
    description = (
        "Save a generated parameter set to persistent history. "
        "This enables future runs to avoid generating duplicate scenarios."
    )

    def __init__(
        self,
        workspace: Path,
        state: "Blackboard | dict[str, Any] | None" = None,
    ) -> None:
        self._workspace = workspace
        self._state: Any = state if state is not None else {}

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Engine name (e.g., 'mgipsim', 'pulse', 'wimusim').",
                },
                "narrative_summary": {
                    "type": "string",
                    "description": "One-line summary of the narrative scenario.",
                },
                "params": {
                    "type": "object",
                    "description": "The parameter set that was used.",
                },
                "subject_profile": {
                    "type": "object",
                    "description": "Structured subject metadata (age, sex, conditions, etc.).",
                },
                "rationale": {
                    "type": "string",
                    "description": "Medical/physiological rationale for parameter choices.",
                },
                "output_path": {
                    "type": "string",
                    "description": "Path to the simulation output file.",
                },
            },
            "required": ["engine_name", "narrative_summary", "params"],
        }

    # ── Mode-aware reads ───────────────────────────────────────────

    def _reflection_passed(self) -> bool:
        if _is_blackboard(self._state):
            crit = self._state.critique
            return (
                crit.status == "committed"
                and crit.data is not None
                and crit.data.verdict == "PASS"
            )
        return bool(self._state.get("reflection", {}).get("overall_pass", False))

    # ── Execute ────────────────────────────────────────────────────

    async def execute(
        self,
        engine_name: str,
        narrative_summary: str,
        params: dict | str = "",
        subject_profile: dict | str = "",
        rationale: str = "",
        output_path: str = "",
        **_: Any,
    ) -> str:
        if isinstance(params, str):
            try:
                params = json.loads(params) if params else {}
            except json.JSONDecodeError:
                return f"Error: invalid JSON in params: {params!r}"
        if isinstance(subject_profile, str):
            try:
                subject_profile = json.loads(subject_profile) if subject_profile else {}
            except json.JSONDecodeError:
                subject_profile = {}

        ts = datetime.now(timezone.utc)
        record = {
            "timestamp": ts.isoformat(),
            "engine_name": engine_name,
            "narrative_summary": narrative_summary,
            "subject_profile": subject_profile,
            "params": params,
            "rationale": rationale,
            "reflection_passed": self._reflection_passed(),
            "output_path": output_path,
        }

        history_dir = self._workspace / "param_history" / engine_name
        history_dir.mkdir(parents=True, exist_ok=True)

        name_hash = hashlib.md5(narrative_summary.encode()).hexdigest()[:6]
        filename = f"{ts.strftime('%Y%m%d_%H%M%S')}_{name_hash}.json"
        filepath = history_dir / filename

        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2, default=str)

        logger.info("Saved param record: %s", filepath)
        return f"Parameter record saved to {filepath}"


class LoadParamHistoryTool(Tool):
    """Load previously generated parameter sets for deduplication."""

    name = "load_param_history"
    description = (
        "Load all previously generated parameter sets to check for duplicates. "
        "Optionally filter by engine name."
    )

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Filter by engine name, or omit for all engines",
                },
            },
            "required": [],
        }

    async def execute(self, engine_name: str | None = None, **_: Any) -> str:
        history_dir = self._workspace / "param_history"
        if not history_dir.exists():
            return "No parameter history found. This is the first simulation run."

        records: list[dict] = []

        if engine_name:
            engine_dirs = [history_dir / engine_name]
        else:
            engine_dirs = [d for d in history_dir.iterdir() if d.is_dir()]

        for engine_dir in engine_dirs:
            if not engine_dir.exists():
                continue
            for filepath in sorted(engine_dir.glob("*.json")):
                try:
                    with open(filepath, "r", encoding="utf-8") as f:
                        record = json.load(f)
                    records.append(record)
                except Exception as e:
                    logger.warning("Failed to load %s: %s", filepath, e)

        if not records:
            engine_note = f" for engine '{engine_name}'" if engine_name else ""
            return f"No parameter history found{engine_note}. This is the first simulation run."

        # Format output
        lines: list[str] = []
        by_engine: dict[str, list[dict]] = {}
        for r in records:
            eng = r.get("engine_name", "unknown")
            by_engine.setdefault(eng, []).append(r)

        for eng, eng_records in by_engine.items():
            lines.append(f"=== Parameter History for {eng} ({len(eng_records)} records) ===")
            lines.append("")

            for i, record in enumerate(eng_records, 1):
                ts = record.get("timestamp", "?")[:16]
                summary = record.get("narrative_summary", "(no summary)")
                reflection = "PASSED" if record.get("reflection_passed", False) else "FAILED"
                params = record.get("params", {})
                profile = record.get("subject_profile", {})

                lines.append(f"[{i}] {ts} -- \"{summary}\"")

                key_params = []
                for key in ["duration_s", "days", "age", "sex", "muscle",
                            "controller_name", "model_name", "state_file",
                            "channels", "poses", "excitation_profile"]:
                    if key in params:
                        val = params[key]
                        if isinstance(val, list) and len(val) > 3:
                            val = f"[{val[0]}, ..., {val[-1]}] ({len(val)} items)"
                        key_params.append(f"{key}={val}")

                for key in ["age", "sex", "conditions", "activity_level"]:
                    if key in profile and key not in params:
                        key_params.append(f"{key}={profile[key]}")

                if key_params:
                    lines.append(f"    Key params: {', '.join(key_params)}")
                lines.append(f"    Reflection: {reflection}")
                lines.append("")

        result = "\n".join(lines)
        if len(result) > 14000:
            result = result[:14000] + "\n\n... (truncated, showing most recent records)"

        return result
