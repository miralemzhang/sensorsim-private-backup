"""Memory verification: every bullet checked against the source it cites.

Produces ``MEMORY.verified.md`` — the view consolidation reads when
verification is enabled — plus ``MEMORY.verification.json`` with one
record per bullet (mechanical number check, verifier verdict, evidence
quote, action). Bullets that fail are REMOVED from ``MEMORY.md`` and
appended, with the reason, to ``MEMORY.rejected.md``; surviving bullets
keep their evidence citations and are re-tagged in place, so the next
primer run reads only what survived and does not treat a rejected
section as already covered.

Per bullet:
1. **Mechanical**: fetch the cited source (full text when open access,
   abstract otherwise), extract the bullet's numbers, check which occur
   in the source text. Numbers that only occur in the engine schema's
   range / options for the section's parameter are flagged
   ``schema_restatement``.
2. **Verifier agent**: passages around the bullet's numbers / key terms
   (Python), verdict + verbatim quote, quote checked mechanically. When
   ``verifier_web_fetch`` is on, the agent may open the cited source
   itself (server-side web_fetch; PDFs read in full) up to twice before
   judging; text read that way counts for the quote check and the
   number check.
3. **Action** (``policy``):
   - ``supported``            -> kept as written
   - ``partially_supported``  -> kept, re-tagged ``[SOFT]`` (a rule the
     source only partly backs is advice, not a hard constraint)
   - ``unsupported`` / ``contradicted`` / no valid quote -> dropped
   - bullets with NO numbers from the source at all -> dropped
     (they are schema restatements or arithmetic, not evidence)
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.simulator.deps import AgentDeps
from agents.simulator.memory.global_memory import GlobalMemory, parse_sections, query_fingerprint
from agents.simulator.memory.predicates import BulletBlock, parse_bullet_blocks, render_bullet_block
from agents.simulator.sub_agents.verifier import VerifierAgent, VerifierFetchTool, quote_in_passages
from agents.simulator.tools.research_tools import FetchSourceTool, SourceRegistry, focus_passages, identifiers_in
from agents.simulator.tracing import trace_scope

logger = logging.getLogger(__name__)

_NUM = re.compile(r"\d+(?:\.\d+)?")
_CITE = re.compile(r"<cite:(.*?)>")
_TAG = re.compile(r"^\s*\[(HARD|SOFT)\]\s*", re.IGNORECASE)


@dataclass
class BulletRecord:
    section: str
    bullet: str
    citation: str
    numbers: list[str] = field(default_factory=list)
    numbers_in_source: list[str] = field(default_factory=list)
    numbers_missing: list[str] = field(default_factory=list)
    schema_restatement: list[str] = field(default_factory=list)
    source_chars: int = 0
    verdict: str = ""
    quote_valid: bool = False
    evidence_quote: str = ""
    own_evidence: str = ""    # the quote the primer wrote in the cite line
    unsupported_parts: list[str] = field(default_factory=list)
    note: str = ""
    web_fetches: int = 0
    constraint: str = ""
    derivation: str = ""
    derivation_valid: bool | None = None
    derivation_note: str = ""
    action: str = ""          # keep | soft | drop
    reason: str = ""


def _bullets(body: str) -> list[str]:
    return [l.strip() for l in body.splitlines() if l.strip().startswith(("-", "*", "•"))]


def bullet_citations(body: str) -> list[tuple[str, str]]:
    """``[(bullet, citation)]`` for a section body (see
    :func:`agents.simulator.memory.predicates.parse_bullet_blocks`)."""
    return [(b.bullet, b.citation) for b in parse_bullet_blocks(body)]


def _units_of(schema, names: tuple[str, ...] | list[str]) -> str:
    if schema is None:
        return "(schema unavailable)"
    parts = []
    for n in names:
        spec = schema.parameters.get(n)
        if spec is None:
            parts.append(f"{n}: NOT A SCHEMA PARAMETER")
            continue
        parts.append(f"{n}: unit={spec.unit or 'none'} range={list(spec.range) if spec.range else spec.options} "
                     f"— {(spec.description or '')[:160]}")
    return "; ".join(parts)


def _schema_values_for(schema, dict_keys, derivation: str, source_text: str) -> str:
    """Per-key default values of the dict-valued (``object``) parameters the
    predicate indexes, taken from those parameters' own schema text, for the
    numbers the derivation uses but the cited source does not.

    A derivation that maps a literature proportion onto wimusim's skeleton
    needs the default segment lengths (``R_HIP__R_KNEE [0.0,0.0,-0.44]``),
    which the verifier never saw and so rejected as "numbers not in the
    source" (2026-09-18). Scope is deliberately narrow: only clauses that name
    a key the predicate itself indexes, of a parameter it indexes by key.
    Free-text hints of scalar parameters are NOT used — they hold example
    physiology ("Realistic adult range ~150-195") that must still be sourced.
    Engines without ``object`` parameters (mgipsim, utu_biosignal) never have
    ``dict_keys``, so their verifier prompt stays byte-identical."""
    if schema is None or not derivation or not dict_keys:
        return ""
    from agents.simulator.memory.predicates import numbers_in
    need = numbers_in(derivation) - numbers_in(source_text or "")
    if not need:
        return ""
    out: list[str] = []
    for name, keys in dict_keys.items():
        spec = schema.parameters.get(name)
        if spec is None or str(getattr(spec, "type", "")) not in ("object", "dict"):
            continue
        text = f"{getattr(spec, 'description', '') or ''} {getattr(spec, 'agent_hint', '') or ''}"
        # "<KEY> [x,y,z]" pairs anywhere in the text ("... are: SPINE1__SPINE2 [0.0,0.0,0.17]; ...").
        for key, vec in re.findall(r"\b([A-Za-z0-9_]+)\s*(\[[^\]]*\])", text):
            if key in keys and numbers_in(vec) & need:
                out.append(f"{name}['{key}'] default = {' '.join(vec.split())}")
    return "; ".join(dict.fromkeys(out))[:2500]


def _schema_numbers(schema, section: str) -> set[str]:
    """Numbers the schema states for the section's parameter (range/options)."""
    if schema is None:
        return set()
    name = section.split(": ", 1)[1] if ": " in section else ""
    spec = schema.parameters.get(name)
    if spec is None:
        return set()
    nums: set[str] = set()
    if spec.range:
        for v in spec.range:
            nums.add(str(v)); nums.add(str(int(v)) if float(v).is_integer() else str(v))
    for o in spec.options or ():
        if isinstance(o, (int, float)):
            nums.add(str(o))
    return nums


def _key_terms(bullet: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z\-]{4,}", bullet)
    stop = {"must", "should", "within", "between", "typical", "typically", "normal", "range", "value",
            "values", "engine", "schema", "parameter", "combinations", "combination", "physiologically"}
    return [w for w in dict.fromkeys(words) if w.lower() not in stop][:12]


async def verify_memory(
    deps: AgentDeps,
    *,
    engine_name: str,
    schema=None,
    concurrency: int = 4,
    passage_chars: int = 14000,
) -> dict[str, Any]:
    """Verify ``MEMORY.md`` (literature constraints / rules) -> ``MEMORY.verified.md``."""
    mem = GlobalMemory(workspace=Path(deps.workspace), engine_name=engine_name)
    return await _verify_file(
        deps, mem, engine_name=engine_name, schema=schema, concurrency=concurrency, passage_chars=passage_chars,
        raw_file=mem.file, verified_file=mem.dir / "MEMORY.verified.md",
        json_file=mem.dir / "MEMORY.verification.json", rejected_file=mem.dir / "MEMORY.rejected.md",
        preset_sources={}, view_title=f"# {engine_name} domain knowledge (verified view; generated from MEMORY.md)",
    )


async def verify_query_constraints(
    deps: AgentDeps,
    *,
    engine_name: str,
    user_query: str,
    schema=None,
    concurrency: int = 4,
    passage_chars: int = 14000,
) -> dict[str, Any]:
    """Verify the scenario constraints written for ``user_query``
    (``query_constraints/<fingerprint>.md``): the cited source is the query
    text itself (no fetch); the verifier judges whether each predicate
    encodes what the query demands. Writes ``<fingerprint>.verified.md``."""
    mem = GlobalMemory(workspace=Path(deps.workspace), engine_name=engine_name)
    raw_file = mem.query_constraints_file(user_query)
    if not raw_file.exists():
        return {"bullets": 0, "kept": 0, "soft": 0, "dropped": 0, "skipped": True, "reason": "no query constraints"}
    fp = query_fingerprint(user_query)
    summary = await _verify_file(
        deps, mem, engine_name=engine_name, schema=schema, concurrency=concurrency, passage_chars=passage_chars,
        raw_file=raw_file, verified_file=mem.query_constraints_verified_file(user_query),
        json_file=mem.query_constraints_dir / f"{fp}.verification.json",
        rejected_file=mem.query_constraints_dir / f"{fp}.rejected.md",
        preset_sources={"query": " ".join((user_query or "").split())},
        view_title=f"# {engine_name} scenario constraints for query {fp} (verified view)",
    )
    summary["scope"] = "query"
    return summary


async def _verify_file(
    deps: AgentDeps,
    mem: GlobalMemory,
    *,
    engine_name: str,
    schema,
    concurrency: int,
    passage_chars: int,
    raw_file: Path,
    verified_file: Path,
    json_file: Path,
    rejected_file: Path,
    preset_sources: dict[str, str],
    view_title: str,
) -> dict[str, Any]:
    raw = raw_file.read_text(encoding="utf-8") if raw_file.exists() else ""
    sections = parse_sections(raw)
    records: list[BulletRecord] = []
    if not sections:
        _write(records, "", verified_file=verified_file, json_file=json_file)
        return {"bullets": 0, "kept": 0, "soft": 0, "dropped": 0}

    st = getattr(deps, "settings", None)
    server_model = str(getattr(st, "web_research_model", "claude-sonnet-5") or "claude-sonnet-5")
    max_doc_tokens = int(getattr(st, "web_fetch_max_content_tokens", 60_000))
    use_web_fetch = bool(getattr(st, "verifier_web_fetch", True))

    # Fetch each distinct source once (full text / PDF when available).
    reg = SourceRegistry(fetch_budget=10_000)
    fetch = FetchSourceTool(reg, default_max_chars=600_000, server_model=server_model,
                            server_max_content_tokens=max_doc_tokens,
                            unpaywall_email=str(getattr(st, "unpaywall_email", "") or ""))
    sources: dict[str, str] = dict(preset_sources)
    for body in sections.values():
        for c in _CITE.findall(body):
            c = c.split(" | evidence:", 1)[0].strip()
            if c and c not in sources:
                out = await fetch.execute(ref=c, maxChars=600_000)
                sources[c] = "" if out.startswith("Error") else out
                if not sources[c]:
                    logger.warning("verify: could not fetch cited source %r: %s", c, out[:120])

    sem = asyncio.Semaphore(max(1, concurrency))

    async def check(rec: BulletRecord) -> None:
        src = sources.get(rec.citation, "")
        preset = rec.citation in preset_sources     # e.g. "query": the text IS the source
        rec.source_chars = len(src)
        low = src.lower()
        body = _TAG.sub("", rec.bullet.lstrip("-*• ").strip())
        rec.numbers = [n for n in _NUM.findall(body) if n not in ("0", "1")]
        schema_nums = _schema_numbers(schema, rec.section)
        for n in rec.numbers:
            if n in low:
                rec.numbers_in_source.append(n)
            else:
                rec.numbers_missing.append(n)
                if n in schema_nums:
                    rec.schema_restatement.append(n)
        if not src and not use_web_fetch:
            rec.verdict, rec.action, rec.reason = "source_unavailable", "drop", "cited source could not be fetched"
            return
        # Locate evidence by every number/range the bullet states (not just the
        # first few) plus its key terms; numeric-dense passages come first.
        ranges = re.findall(r"\d+(?:\.\d+)?\s*[–\-]\s*\d+(?:\.\d+)?", body)
        keys = list(dict.fromkeys(ranges + rec.numbers + _key_terms(body)))
        passages = (focus_passages(src, keys, window=300, limit=30) if src else "") if not preset else src
        passages = passages[:passage_chars] if passages else src[:passage_chars]
        if not passages:
            passages = "(the cited source could not be fetched locally; open it with web_fetch)"
        fetch_tool = VerifierFetchTool(rec.citation, focus=keys, model=server_model,
                                       max_content_tokens=max_doc_tokens) if (use_web_fetch and not preset) else None
        units = ""
        schema_values = ""
        if rec.constraint:
            try:
                from agents.simulator.memory.predicates import compile_predicate
                pred = compile_predicate(rec.constraint)
                units = _units_of(schema, pred.params)
                schema_values = _schema_values_for(schema, pred.dict_keys, rec.derivation or "",
                                                   f"{src}\n{passages}")
            except Exception as exc:
                units = f"(predicate does not compile: {exc})"
        async with sem:
            with trace_scope(stage="verify", section=rec.section):
                agent = VerifierAgent(deps, engine_name=engine_name, section=rec.section,
                                      bullet=body, citation=rec.citation, passages=passages,
                                      fetch_tool=fetch_tool, constraint=rec.constraint,
                                      derivation=rec.derivation, units=units,
                                      schema_values=schema_values,
                                      source_kind="query" if preset else "document")
                res = await agent.run()
        out = res.output or {}
        rec.verdict = str(out.get("verdict", "unsupported")) if res.committed else "verifier_failed"
        rec.evidence_quote = str(out.get("evidence_quote", ""))
        rec.unsupported_parts = [str(x) for x in (out.get("unsupported_parts") or [])]
        rec.note = str(out.get("note", ""))[:300]
        if rec.constraint:
            dv = out.get("derivation_valid")
            rec.derivation_valid = bool(dv) if isinstance(dv, bool) else False
            rec.derivation_note = str(out.get("derivation_note", ""))[:300]
        fetched = "\n".join(fetch_tool.texts) if fetch_tool is not None else ""
        rec.web_fetches = fetch_tool.calls if fetch_tool is not None else 0
        rec.quote_valid = quote_in_passages(rec.evidence_quote, passages) or (
            bool(fetched) and quote_in_passages(rec.evidence_quote, fetched))
        if not rec.quote_valid and rec.own_evidence and (
                (bool(src) and quote_in_passages(rec.own_evidence, src))
                or (bool(fetched) and quote_in_passages(rec.own_evidence, fetched))):
            # The verifier abbreviated / paraphrased its quote, but the quote
            # the primer wrote (checked verbatim at append time) is in the
            # source: the bullet is grounded, do not drop it for that.
            rec.quote_valid = True
            rec.note = (rec.note + " [verifier quote not verbatim; the bullet's own evidence quote is in the source]")[:300]
        if fetched:
            # Text the verifier read itself counts for the number check too.
            rec.source_chars = max(rec.source_chars, len(fetched))
            low2 = fetched.lower()
            for n in list(rec.numbers_missing):
                if n in low2:
                    rec.numbers_missing.remove(n)
                    rec.numbers_in_source.append(n)
                    if n in rec.schema_restatement:
                        rec.schema_restatement.remove(n)
        if not src and not fetched:
            rec.verdict, rec.action, rec.reason = "source_unavailable", "drop", "cited source could not be fetched"
            return
        # Policy
        if rec.verdict in ("supported", "partially_supported") and not rec.quote_valid:
            rec.action, rec.reason = "drop", f"{rec.verdict} claimed but evidence quote not found in source"
        elif rec.verdict == "supported":
            rec.action, rec.reason = "keep", "supported by verbatim source text"
        elif rec.verdict == "partially_supported":
            rec.action, rec.reason = "soft", "only partly supported -> advisory"
        else:
            rec.action, rec.reason = "drop", rec.verdict
        if rec.action != "drop" and not rec.numbers_in_source and rec.numbers and not rec.constraint:
            rec.action, rec.reason = "drop", "none of the bullet's numbers occur in the source"
        if rec.action != "drop" and rec.constraint and not rec.derivation_valid:
            rec.action, rec.reason = "drop", f"derivation not supported: {rec.derivation_note or 'verifier rejected the mapping'}"

    for title, body in sections.items():
        for blk in parse_bullet_blocks(body):
            records.append(BulletRecord(section=title, bullet=blk.bullet, citation=blk.citation,
                                        constraint=blk.constraint, derivation=blk.derivation,
                                        own_evidence=blk.evidence))
    await asyncio.gather(*(check(r) for r in records))

    # Verified view
    out_lines = [view_title, ""]
    kept = soft = dropped = 0
    for title in sections:
        recs = [r for r in records if r.section == title and r.action != "drop"]
        if not recs:
            continue
        out_lines.append(f"## {title}"); out_lines.append("")
        for r in recs:
            blk = BulletBlock(bullet=r.bullet, extras={k: v for k, v in (("constraint", r.constraint), ("derivation", r.derivation)) if v})
            if r.action == "soft":
                soft += 1
                out_lines.append(render_bullet_block(blk, tag="SOFT"))
            else:
                kept += 1
                out_lines.append(render_bullet_block(blk))
        cite = recs[0].citation
        out_lines.append(""); out_lines.append(f"<cite:{cite}>"); out_lines.append("")
    dropped = sum(1 for r in records if r.action == "drop")
    _write(records, "\n".join(out_lines), verified_file=verified_file, json_file=json_file)
    _prune_raw(raw, records, engine_name, raw_file=raw_file, rejected_file=rejected_file)
    summary = {"bullets": len(records), "kept": kept, "soft": soft, "dropped": dropped,
               "web_fetches": sum(r.web_fetches for r in records),
               "constraints": sum(1 for r in records if r.constraint),
               "constraints_kept": sum(1 for r in records if r.constraint and r.action != "drop"),
               "fetch_kinds": dict(fetch.stats),
               "verdicts": {v: sum(1 for r in records if r.verdict == v) for v in sorted({r.verdict for r in records})},
               "sources": len(sources), "sources_unavailable": sum(1 for v in sources.values() if not v)}
    logger.info("memory verification -> %s", summary)
    return summary


def _prune_raw(raw: str, records: list[BulletRecord], engine_name: str, *, raw_file: Path, rejected_file: Path) -> None:
    """Rewrite ``raw_file`` without the dropped bullets (surviving ones re-tagged)
    and append the dropped ones to ``rejected_file`` with their reason."""
    from agents.simulator.memory.global_memory import _atomic_write_text
    pending: dict[tuple[str, str], list[BulletRecord]] = {}
    for r in records:
        pending.setdefault((r.section, r.bullet), []).append(r)
    kept_lines: list[str] = []
    rejected: list[str] = []
    section = ""
    sec_start = 0
    sec_has_bullet = False
    since_cite = 0          # kept bullets since the previous cite line
    last_kept: bool | None = None   # fate of the previous bullet (for continuation lines)

    def close_section() -> None:
        nonlocal sec_start
        if section and not sec_has_bullet:
            del kept_lines[sec_start:]

    for line in raw.splitlines():
        if line.startswith("## "):
            close_section()
            section = line[3:].strip()
            sec_start = len(kept_lines)
            sec_has_bullet = False
            since_cite = 0
            last_kept = None
            kept_lines.append(line)
            continue
        stripped = line.strip()
        if section and _CITE.search(stripped):
            if since_cite:
                kept_lines.append(line)
            since_cite = 0
            last_kept = None
            continue
        low = stripped.lower()
        if section and (low.startswith("constraint:") or low.startswith("derivation:") or
                        (line.startswith("  ") and stripped and not stripped.startswith(("-", "*", "•")))):
            # Continuation line: follows its bullet's fate.
            if last_kept is True:
                kept_lines.append(line)
            elif last_kept is False and rejected:
                rejected[-1] = rejected[-1].replace("\n  <!-- rejected", f"\n  {stripped}\n  <!-- rejected", 1)
            continue
        if section and stripped.startswith(("-", "*", "•")):
            recs = pending.get((section, stripped))
            rec = recs.pop(0) if recs else None
            if rec is None:
                kept_lines.append(line); sec_has_bullet = True; since_cite += 1; last_kept = True
                continue
            text = _TAG.sub("", stripped.lstrip("-*• ").strip())
            if rec.action == "drop":
                last_kept = False
                rejected.append(f"## {section}\n- {text}\n  <!-- rejected {datetime.now(timezone.utc).date().isoformat()}: "
                                f"{rec.reason}; verdict={rec.verdict}; cite={rec.citation} -->\n")
                continue
            tag = "SOFT" if rec.action == "soft" else ((_TAG.match(stripped.lstrip("-*• ")) or [None, "HARD"])[1].upper())
            kept_lines.append(f"- [{tag}] {text}")
            sec_has_bullet = True
            since_cite += 1
            last_kept = True
            continue
        kept_lines.append(line)
    close_section()
    new_raw = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).rstrip() + "\n"
    if new_raw.strip() != raw.strip():
        _atomic_write_text(raw_file, new_raw)
    if rejected:
        path = rejected_file
        head = "" if path.exists() else f"# {engine_name} rejected memory bullets (failed source verification; never loaded)\n\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(head + "\n".join(rejected) + "\n")


def _write(records: list[BulletRecord], verified_text: str, *, verified_file: Path, json_file: Path) -> None:
    from agents.simulator.memory.global_memory import _atomic_write_text
    _atomic_write_text(verified_file, verified_text)
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "records": [asdict(r) for r in records]}
    _atomic_write_text(json_file, json.dumps(payload, ensure_ascii=False, indent=1))
