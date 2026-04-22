"""``commit_modification`` tool — Modifier's exit (append-style).

Uses ``Blackboard.append()`` to append one ``ModificationRecord`` to
``bb.modifications.data.records``. Before appending, cross-references the
``target_deficiency_id`` against the current diagnosis and rejects:

- unknown ids (not present in ``bb.diagnosis.data.deficiencies``),
- ``category == "report_only"`` deficiencies,
- ambient-binary deficiencies (``signal_type`` in ``BINARY_SIGNAL_TYPES``) —
  Modifier support for ambient signals is Future Work in rev 3.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.slot_schemas import (
    BINARY_SIGNAL_TYPES,
    ModificationHistory,
    ModificationRecord,
)
from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard


class CommitModificationTool(Tool):
    """Append a single ``ModificationRecord`` onto ``bb.modifications``."""

    name = "commit_modification"
    description = (
        "Commit one modification. target_deficiency_id MUST match a live "
        "Deficiency.id from the current diagnosis. Ambient (binary) "
        "deficiencies and report_only deficiencies are rejected."
    )

    def __init__(self, bb: "Blackboard") -> None:
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "tool_name": {
                    "type": "string",
                    "enum": [
                        "add_sensor_noise",
                        "add_signal_drift",
                        "add_motion_artifact",
                        "modify_signal_dynamics",
                    ],
                },
                "signal_name": {"type": "string"},
                "target_deficiency_id": {
                    "type": "string",
                    "description": "Exact 8-hex id of the Deficiency this addresses.",
                },
                "parameters": {
                    "type": "object",
                    "description": "Parameters passed to the modifier tool.",
                },
                "summary": {
                    "type": "string",
                    "description": "One-line summary of what was changed and why.",
                },
                "seed": {
                    "type": ["integer", "null"],
                    "description": "Optional RNG seed for reproducibility.",
                },
            },
            "required": [
                "tool_name",
                "signal_name",
                "target_deficiency_id",
                "parameters",
                "summary",
            ],
        }

    async def execute(self, **kwargs: Any) -> str:
        try:
            record = ModificationRecord.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: ModificationRecord validation failed:\n{e}"

        dx = self._bb.diagnosis.data
        if dx is None or self._bb.diagnosis.status != "committed":
            return (
                "Error: no committed diagnosis on the Blackboard. "
                "Modifier cannot commit a modification before Diagnostician."
            )
        target = next(
            (d for d in dx.deficiencies if d.id == record.target_deficiency_id),
            None,
        )
        if target is None:
            available = ", ".join(d.id for d in dx.deficiencies)
            return (
                f"Error: target_deficiency_id '{record.target_deficiency_id}' "
                f"not found in current diagnosis. Available ids: [{available}]."
            )
        if target.category == "report_only" or target.signal_type in BINARY_SIGNAL_TYPES:
            return (
                "Error: ambient binary sensor modification not supported in "
                "rev 3. Modifier should not have been dispatched for "
                f"deficiency id={target.id} (signal_type={target.signal_type}, "
                f"category={target.category})."
            )

        self._bb.append(
            "modifications",
            record,
            agent="modifier",
            container_factory=lambda: ModificationHistory(records=[]),
        )
        return (
            f"Appended modification (revision={self._bb.modifications.revision}, "
            f"total={len(self._bb.modifications.data.records)})."
        )
