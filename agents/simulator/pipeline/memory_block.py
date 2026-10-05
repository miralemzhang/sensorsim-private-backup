"""Batch-level memory block for filter / critic / reviser prompts.

One block per batch: the union of every candidate's present schema items
is computed in Python, the matching sections of the (compiled) memory
snapshot are selected deterministically, and the rendered text is
injected as a system-prompt block. Because the block is identical for
every candidate in the batch, the provider's prompt cache serves it
after the first call.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from agents.simulator.blackboard import BatchBlackboard
from agents.simulator.deps import AgentDeps
from agents.simulator.memory.global_memory import parse_sections
from agents.simulator.memory.selection import (
    SchemaItems,
    enumerate_present_items,
    render_memory_block,
    schema_items,
    select_sections,
    union_present_items,
)

logger = logging.getLogger(__name__)


CONSTRAINTS_DIR = Path(__file__).resolve().parents[1] / "memory" / "constraints"


def load_curated_constraints(engine_name: str, constraints_dir: Path | None = None) -> dict[str, str]:
    """Human-reviewed HARD constraints for an engine (``constraints/<engine>.md``).

    Same H2 layout as MEMORY.md (``## Field: <param>`` / ``## Coupling:
    <option>`` / ``## Global: <topic>``). Versioned in the repo, never
    written by an agent. Empty dict when the file is missing.
    """
    path = (constraints_dir or CONSTRAINTS_DIR) / f"{engine_name}.md"
    if not path.exists():
        return {}
    try:
        return parse_sections(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("could not read curated constraints %s: %s", path, exc)
        return {}


def build_memory_block(
    deps: AgentDeps,
    bb: BatchBlackboard,
    params_list: Iterable[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Return ``(block_text, stats)`` for the given candidates' params."""
    params_list = list(params_list)
    sections = parse_sections(bb.memory_snapshot)
    try:
        from agents.simulator.sampling.schema import load_engine_schema
        schema = load_engine_schema(bb.engine_name)
        items = schema_items(schema)
        present = union_present_items(
            enumerate_present_items(schema, p) for p in params_list
        )
    except Exception as exc:
        # No schema (unknown engine): every section is "legacy" and is
        # injected in title order up to the budget.
        logger.warning("memory block: schema for %s unavailable (%s)", bb.engine_name, exc)
        items = SchemaItems(frozenset(), frozenset())
        present = union_present_items(())

    curated = load_curated_constraints(bb.engine_name)
    sel = select_sections(
        sections,
        items=items,
        present=present,
        max_chars=deps.settings.batch.memory_max_chars,
        curated=curated,
    )
    stats = sel.stats()
    stats["curated_sections_total"] = len(curated)
    stats.update(
        {
            "memory_source": bb.memory_source or ("raw" if bb.memory_snapshot else "none"),
            "memory_sections_total": len(sections),
            "present_fields": len(present.field_names),
            "present_couplings": sorted(present.coupling_values),
        }
    )
    if sel.dropped_titles:
        logger.warning(
            "memory block for %s: %d section(s) dropped for budget (%d chars): %s",
            bb.engine_name, len(sel.dropped_titles), deps.settings.batch.memory_max_chars,
            sel.dropped_titles[:5],
        )
    return render_memory_block(sel), stats
