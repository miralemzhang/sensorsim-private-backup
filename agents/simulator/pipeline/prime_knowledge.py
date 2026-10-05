"""Stage 2 — prime_knowledge (+ memory consolidation).

Two modes:

* **prime** (``skip=False``): run the :class:`PrimerAgent` once
  (fail-open), then consolidate ``MEMORY.md`` into ``MEMORY.compiled.md``
  (fail-open, lossless — see :mod:`agents.simulator.memory.compiled`).
  Intended to run ONCE PER JOB via ``python -m agents.simulator prime``.
* **skip** (``skip=True``, ``generate --skip-primer``): no LLM at all;
  just load the memory snapshot for this batch.

In both modes the batch snapshot (``bb.memory_snapshot``) is the compiled
memory when it exists, else the raw MEMORY.md (``bb.memory_source`` says
which). Downstream stages select sections from the snapshot in Python.
"""

from __future__ import annotations

import logging
from pathlib import Path

from agents.post_processor.config.schema import WebConfig

from agents.simulator.blackboard import BatchBlackboard
from agents.simulator.deps import AgentDeps
from agents.simulator.memory.global_memory import GlobalMemory, parse_sections
from agents.simulator.sub_agents.primer import PrimerAgent

logger = logging.getLogger(__name__)


PRIMED_DIR = "primed"   # memory/<engine>/primed/<query_fingerprint>.json — one per query


def _check_plans_done(bb: BatchBlackboard) -> None:
    """The primer's `plans_done` is self-reported: a plan marked ``filled``
    while nothing was appended in this run is a false claim (seen when
    every ``append_constraint`` call was rejected). Record the mismatch
    so the run summary does not read as a success."""
    st = bb.stats.get("primer") or {}
    plans = ((st.get("output") or {}).get("plans_done") or []) if isinstance(st.get("output"), dict) else []
    claimed = sum(1 for p in plans if isinstance(p, dict) and str(p.get("status", "")).lower() == "filled")
    research = st.get("research") or {}
    written = len(research.get("constraints") or []) + len(research.get("appends") or [])
    st["plans_filled_claimed"] = claimed
    st["bullets_written"] = written
    if claimed and not written:
        st["plans_done_inconsistent"] = True
        logger.warning(
            "primer reported %d plan(s) as filled but wrote no bullet (every append was rejected?); "
            "constraints_rejected=%d", claimed, len(research.get("constraints_rejected") or []),
        )
    # Section-level check: the summary may claim some sections that were
    # written and some that were not (seen 2026-09-18 on wimusim: one query
    # constraint written, three rejected constraints reported as written), so
    # the all-or-nothing test above misses it.
    touched = (st.get("output") or {}).get("sections_touched") if isinstance(st.get("output"), dict) else None
    claimed_sections = [str(s).strip() for s in (touched or []) if str(s).strip()]
    written_sections = {str(r.get("section", "")).strip()
                        for r in (research.get("constraints") or []) + (research.get("appends") or [])
                        if isinstance(r, dict)}
    unwritten = [s for s in claimed_sections if s not in written_sections]
    st["sections_claimed_not_written"] = unwritten
    if unwritten:
        st["plans_done_inconsistent"] = True
        logger.warning(
            "primer claims %d section(s) it never wrote (their appends were rejected): %s",
            len(unwritten), unwritten,
        )


from agents.simulator.memory.global_memory import query_fingerprint  # noqa: E402  (re-exported)


def _marker_path(mem: GlobalMemory, user_query: str) -> Path:
    return mem.dir / PRIMED_DIR / f"{query_fingerprint(user_query)}.json"


def write_primed_marker(mem: GlobalMemory, *, user_query: str, run_id: str) -> None:
    """Record that `prime` ran for this query. One file per query, so jobs
    on the same engine with different queries never invalidate each other."""
    import json
    import os
    import uuid
    from datetime import datetime, timezone
    path = _marker_path(mem, user_query)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "query_fingerprint": query_fingerprint(user_query),
        "query": user_query,
        "run_id": run_id,
        "primed_at": datetime.now(timezone.utc).isoformat(),
    }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def primed_for_query(mem: GlobalMemory, user_query: str) -> tuple[bool, str]:
    """(ok, detail): has `prime` been run for this query (any time)?"""
    import json
    path = _marker_path(mem, user_query)
    if not path.exists():
        others = sorted(p.stem for p in (mem.dir / PRIMED_DIR).glob("*.json")) if (mem.dir / PRIMED_DIR).exists() else []
        return False, (
            f"no prime has been run for this query (fingerprint {query_fingerprint(user_query)}); "
            f"primed queries for this engine: {others or 'none'}"
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"unreadable marker {path.name}: {exc}"
    return True, f"primed {payload.get('primed_at')} by {payload.get('run_id')}"


class NotPrimedError(RuntimeError):
    """Raised when --skip-primer is used for a query that was never primed."""


def consolidation_input(mem: GlobalMemory) -> str:
    """Text consolidation is built from: the verified view if present, else raw."""
    vf = mem.dir / "MEMORY.verified.md"
    return vf.read_text(encoding="utf-8") if vf.exists() else mem.read()


def compiled_freshness(mem: GlobalMemory) -> str:
    """'fresh' | 'partial' | 'stale' | 'unverified' for MEMORY.compiled.md."""
    import hashlib
    import json
    try:
        meta = json.loads(mem.compiled_meta_file.read_text(encoding="utf-8"))
    except Exception:
        return "unverified"
    recorded = meta.get("source_sha256")
    current = hashlib.sha256(consolidation_input(mem).encode("utf-8")).hexdigest()
    if recorded is None:
        # Written after a run with failed groups: usable, raw kept for them.
        return "partial"
    return "fresh" if recorded == current else "stale"


def snapshot_memory(deps: AgentDeps, bb: BatchBlackboard) -> None:
    """Load compiled (preferred) or raw memory into the blackboard.

    The compiled file is used only when consolidation is enabled and it
    has sections. Its freshness (meta sha256 vs current MEMORY.md) is
    recorded in ``memory_source`` and warned about when stale, so a job
    whose `prime` step failed after the primer appended does not silently
    read last job's view.
    """
    mem = GlobalMemory(workspace=Path(deps.workspace), engine_name=bb.engine_name)
    compiled = mem.read_compiled() if deps.settings.batch.memory_consolidation else ""
    if compiled.strip() and parse_sections(compiled):
        freshness = compiled_freshness(mem)
        bb.memory_snapshot = compiled
        bb.memory_source = "compiled" if freshness == "fresh" else f"compiled-{freshness}"
        if freshness == "stale":
            logger.warning(
                "compiled memory for %s is STALE: MEMORY.md changed since the last "
                "consolidation. Re-run `python -m agents.simulator prime`.",
                bb.engine_name,
            )
    else:
        raw = mem.read()
        bb.memory_snapshot = raw
        bb.memory_source = "raw" if raw.strip() else "none"
        if raw.strip() and deps.settings.batch.memory_consolidation:
            logger.warning(
                "no compiled memory for %s; falling back to raw MEMORY.md "
                "(%d chars). Run `python -m agents.simulator prime` first.",
                bb.engine_name, len(raw),
            )
    # Scenario constraints of THIS query (verified view when it exists) join
    # the snapshot so filter / critic / rule_check see them; other queries'
    # files are never read.
    qtext = mem.read_query_constraints(bb.user_query) if bb.user_query else ""
    if qtext.strip():
        import re as _re
        qbody = _re.sub(r"^#\s+.*$", "", qtext, flags=_re.MULTILINE).strip()
        if parse_sections(qbody):
            bb.memory_snapshot = (bb.memory_snapshot.rstrip() + "\n\n" + qbody + "\n") if bb.memory_snapshot.strip() else qbody + "\n"
            bb.memory_source = f"{bb.memory_source or 'none'}+query"
    bb.memory_section_titles = list(parse_sections(bb.memory_snapshot).keys())


async def run_query_verification(deps: AgentDeps, bb: BatchBlackboard) -> None:
    """Verify the scenario constraints the primer wrote for this query
    (citation "query"); fail-open like the memory verification."""
    if not getattr(deps.settings.batch, "memory_verification", True):
        bb.stats["verification_query"] = {"skipped": True, "reason": "memory_verification=false"}
        return
    try:
        from agents.simulator.memory.verify import verify_query_constraints
        from agents.simulator.sampling.schema import load_engine_schema
        schema = None
        try:
            schema = load_engine_schema(bb.engine_name)
        except Exception:
            pass
        bb.stats["verification_query"] = await verify_query_constraints(
            deps, engine_name=bb.engine_name, user_query=bb.user_query, schema=schema)
    except Exception as exc:
        bb.stats["verification_query"] = {"skipped": True, "error": f"{exc.__class__.__name__}: {exc}"}
        logger.exception("query-constraint verification failed (fail-open: raw query constraints are used)")


async def run_verification(deps: AgentDeps, bb: BatchBlackboard) -> None:
    if not deps.settings.batch.memory_verification:
        bb.stats["verification"] = {"skipped": True, "reason": "memory_verification=false"}
        return
    try:
        from agents.simulator.memory.verify import verify_memory
        from agents.simulator.sampling.schema import load_engine_schema
        schema = None
        try:
            schema = load_engine_schema(bb.engine_name)
        except Exception:
            pass
        bb.stats["verification"] = await verify_memory(
            deps, engine_name=bb.engine_name, schema=schema,
            concurrency=deps.settings.batch.consolidation_concurrency,
        )
    except Exception as exc:
        logger.exception("memory verification failed (fail-open: consolidation reads raw MEMORY.md)")
        bb.stats["verification"] = {"skipped": True, "error": f"{exc.__class__.__name__}: {exc}"}


async def run_consolidation(deps: AgentDeps, bb: BatchBlackboard, *, force: bool = False) -> None:
    if not deps.settings.batch.memory_consolidation:
        bb.stats["consolidation"] = {"skipped": True, "reason": "memory_consolidation=false"}
        return
    try:
        from agents.simulator.memory.compiled import consolidate_memory
        from agents.simulator.sampling.schema import load_engine_schema
        schema = load_engine_schema(bb.engine_name)
        report = await consolidate_memory(
            deps,
            engine_name=bb.engine_name,
            schema=schema,
            concurrency=deps.settings.batch.consolidation_concurrency,
            group_max_chars=deps.settings.batch.consolidation_group_max_chars,
            force=force,
        )
        bb.stats["consolidation"] = report.to_dict()
        logger.info("consolidation -> %s", report.to_dict())
    except Exception as exc:
        logger.exception("memory consolidation failed (fail-open)")
        bb.stats["consolidation"] = {"skipped": True, "error": f"{exc.__class__.__name__}: {exc}"}


async def run_planner(deps: AgentDeps, bb: BatchBlackboard) -> list[dict]:
    """Constraint planner (query + schema -> research agenda). Fail-open:
    an empty plan lets the primer derive its own."""
    max_plans = int(getattr(deps.settings, "primer_plan_max", 12) or 0)
    if max_plans <= 0:
        bb.stats["planner"] = {"skipped": True, "reason": "primer_plan_max=0"}
        return []
    try:
        from agents.simulator.sampling.schema import load_engine_schema
        known = set(load_engine_schema(bb.engine_name).parameters)
    except Exception as exc:
        bb.stats["planner"] = {"skipped": True, "error": f"schema unavailable: {exc}"}
        return []
    from agents.simulator.sub_agents.planner import ConstraintPlannerAgent, validate_plans
    try:
        res = await ConstraintPlannerAgent(deps, engine_name=bb.engine_name, user_query=bb.user_query).run()
    except Exception as exc:
        logger.exception("planner failed (fail-open)")
        bb.stats["planner"] = {"skipped": True, "error": f"{exc.__class__.__name__}: {exc}"}
        return []
    raw = (res.output or {}).get("plans") if res.committed else None
    plans, rejected = validate_plans(list(raw or []), known, max_plans=max_plans)
    bb.stats["planner"] = {
        "committed": res.committed, "error": res.error, "proposed": len(raw or []),
        "kept": len(plans), "rejected": rejected, "plans": plans,
        "skipped_by_model": list((res.output or {}).get("skipped") or []),
    }
    logger.info("planner -> %d/%d plans kept: %s", len(plans), len(raw or []), [p["name"] for p in plans])
    return plans


async def run_prime_knowledge(
    deps: AgentDeps,
    bb: BatchBlackboard,
    *,
    web_config: WebConfig | None = None,
    skip: bool = False,
    force_consolidation: bool = False,
    allow_unprimed: bool = False,
    source_registry=None,
) -> None:
    mem = GlobalMemory(workspace=Path(deps.workspace), engine_name=bb.engine_name)
    if skip:
        ok, detail = primed_for_query(mem, bb.user_query)
        if not ok and not allow_unprimed:
            raise NotPrimedError(
                f"--skip-primer refused for engine {bb.engine_name}: {detail}. "
                f"Run `python -m agents.simulator prime --modality {bb.modality} --query ...` "
                f"for this query first (or pass --allow-unprimed to proceed anyway)."
            )
        if not ok:
            logger.warning("proceeding unprimed (--allow-unprimed): %s", detail)
        bb.stats["primer"] = {"skipped": True, "reason": "--skip-primer", "primed": ok, "detail": detail}
    else:
        plan = await run_planner(deps, bb)
        agent = PrimerAgent(
            deps,
            engine_name=bb.engine_name,
            user_query=bb.user_query,
            web_config=web_config,
            source_registry=source_registry,   # tests inject a pre-seeded registry
            plan=plan,
        )
        result = await agent.run()
        if not result.committed:
            logger.warning("primer did not commit: %s", result.error)
        bb.stats["primer"] = {
            "committed": result.committed,
            "iterations_used": result.iterations_used,
            "tool_calls": result.tool_calls_made,
            "output": result.output,
            "error": result.error,
            "research": agent.research_stats(),
        }
        logger.info("primer research -> %s", bb.stats["primer"]["research"])
        _check_plans_done(bb)
        await run_verification(deps, bb)
        await run_query_verification(deps, bb)
        await run_consolidation(deps, bb, force=force_consolidation)
        # The marker means "prime ran for this query", not "primer committed":
        # the primer is fail-open by design and the batches can proceed.
        write_primed_marker(mem, user_query=bb.user_query, run_id=bb.run_id)

    # Snapshot memory state regardless of primer success — downstream
    # agents need something to read.
    snapshot_memory(deps, bb)
    bb.record_stage("stage2_prime_knowledge")
    bb.persist()
