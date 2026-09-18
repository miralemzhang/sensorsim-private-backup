"""Compiled memory: consolidated, convention-keyed view of MEMORY.md.

``MEMORY.md`` is an append-only log written by the primer across runs. It
grows monotonically, accumulates near-duplicate sections (three
``Coupling: ... (bi_step) ...`` variants, one 24k-char ``Coupling:
T1DM.ExtHovorka`` built from ~20 appends) and mostly free-form titles
that cannot be looked up by schema item. ``MEMORY.compiled.md`` is the
read-side view: one clean section per schema item plus a few
``Global:`` sections, produced by :class:`ConsolidatorAgent` once per
job (``prime``) and consumed by filter / critic / reviser through
:mod:`agents.simulator.memory.selection`.

Incremental
-----------
Raw sections are grouped by the schema item their title refers to
(``plan_groups``); free-form sections are chunked. Each group carries a
content hash; ``MEMORY.compiled.meta.json`` caches the LLM output per
group hash, so a job only re-consolidates groups the primer touched.
Titles produced by more than one group are merged in a second pass, and
all ``Global:`` sections get a final merge pass (they were consolidated
per chunk and tend to come out as near-duplicates under different titles).

Failure policy
--------------
Fail-open, never lossy: a group whose LLM call fails is emitted with its
raw sections verbatim (not cached, retried next job). If MEMORY.md is
empty the compiled file is written empty too. Readers fall back to raw
MEMORY.md when no compiled file exists.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.simulator.deps import AgentDeps
from agents.simulator.memory.global_memory import GlobalMemory, parse_sections
from agents.simulator.memory.selection import (
    CONSTRAINT_PREFIX,
    COUPLING_PREFIX,
    FIELD_PREFIX,
    GLOBAL_PREFIX,
    SchemaItems,
    classify_title,
    schema_items,
    valid_section_title,
)
from agents.simulator.sampling.schema import EngineSchema
from agents.simulator.sub_agents.consolidator import (
    ConsolidatorAgent,
    parse_sections_payload,
)
from agents.simulator.tracing import trace_scope

logger = logging.getLogger(__name__)

META_VERSION = 1


@dataclass
class Group:
    group_id: str
    kind: str                       # "item" | "global" | "merge"
    target_title: str | None
    sources: list[tuple[str, str]]  # (raw_title, body)

    @property
    def source_hash(self) -> str:
        h = hashlib.sha256()
        for t, b in self.sources:
            h.update(t.encode("utf-8"))
            h.update(b"\x00")
            h.update(b.encode("utf-8"))
            h.update(b"\x01")
        return h.hexdigest()


@dataclass
class ConsolidationReport:
    skipped: bool = False
    reason: str = ""
    groups: int = 0
    cached: int = 0
    llm_calls: int = 0
    failed: int = 0
    invalid_titles_coerced: int = 0
    raw_chars: int = 0
    compiled_chars: int = 0
    compiled_sections: int = 0
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "skipped": self.skipped,
            "reason": self.reason,
            "groups": self.groups,
            "cached": self.cached,
            "llm_calls": self.llm_calls,
            "failed": self.failed,
            "invalid_titles_coerced": self.invalid_titles_coerced,
            "raw_chars": self.raw_chars,
            "compiled_chars": self.compiled_chars,
            "compiled_sections": self.compiled_sections,
        }


# ── Planning (pure) ──────────────────────────────────────────────────


def _chunk(sources: list[tuple[str, str]], max_chars: int) -> list[list[tuple[str, str]]]:
    chunks: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    size = 0
    for t, b in sources:
        if cur and size + len(b) > max_chars:
            chunks.append(cur)
            cur, size = [], 0
        cur.append((t, b))
        size += len(b)
    if cur:
        chunks.append(cur)
    return chunks


def plan_groups(
    raw_sections: dict[str, str],
    items: SchemaItems,
    *,
    group_max_chars: int,
) -> list[Group]:
    """Group raw sections by canonical schema item; chunk the rest."""
    item_sources: dict[str, list[tuple[str, str]]] = {}
    global_sources: list[tuple[str, str]] = []
    for title, body in raw_sections.items():
        layer, matched = classify_title(title, items)
        if layer in ("exact", "token"):
            key = matched[0]
            prefix = FIELD_PREFIX if key in items.field_names else COUPLING_PREFIX
            item_sources.setdefault(f"{prefix}{key}", []).append((title, body))
        else:
            global_sources.append((title, body))

    groups: list[Group] = []
    for canonical in sorted(item_sources):
        chunks = _chunk(item_sources[canonical], group_max_chars)
        for i, chunk in enumerate(chunks):
            gid = canonical if len(chunks) == 1 else f"{canonical}#{i}"
            groups.append(Group(gid, "item", canonical, chunk))
    for i, chunk in enumerate(_chunk(sorted(global_sources), group_max_chars)):
        groups.append(Group(f"global#{i}", "global", None, chunk))
    return groups


def _coerce_title(title: str, items: SchemaItems) -> tuple[str, bool]:
    """Return (valid_title, coerced). Invalid titles become ``Global: <title>``."""
    title = title.strip()
    if valid_section_title(title, items) is None:
        return title, False
    stripped = title
    for p in (FIELD_PREFIX, COUPLING_PREFIX, GLOBAL_PREFIX):
        if stripped.startswith(p):
            stripped = stripped[len(p):].strip()
    return f"{GLOBAL_PREFIX}{stripped or 'untitled'}", True


def render_compiled(
    sections: dict[str, str],
    *,
    engine_name: str,
    schema: EngineSchema,
    source_sha256: str,
) -> str:
    """Deterministic rendering: Field (schema order) → Coupling → Global."""
    order = {name: i for i, name in enumerate(schema.parameters)}

    def key(title: str) -> tuple[int, int, str]:
        if title.startswith(FIELD_PREFIX):
            return (0, order.get(title[len(FIELD_PREFIX):], 10**6), title)
        if title.startswith(COUPLING_PREFIX):
            return (1, 0, title)
        if title.startswith(GLOBAL_PREFIX):
            return (2, 0, title)
        return (3, 0, title)

    lines = [
        f"# {engine_name} compiled domain knowledge",
        "",
        f"<!-- generated from MEMORY.md sha256={source_sha256}; do not edit — "
        "edit MEMORY.md and re-run `python -m agents.simulator prime` -->",
        "",
    ]
    for title in sorted(sections, key=key):
        lines.append(f"## {title}")
        lines.append("")
        lines.append(sections[title].strip())
        lines.append("")
    return "\n".join(lines)


_BULLET_RE = re.compile(r"^(\s*[-*•]\s+)(?!\**\[(?:HARD|SOFT)\])(?=\S)", re.MULTILINE | re.IGNORECASE)


def tag_untagged_bullets(body: str) -> str:
    """Make rule strength explicit: an untagged bullet is SOFT by definition
    (the critic treats it so anyway; tagging it keeps the file self-describing)."""
    return _BULLET_RE.sub(lambda m: f"{m.group(1)}[SOFT] ", body)


# ── Meta cache ───────────────────────────────────────────────────────


def _read_meta(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and payload.get("version") == META_VERSION:
            return payload
    except Exception as exc:
        logger.warning("compiled meta %s unreadable (%s); ignoring", path, exc)
    return {}


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ── Driver ───────────────────────────────────────────────────────────


async def consolidate_memory(
    deps: AgentDeps,
    *,
    engine_name: str,
    schema: EngineSchema,
    concurrency: int = 4,
    group_max_chars: int = 24_000,
    force: bool = False,
) -> ConsolidationReport:
    """Build/refresh ``MEMORY.compiled.md`` from ``MEMORY.md``.

    ``force=True`` ignores both the "unchanged" shortcut and the per-group
    cache, i.e. every group is re-consolidated by the LLM (use after
    changing the consolidator prompt or model)."""
    mem = GlobalMemory(workspace=Path(deps.workspace), engine_name=engine_name)
    # Consolidate the VERIFIED view when one exists (memory/verify.py);
    # raw MEMORY.md is the primer's append log and may contain bullets the
    # verifier rejected.
    verified_file = mem.dir / "MEMORY.verified.md"
    raw = verified_file.read_text(encoding="utf-8") if verified_file.exists() else mem.read()
    report = ConsolidationReport(raw_chars=len(raw))
    items = schema_items(schema)
    source_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    report.details["source"] = "verified" if verified_file.exists() else "raw"

    meta = _read_meta(mem.compiled_meta_file)
    if (
        not force
        and meta.get("source_sha256") == source_sha
        and mem.compiled_file.exists()
    ):
        report.skipped = True
        report.reason = "MEMORY.md unchanged since last consolidation"
        report.compiled_chars = len(mem.read_compiled())
        return report

    raw_sections = parse_sections(raw)
    # Executable constraints ("Constraint: ..." sections) are copied through
    # verbatim: their predicate / derivation lines are machine-read and must
    # not be paraphrased, merged or re-filed under Field: sections.
    passthrough = {t: b for t, b in raw_sections.items() if t.startswith(CONSTRAINT_PREFIX)}
    raw_sections = {t: b for t, b in raw_sections.items() if t not in passthrough}
    if not raw_sections:
        final_pt = {t: tag_untagged_bullets(b) for t, b in passthrough.items()}
        text = render_compiled(final_pt, engine_name=engine_name, schema=schema, source_sha256=source_sha)
        mem.write_compiled(text)
        _write_json_atomic(mem.compiled_meta_file, {
            "version": META_VERSION, "source_sha256": source_sha, "groups": {},
            "generated_at": datetime.now(timezone.utc).isoformat(),
        })
        report.reason = "MEMORY.md empty" if not passthrough else "constraints only (no LLM consolidation needed)"
        report.compiled_chars = len(text)
        report.compiled_sections = len(final_pt)
        return report

    cached_groups: dict[str, Any] = dict(meta.get("groups") or {})
    allowed_fields = list(schema.parameters.keys())
    allowed_options = sorted(items.coupling_values)
    semaphore = asyncio.Semaphore(max(1, concurrency))
    new_cache: dict[str, Any] = {}

    async def run_group(group: Group) -> list[tuple[str, str]]:
        cached = None if force else cached_groups.get(group.group_id)
        if isinstance(cached, dict) and cached.get("source_hash") == group.source_hash:
            report.cached += 1
            new_cache[group.group_id] = cached
            return [(s["title"], s["body"]) for s in cached.get("sections", [])]
        async with semaphore:
            with trace_scope(stage="consolidate", group_id=group.group_id):
                agent = ConsolidatorAgent(
                    deps,
                    engine_name=engine_name,
                    target_title=group.target_title,
                    sources=group.sources,
                    allowed_fields=allowed_fields,
                    allowed_options=allowed_options,
                )
                report.llm_calls += 1
                result = await agent.run()
        out = parse_sections_payload(result.output) if result.committed else []
        if not out:
            report.failed += 1
            logger.warning(
                "consolidator failed for group %s (%s); keeping raw sections",
                group.group_id, result.error or "empty output",
            )
            return list(group.sources)  # fail-open, lossless, not cached
        validated: list[tuple[str, str]] = []
        for title, body in out:
            fixed, coerced = _coerce_title(title, items)
            if coerced:
                report.invalid_titles_coerced += 1
                logger.warning("consolidator emitted invalid title %r -> %r", title, fixed)
            validated.append((fixed, body))
        new_cache[group.group_id] = {
            "source_hash": group.source_hash,
            "sections": [{"title": t, "body": b} for t, b in validated],
        }
        return validated

    groups = plan_groups(raw_sections, items, group_max_chars=group_max_chars)
    report.groups = len(groups)
    outputs = await asyncio.gather(*(run_group(g) for g in groups))

    # Merge by title; titles produced by >1 group get a second pass.
    by_title: dict[str, list[str]] = {}
    for secs in outputs:
        for title, body in secs:
            by_title.setdefault(title, []).append(body)
    multi = [t for t, bodies in by_title.items() if len(bodies) > 1]
    if multi:
        merge_groups = [
            Group(f"{t}#merge", "merge", t if valid_section_title(t, items) is None else None,
                  [(t, b) for b in by_title[t]])
            for t in sorted(multi)
        ]
        report.groups += len(merge_groups)
        merged = await asyncio.gather(*(run_group(g) for g in merge_groups))
        for t in multi:
            by_title.pop(t)
        for secs in merged:
            for title, body in secs:
                by_title.setdefault(title, []).append(body)

    # Global sections came out of independent chunks, so near-duplicate
    # "strategy" sections survive under different titles. One more pass
    # over ALL Global: sections (chunked, cached like any group) merges them.
    global_titles = sorted(t for t in by_title if t.startswith(GLOBAL_PREFIX))
    if len(global_titles) > 1:
        global_sources = [(t, "\n\n".join(by_title[t])) for t in global_titles]
        gfinal = [
            Group(f"global-final#{i}", "global", None, chunk)
            for i, chunk in enumerate(_chunk(global_sources, group_max_chars))
        ]
        report.groups += len(gfinal)
        merged = await asyncio.gather(*(run_group(g) for g in gfinal))
        for t in global_titles:
            by_title.pop(t)
        for secs in merged:
            for title, body in secs:
                by_title.setdefault(title, []).append(body)

    final = {t: tag_untagged_bullets("\n\n".join(bodies)) for t, bodies in by_title.items()}
    for t, b in passthrough.items():
        final[t] = tag_untagged_bullets(b)
    text = render_compiled(final, engine_name=engine_name, schema=schema, source_sha256=source_sha)
    mem.write_compiled(text)
    _write_json_atomic(mem.compiled_meta_file, {
        "version": META_VERSION,
        "source_sha256": source_sha if report.failed == 0 else None,
        "groups": new_cache,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })
    report.compiled_chars = len(text)
    report.compiled_sections = len(final)
    return report
