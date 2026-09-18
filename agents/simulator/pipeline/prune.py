"""Stage 5 — prune_local.

Two dedup passes:

1. **Pool-internal**: canonical hash within the current candidate pool —
   earliest occurrence keeps the slot, later duplicates marked
   ``status=pruned_local`` with reason "pool-dup".
2. **Historical**: every
   ``<shared_output_root>/<engine_dir>/simulator/params_history/*.json``
   record contributes the hash of its ``params`` field. Any current
   candidate whose hash matches a historical hash is marked
   ``status=pruned_local`` with reason "history-dup".

Historical hashes are loaded ONCE per batch and cached on the blackboard
(``bb.history_hashes``) so Stage 7 can reuse them instead of re-scanning.

History index
-------------
Parsing every record file on every batch is O(#records) and was the
dominant non-LLM cost at ~10k records (about 8 s per scan, twice per
batch). ``load_history_hashes`` therefore keeps an incremental index
``params_history/_index.json`` mapping ``record file name -> params hash``:

* On load, the index is read, the directory is listed, and ONLY files
  absent from the index are parsed. Entries whose file no longer exists
  are dropped (a deleted record no longer dedups — same semantics as the
  full scan).
* The index is rewritten atomically (tmp + ``os.replace``) whenever it
  changed. Several worker processes may load concurrently: each writes
  its own tmp file and the last ``os.replace`` wins. A superset lost this
  way is simply re-parsed by the next loader, so no lock is needed and a
  stale or corrupt index can never cause a missed dedup — the directory
  listing, not the index, is the source of truth for which files exist.
* Files that fail to parse are not indexed (they are retried next load,
  exactly like the old full scan) — record files are written via tmp +
  rename so a partial file is never visible.

Stage 5 is also reused as the *post-revise dedup gate* in Stage 7 — see
:func:`check_post_revise_collision` for the one-candidate variant.
"""

from __future__ import annotations

from typing import Any

import json
import logging
import os
import uuid
from pathlib import Path

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.memory.predicates import load_enforced_constraints, violations
from agents.simulator.sampling.hash import params_hash

logger = logging.getLogger(__name__)

HISTORY_INDEX_FILENAME = "_index.json"
_INDEX_VERSION = 1


def _read_index(index_path: Path) -> dict[str, str]:
    """Return ``{file_name: hash}`` from the index, or ``{}`` if missing/corrupt."""
    if not index_path.exists():
        return {}
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
        if (
            isinstance(payload, dict)
            and payload.get("version") == _INDEX_VERSION
            and isinstance(payload.get("entries"), dict)
        ):
            entries = payload["entries"]
            if all(isinstance(k, str) and isinstance(v, str) for k, v in entries.items()):
                return dict(entries)
        logger.warning("history index %s has unexpected shape; rebuilding", index_path)
    except Exception as exc:
        logger.warning("history index %s unreadable (%s); rebuilding", index_path, exc)
    return {}


def _write_index_atomic(index_path: Path, entries: dict[str, str]) -> None:
    """Best-effort atomic rewrite. Failure only costs a re-parse next time."""
    tmp = index_path.with_name(f"{index_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        tmp.write_text(
            json.dumps({"version": _INDEX_VERSION, "entries": entries}, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(tmp, index_path)
    except OSError as exc:
        logger.warning("could not write history index %s: %s", index_path, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _hash_record_file(path: Path) -> str | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse history record %s: %s", path, exc)
        return None
    params = record.get("params") if isinstance(record, dict) else None
    if not isinstance(params, dict):
        return None
    return params_hash(params)


def load_history_hashes(
    history_dir: Path,
    *,
    use_index: bool = True,
    stats: dict | None = None,
) -> set[str]:
    """Return the set of param-hashes already recorded on disk.

    ``use_index=False`` forces the legacy full scan (never reads or writes
    the index). ``stats``, if given, receives ``records``, ``index_hits``
    and ``parsed`` counts for observability.
    """
    hashes: set[str] = set()
    if not history_dir.exists():
        if stats is not None:
            stats.update({"records": 0, "index_hits": 0, "parsed": 0})
        return hashes

    # Only record files: the index itself and any other "_"-prefixed
    # bookkeeping file are excluded; *.tmp never matches "*.json".
    names = sorted(
        p.name for p in history_dir.glob("*.json") if not p.name.startswith("_")
    )
    index_path = history_dir / HISTORY_INDEX_FILENAME
    entries = _read_index(index_path) if use_index else {}

    present = set(names)
    stale = [n for n in entries if n not in present]
    for n in stale:
        entries.pop(n, None)

    parsed = 0
    added = 0
    for name in names:
        if name in entries:
            hashes.add(entries[name])
            continue
        h = _hash_record_file(history_dir / name)
        parsed += 1
        if h is None:
            continue
        hashes.add(h)
        entries[name] = h
        added += 1

    # Rewrite only when the entry set changed (an unparseable file is
    # re-tried every load but must not cause a rewrite every load).
    if use_index and (stale or added):
        _write_index_atomic(index_path, entries)

    if stats is not None:
        stats.update(
            {"records": len(names), "index_hits": len(names) - parsed, "parsed": parsed}
        )
    return hashes


_HISTORY_PRELOAD: dict[str, tuple[Any, dict]] = {}


def start_history_preload(deps: AgentDeps, bb: BatchBlackboard) -> None:
    """Load the params_history hash set in a background thread now (a cold
    index of ~12k records parses for ~18 s) so Stage 5 finds it ready;
    Stage 5 falls back to a synchronous load when nothing was preloaded."""
    if bb.run_id in _HISTORY_PRELOAD:
        return
    from concurrent.futures import ThreadPoolExecutor
    stats: dict = {}
    ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="history-preload")
    fut = ex.submit(load_history_hashes, deps.settings.params_history_dir(bb.engine_name), stats=stats)
    ex.shutdown(wait=False)
    _HISTORY_PRELOAD[bb.run_id] = (fut, stats)


def load_batch_constraints(deps: AgentDeps, engine_name: str, *, tags: tuple[str, ...] = ("HARD",),
                           user_query: str | None = None):
    """Executable constraints for this engine (verified memory + curated
    file + the scenario constraints of ``user_query``) with the given tags,
    compiled against the schema; [] when enforcement is disabled or none
    exist."""
    if not getattr(deps.settings.batch, "enforce_constraints", True):
        return []
    known = None
    try:
        from agents.simulator.sampling.schema import load_engine_schema
        known = set(load_engine_schema(engine_name).parameters)
    except Exception:
        pass
    try:
        rules = load_enforced_constraints(deps.workspace, engine_name, known_params=known, tags=tags,
                                          user_query=user_query)
    except Exception as exc:
        logger.warning("constraints for %s could not be loaded: %s", engine_name, exc)
        return []
    if rules:
        logger.info("%s executable memory constraint(s) for %s: %d", "/".join(tags), engine_name, len(rules))
    return rules


def run_prune_local(deps: AgentDeps, bb: BatchBlackboard) -> None:
    index_stats: dict = {}
    pre = _HISTORY_PRELOAD.pop(bb.run_id, None)
    if pre is not None:
        fut, index_stats = pre
        try:
            history = fut.result()
            index_stats["preloaded"] = True
        except Exception as exc:
            logger.warning("history preload failed (%s); loading synchronously", exc)
            index_stats = {}
            history = load_history_hashes(deps.settings.params_history_dir(bb.engine_name), stats=index_stats)
    else:
        history = load_history_hashes(
            deps.settings.params_history_dir(bb.engine_name), stats=index_stats
        )
    # Cache for Stage 7 (post-revise gate) — avoids a second directory scan.
    bb.history_hashes = history

    seen_in_pool: set[str] = set()
    dropped_pool = 0
    dropped_history = 0
    dropped_constraint = 0
    constraint_hits: dict[str, int] = {}
    soft_hits: dict[str, int] = {}
    rules = load_batch_constraints(deps, bb.engine_name, user_query=bb.user_query)
    # SOFT predicates are advisory: counted (so a batch report shows how often
    # random sampling violates a sourced norm) but never reject.
    soft_rules = load_batch_constraints(deps, bb.engine_name, tags=("SOFT",), user_query=bb.user_query)

    for cand in bb.candidates:
        if cand.status != "sampled":
            # Already marked invalid etc. — leave alone.
            continue
        h = params_hash(cand.sampled_params)
        cand.params_hash = h
        for b in violations(soft_rules, cand.sampled_params) if soft_rules else ():
            soft_hits[b] = soft_hits.get(b, 0) + 1
        if rules:
            broken = violations(rules, cand.sampled_params)
            if broken:
                cand.status = "constraint_rejected"
                cand.prune_reason = "constraint: " + " | ".join(broken)
                dropped_constraint += 1
                for b in broken:
                    constraint_hits[b] = constraint_hits.get(b, 0) + 1
                continue

        if h in seen_in_pool:
            cand.status = "pruned_local"
            cand.prune_reason = "pool-dup"
            dropped_pool += 1
            continue
        if h in history:
            cand.status = "pruned_local"
            cand.prune_reason = "history-dup"
            dropped_history += 1
            continue
        seen_in_pool.add(h)

    bb.stats["prune_local"] = {
        "history_records": index_stats.get("records", len(history)),
        "history_index_hits": index_stats.get("index_hits", 0),
        "history_parsed": index_stats.get("parsed", 0),
        "history_preloaded": bool(index_stats.get("preloaded", False)),
        "dropped_pool_dup": dropped_pool,
        "dropped_history_dup": dropped_history,
        "dropped_constraint": dropped_constraint,
        "constraints_enforced": len(rules),
        "constraint_hits": constraint_hits,
        "soft_constraints": len(soft_rules),
        "soft_constraint_hits": soft_hits,
        "survivors": sum(1 for c in bb.candidates if c.status == "sampled"),
    }
    bb.record_stage("stage5_prune_local")
    bb.persist()


def check_post_revise_collision(
    params: dict,
    *,
    history_hashes: set[str],
    survivor_hashes: set[str],
) -> tuple[bool, str | None]:
    """Single-candidate dedup used by Stage 7's post-revise gate.

    Returns ``(collision, reason)`` where ``reason`` is ``"history-dup"`` or
    ``"survivor-dup"`` on collision, else ``(False, None)``.
    """
    h = params_hash(params)
    if h in history_hashes:
        return True, "history-dup"
    if h in survivor_hashes:
        return True, "survivor-dup"
    return False, None
