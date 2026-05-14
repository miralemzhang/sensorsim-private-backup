"""Deterministic state machine that replaces the LLM ``OrchestratorAgent``.

A single pure function ``choose_next_action(bb, signal_store, settings)``
inspects the current Blackboard + SignalStore and returns the next
dispatch decision. The harness wraps it with a per-iteration loop and
the existing ``_validate_dispatch`` / ``_force_close`` machinery.

Why deterministic
-----------------
Empirical analysis of 101 historical runs (1163 LLM orchestrator
decisions) showed 90.3% of routing decisions match a refined state
machine; the remaining 9.7% all reduce to reading structured fields on
the Blackboard (validator verdict, ``remaining_concerns``, ``before_after``,
``np.isnan``). The LLM also picked illegal actions 9.9% of the time
(``rule_violation`` rows). Replacing it with deterministic code
eliminates ~$0.28/sample and ~30s/sample of pure routing overhead while
also fixing the rule-violation rate.

Rule numbering convention
-------------------------
* ``R01-R22`` — phase-progression / terminal rules
* ``S1-S5``   — hard stopping conditions (NaN, diminishing returns,
                tool over-stacking, mostly in-band, FAIL unrecoverable)
* ``R-default`` — safety net; firing in production is a P0 bug

Concurrency
-----------
Pure function. Takes per-run ``bb`` + per-run ``signal_store`` + shared
read-only ``settings``. No global state, no I/O, no mutation. Safe to call
from any number of concurrent async tasks or processes.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from agents.post_processor.agent.slot_schemas import (
    BINARY_SIGNAL_TYPES,
    CONTINUOUS_SIGNAL_TYPES,
    DispatchAction,
)

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard
    from agents.post_processor.agent.deps import PostProcessorSettings
    from agents.post_processor.agent.signal_store import SignalStore
    from agents.post_processor.agent.slot_schemas import Deficiency

logger = logging.getLogger(__name__)


# ── Public types ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class NextAction:
    """One state-machine decision. Caller (harness) appends to
    ``bb.dispatch_log`` with these fields plus a timestamp + ``source``.
    """

    action: DispatchAction
    target_deficiency_id: str | None
    finalize_reason: str | None
    rationale: str
    rule_id: str


def _na(
    action: DispatchAction,
    rule_id: str,
    rationale: str,
    *,
    target: str | None = None,
    finalize_reason: str | None = None,
) -> NextAction:
    """Small constructor; ensures rationale meets the ≥20-char DispatchIntent rule."""
    if len(rationale) < 20:
        rationale = f"{rationale} (rule {rule_id})"
    return NextAction(
        action=action,
        target_deficiency_id=target,
        finalize_reason=finalize_reason,
        rationale=rationale,
        rule_id=rule_id,
    )


# ── Helpers ─────────────────────────────────────────────────────────────


_SEVERITY_RANK = {"severe": 0, "moderate": 1, "minor": 2}


def _cap_remaining(
    bb: "Blackboard", settings: "PostProcessorSettings", agent_name: str
) -> bool:
    """Return True iff per-sub-agent dispatch cap has headroom."""
    cap = settings.dispatch_caps.get(agent_name)
    if cap is None:
        return True  # unbounded
    return bb.dispatch_counts.get(agent_name, 0) < cap


def _last_modifier_failed_no_record(
    bb: "Blackboard",
) -> tuple[bool, str | None]:
    """Return (True, target_id) iff the most recent ``dispatch_modifier``
    landed on a slot that is now ``"failed"`` AND no ``ModificationRecord``
    exists for the target_id of that dispatch.

    This is the deterministic signature of "Modifier LLM ran out of
    iterations / errored without committing". Rule R14 uses this to
    treat that target as exhausted (don't retry the same target; route
    around it) instead of letting the harness mis-classify the failure
    or loop forever.
    """
    if bb.modifications.status != "failed":
        return (False, None)
    last_disp = next(
        (e for e in reversed(bb.dispatch_log)
         if e.get("action") == "dispatch_modifier"),
        None,
    )
    if not last_disp:
        return (False, None)
    target = last_disp.get("target_deficiency_id")
    recs = bb.modifications.data.records if bb.modifications.data else []
    if any(getattr(r, "target_deficiency_id", None) == target for r in recs):
        return (False, None)
    return (True, target)


def _exhausted_modifier_targets(bb: "Blackboard") -> set[str]:
    """Return the set of ``target_deficiency_id`` values for which a
    ``dispatch_modifier`` was attempted but produced NO ``ModificationRecord``.
    Used by ``_unaddressed_actionable_deficiencies`` to skip these targets.

    A target counts as "exhausted" if it appears in any ``dispatch_modifier``
    entry on ``dispatch_log`` AND it never appears as
    ``ModificationRecord.target_deficiency_id``. This is independent of
    whether the slot status is currently "failed" — once a target has been
    tried and produced no record, retrying with the same target_id is a
    waste (the LLM made the same choice once already).
    """
    attempted: set[str] = set()
    for e in bb.dispatch_log:
        if e.get("action") == "dispatch_modifier":
            tid = e.get("target_deficiency_id")
            if tid:
                attempted.add(tid)
    if not attempted:
        return set()
    succeeded = {
        r.target_deficiency_id
        for r in (bb.modifications.data.records if bb.modifications.data else [])
    }
    return attempted - succeeded


def _has_diag_dispatch_since_validator(bb: "Blackboard") -> bool:
    """Whether a ``dispatch_diagnostician`` entry appears after the most
    recent ``dispatch_validator`` entry in ``bb.dispatch_log``.
    """
    last_val_idx: int | None = None
    for i in range(len(bb.dispatch_log) - 1, -1, -1):
        if bb.dispatch_log[i].get("action") == "dispatch_validator":
            last_val_idx = i
            break
    if last_val_idx is None:
        return False
    for i in range(last_val_idx + 1, len(bb.dispatch_log)):
        if bb.dispatch_log[i].get("action") == "dispatch_diagnostician":
            return True
    return False


def _last_modifier_after_validator(bb: "Blackboard") -> bool:
    """Whether a ``dispatch_modifier`` entry appears after the most recent
    ``dispatch_validator`` entry. Used by R11.
    """
    last_val_idx: int | None = None
    for i in range(len(bb.dispatch_log) - 1, -1, -1):
        if bb.dispatch_log[i].get("action") == "dispatch_validator":
            last_val_idx = i
            break
    if last_val_idx is None:
        # No validator yet — modifier-after-(none) is trivially false, but
        # for R11 we treat "no validator yet" as "needs validation" anyway.
        return False
    for i in range(last_val_idx + 1, len(bb.dispatch_log)):
        if bb.dispatch_log[i].get("action") == "dispatch_modifier":
            return True
    return False


def _unaddressed_actionable_deficiencies(
    bb: "Blackboard",
) -> list["Deficiency"]:
    """Return live actionable Deficiencies that have no ModificationRecord
    targeting them AND have not been previously attempted-but-failed.
    Sorted by severity then insertion order.

    A target_id that was dispatched to Modifier but produced no record is
    treated as "exhausted" (see ``_exhausted_modifier_targets``) — retrying
    it would just feed the same input to the same LLM and hit the same
    failure mode.
    """
    diag = bb.diagnosis.data
    if diag is None:
        return []
    addressed_ids = {
        r.target_deficiency_id
        for r in (bb.modifications.data.records if bb.modifications.data else [])
    }
    exhausted_ids = _exhausted_modifier_targets(bb)
    skip_ids = addressed_ids | exhausted_ids
    actionable = [
        d for d in diag.deficiencies
        if d.category != "report_only"
        and d.signal_type not in BINARY_SIGNAL_TYPES
        and d.id not in skip_ids
    ]
    actionable.sort(
        key=lambda d: (_SEVERITY_RANK.get(d.severity, 99),)
    )  # stable sort preserves original order within rank
    return actionable


def _normalize_before_after(
    ba: dict[str, dict],
    signal_names: set[str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Flatten validator.before_after into ``{(signal, metric): {before, after}}``.

    Supports both layouts observed in production:
      a) Nested:   ``{signal: {before: {metric: x, ...}, after: {metric: y, ...}}}``
      b) Flat:     ``{"signal_metric": {before: x, after: y}}``
    """
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for key, val in ba.items():
        if not isinstance(val, dict):
            continue
        before = val.get("before")
        after = val.get("after")
        if isinstance(before, dict) and isinstance(after, dict):
            # Layout (a) — nested.
            signal = key
            for met in set(before) | set(after):
                out[(signal, met)] = {
                    "before": before.get(met),
                    "after": after.get(met),
                }
        else:
            # Layout (b) — flat. Find longest signal-name prefix.
            signal, met = _split_signal_metric(key, signal_names)
            if signal is None:
                continue
            out[(signal, met)] = {"before": before, "after": after}
    return out


def _split_signal_metric(
    key: str, signal_names: set[str]
) -> tuple[str | None, str]:
    """Split ``key`` into ``(signal, metric)``. Returns ``(None, key)`` if no
    known signal name is a prefix.
    """
    best: str | None = None
    for sig in signal_names:
        if key == sig:
            return (sig, "")
        prefix = f"{sig}_"
        if key.startswith(prefix) and (best is None or len(sig) > len(best)):
            best = sig
    if best is None:
        return (None, key)
    return (best, key[len(best) + 1 :])


def _diminishing_returns(bb: "Blackboard", lookback: int) -> bool:
    """True iff the last ``lookback`` modifier dispatches each failed to
    move their targeted-signal metric toward the cohort median.

    "Toward the median" is judged metric-by-metric in
    ``validation.data.before_after`` against ``profile.signals_summary[sig].p50``.
    Conservative: if no measurable comparison exists for a record, that
    record is treated as "not moved away" (does not contribute to a stop).
    """
    val = bb.validation.data
    profile = bb.profile.data
    if val is None or profile is None or not val.before_after:
        return False
    mods = bb.modifications.data.records if bb.modifications.data else []
    if len(mods) < lookback:
        return False

    signal_names = set(profile.signals_summary.keys())
    flat = _normalize_before_after(val.before_after, signal_names)

    last_n = mods[-lookback:]
    misses = 0
    for rec in last_n:
        candidates = [
            v for (sig, met), v in flat.items()
            if sig == rec.signal_name and met in ("mean", "p50")
        ]
        if not candidates:
            continue  # no measurable evidence — don't count as miss
        summary = profile.signals_summary.get(rec.signal_name)
        if summary is None or summary.p50 is None:
            continue
        mid = summary.p50
        moved_toward = False
        for v in candidates:
            b, a = v.get("before"), v.get("after")
            if not (isinstance(b, (int, float)) and isinstance(a, (int, float))):
                continue
            # Skip NaN.
            if (isinstance(b, float) and np.isnan(b)) or (
                isinstance(a, float) and np.isnan(a)
            ):
                continue
            if abs(a - mid) < abs(b - mid):
                moved_toward = True
                break
        if not moved_toward:
            misses += 1
    return misses == lookback


def _tool_overstack(
    bb: "Blackboard", threshold: int
) -> tuple[str, str, int] | None:
    """Return ``(tool, signal, count)`` of the first over-stacked pair, else None."""
    if bb.modifications.data is None:
        return None
    c = Counter(
        (r.tool_name, r.signal_name) for r in bb.modifications.data.records
    )
    for (tool, sig), n in c.items():
        if n >= threshold:
            return (tool, sig, n)
    return None


def _fraction_in_band(bb: "Blackboard") -> tuple[float, int]:
    """Compute fraction of headline metrics whose ``after`` lies within
    ``[summary.p5, summary.p95]``. Returns ``(fraction, denominator)``.
    Denominator 0 → fraction 0.0.
    """
    val = bb.validation.data
    profile = bb.profile.data
    if val is None or profile is None or not val.before_after:
        return (0.0, 0)
    signal_names = set(profile.signals_summary.keys())
    flat = _normalize_before_after(val.before_after, signal_names)
    total = 0
    in_band = 0
    for (signal, metric), v in flat.items():
        if metric not in ("mean", "p50"):
            continue
        a = v.get("after")
        if not isinstance(a, (int, float)):
            continue
        if isinstance(a, float) and np.isnan(a):
            continue
        summary = profile.signals_summary.get(signal)
        if summary is None or summary.p5 is None or summary.p95 is None:
            continue
        total += 1
        if summary.p5 <= a <= summary.p95:
            in_band += 1
    return ((in_band / total) if total else 0.0, total)


def _any_signal_nan_corrupted(
    bb: "Blackboard",
    signal_store: "SignalStore",
    pct_threshold: float,
) -> tuple[bool, str | None]:
    """Detect literal NaN contamination in continuous-type signals.

    Reads ``np.isnan(arr).mean() > pct_threshold`` for any continuous-type
    signal whose dtype is floating. Ambient ``uint8`` signals are skipped
    (``np.isnan`` on integer dtypes raises).

    Returns ``(detected, evidence_str)``.

    HISTORICAL NOTE: an earlier version of this helper also returned True
    when ``bb.modifications.status == "failed"`` AND the most recent
    ``dispatch_modifier`` had no matching record. That heuristic was
    intended to detect "Modifier rejected a NaN-corrupted input", but
    in production it mis-classified ANY Modifier-commit failure (e.g.
    LLM running out of iterations without calling ``commit_modification``)
    as NaN corruption — routing the run to ``dispatch_validator`` which
    was then rejected by harness Rule 4 (no committed modifications to
    audit). That failure path is now handled explicitly by rule R14 in
    ``choose_next_action``.
    """
    profile = bb.profile.data
    if profile is None:
        return (False, None)

    signals = signal_store.as_dict().get("signals") or {}
    for name, arr in signals.items():
        summary = profile.signals_summary.get(name)
        if summary is None:
            continue
        if summary.signal_type not in CONTINUOUS_SIGNAL_TYPES:
            continue
        if not isinstance(arr, np.ndarray) or arr.size == 0:
            continue
        if not np.issubdtype(arr.dtype, np.floating):
            continue
        nan_frac = float(np.isnan(arr).mean())
        if nan_frac > pct_threshold:
            return (True, f"{name}: {nan_frac:.1%} NaN > {pct_threshold:.1%}")

    return (False, None)


def _post_stop_destination(
    bb: "Blackboard",
    settings: "PostProcessorSettings",
    *,
    stop_rule_id: str,
    stop_rationale: str,
) -> NextAction:
    """Route from a stopping condition (S1–S4) to validator/reporter/finalize."""
    if bb.validation.status != "committed":
        if _cap_remaining(bb, settings, "validator"):
            return _na(
                "dispatch_validator",
                stop_rule_id,
                f"stop condition: {stop_rationale} — validate partial result",
            )
        # No validator slot, no headroom → fall through to finalize.
    verdict = bb.validation.data.verdict if bb.validation.data else None
    if verdict == "FAIL":
        return _na(
            "finalize",
            stop_rule_id,
            f"stop condition with prior validator FAIL: {stop_rationale}",
            finalize_reason="validator_fail_pre_stop",
        )
    if bb.output.status != "committed" and _cap_remaining(bb, settings, "reporter"):
        return _na(
            "dispatch_reporter",
            stop_rule_id,
            f"stop condition: {stop_rationale} — report partial result",
        )
    return _na(
        "finalize",
        stop_rule_id,
        f"stop condition with nothing else to dispatch: {stop_rationale}",
        finalize_reason="output_committed_or_capped",
    )


# ── Public entry point ──────────────────────────────────────────────────


def choose_next_action(
    bb: "Blackboard",
    signal_store: "SignalStore",
    settings: "PostProcessorSettings",
) -> NextAction:
    """Compute the next dispatch action from current Blackboard state.

    Rules are evaluated top-to-bottom; the first match wins. See the
    module docstring and ``plans/orchestrator-...md`` for the full
    rule book.
    """
    sm = settings.state_machine

    # ── Terminal / unrecoverable ──────────────────────────────────────

    # R20: output already committed → finalize.
    if bb.output.status == "committed":
        return _na(
            "finalize",
            "R20",
            "output slot already committed — run complete",
            finalize_reason="output_committed",
        )

    # R21: profile failed (unrecoverable) OR diagnosis failed w/o cap headroom.
    if bb.profile.status == "failed":
        return _na(
            "finalize",
            "R21",
            f"profile slot failed unrecoverably: "
            f"{bb.profile.failure_reason or 'unknown'}",
            finalize_reason="phase_failed_unrecoverable",
        )
    if bb.diagnosis.status == "failed" and not _cap_remaining(
        bb, settings, "diagnostician"
    ):
        return _na(
            "finalize",
            "R21",
            "diagnosis slot failed and diagnostician cap exhausted",
            finalize_reason="phase_failed_unrecoverable",
        )

    # ── Phase progression ─────────────────────────────────────────────

    # R01: profile pending → run profiler.
    if (
        bb.profile.status != "committed"
        and bb.profile.status != "failed"
        and _cap_remaining(bb, settings, "profiler")
    ):
        return _na(
            "dispatch_profiler",
            "R01",
            "profile slot pending — Profiler runs first",
        )

    # R02: diagnosis pending → run diagnostician.
    if (
        bb.profile.status == "committed"
        and bb.diagnosis.status != "committed"
        and bb.diagnosis.status != "failed"
        and _cap_remaining(bb, settings, "diagnostician")
    ):
        return _na(
            "dispatch_diagnostician",
            "R02",
            "profile committed; diagnosis pending — diagnose next",
        )

    # R03: validator FAIL and no fresh diagnosis since FAIL → re-diagnose.
    if (
        bb.validation.status == "committed"
        and bb.validation.data is not None
        and bb.validation.data.verdict == "FAIL"
        and not _has_diag_dispatch_since_validator(bb)
        and _cap_remaining(bb, settings, "diagnostician")
    ):
        return _na(
            "dispatch_diagnostician",
            "R03",
            "validator FAIL — re-diagnose under fresh evidence",
        )

    # R04: pass-through diagnosis (all report_only/binary), validation pending.
    if (
        bb.diagnosis.status == "committed"
        and bb.diagnosis.data is not None
        and bb.diagnosis.data.deficiencies
        and all(
            d.category == "report_only" or d.signal_type in BINARY_SIGNAL_TYPES
            for d in bb.diagnosis.data.deficiencies
        )
        and bb.validation.status != "committed"
        and _cap_remaining(bb, settings, "validator")
    ):
        return _na(
            "dispatch_validator",
            "R04",
            "all deficiencies report_only/ambient — pass-through validate",
        )

    # ── R14: Modifier failed without committing a record ──────────────
    # The last dispatch_modifier produced no ModificationRecord (LLM ran
    # out of iterations or errored). Treat that target as exhausted; if
    # other unaddressed actionable deficiencies remain, R10 will pick the
    # next one. If none remain, route to validator / reporter / finalize
    # depending on what's auditable. This rule MUST precede S1, because
    # the previous implementation conflated "modifier failed" with NaN.
    failed_no_rec, failed_target = _last_modifier_failed_no_record(bb)
    if failed_no_rec:
        unaddressed_after_skip = _unaddressed_actionable_deficiencies(bb)
        if unaddressed_after_skip and _cap_remaining(bb, settings, "modifier"):
            d = unaddressed_after_skip[0]
            return _na(
                "dispatch_modifier",
                "R14",
                f"prior modifier dispatch for {failed_target} produced no "
                f"record; skipping to next unaddressed deficiency {d.id}",
                target=d.id,
            )
        # Nothing more to modify. Route to a terminal/auditing path.
        mods_committed = bb.modifications.data is not None and bool(
            bb.modifications.data.records
        )
        if mods_committed and _cap_remaining(bb, settings, "validator"):
            return _na(
                "dispatch_validator",
                "R14",
                "prior modifier failed with no recoverable target; "
                "audit partial results",
            )
        # No prior records → cannot validate (harness Rule 4 would reject).
        return _na(
            "finalize",
            "R14",
            f"prior modifier dispatch for {failed_target} produced no "
            "record and no other deficiencies are actionable",
            finalize_reason="modifier_failed_no_records",
        )

    # ── Hard stopping conditions (S1–S5) — checked BEFORE R10/R12 ─────

    # S1: NaN corruption (only meaningful after profile committed).
    if bb.profile.status == "committed":
        detected, evidence = _any_signal_nan_corrupted(
            bb, signal_store, sm.nan_pct_threshold
        )
        if detected:
            return _post_stop_destination(
                bb, settings,
                stop_rule_id="S1",
                stop_rationale=f"NaN corruption detected — {evidence}",
            )

    # S5 (checked before R10 — overrides modifier dispatch on unrecoverable FAIL).
    if (
        bb.validation.status == "committed"
        and bb.validation.data is not None
        and bb.validation.data.verdict == "FAIL"
        and (
            _has_diag_dispatch_since_validator(bb)
            or not _cap_remaining(bb, settings, "diagnostician")
        )
    ):
        return _na(
            "finalize",
            "S5",
            "validator FAIL with no recoverable path "
            "(re-diagnosis exhausted or already attempted)",
            finalize_reason="validator_fail_unrecoverable",
        )

    # S2: diminishing returns.
    if _diminishing_returns(bb, sm.diminishing_returns_lookback):
        return _post_stop_destination(
            bb, settings,
            stop_rule_id="S2",
            stop_rationale=(
                f"last {sm.diminishing_returns_lookback} modifier dispatches "
                "moved targeted metrics away from band median"
            ),
        )

    # S3: tool over-stacking.
    overstack = _tool_overstack(bb, sm.tool_overstack_threshold)
    if overstack is not None:
        tool, sig, n = overstack
        return _post_stop_destination(
            bb, settings,
            stop_rule_id="S3",
            stop_rationale=f"{tool} dispatched {n}× on {sig} — tools are additive",
        )

    # S4: mostly in-band (only after we have a validation slot).
    if bb.validation.status == "committed":
        frac, denom = _fraction_in_band(bb)
        if denom > 0 and frac >= sm.in_band_threshold:
            return _post_stop_destination(
                bb, settings,
                stop_rule_id="S4",
                stop_rationale=(
                    f"{frac:.0%} of {denom} headline metrics within [q5, q95]"
                ),
            )

    # ── Optional progression (only if S1–S5 didn't fire) ──────────────

    val = bb.validation.data
    unaddressed = _unaddressed_actionable_deficiencies(bb)

    # R12b: post-IMPROVE_MORE with unaddressed deficiency → modifier.
    # Evaluated BEFORE R10 so post-validator continuations get the more
    # specific rule_id for telemetry (action is identical to R10 either way).
    if (
        bb.validation.status == "committed"
        and val is not None
        and val.verdict == "IMPROVE_MORE"
        and val.remaining_concerns
        and unaddressed
        and _cap_remaining(bb, settings, "modifier")
    ):
        d = unaddressed[0]
        return _na(
            "dispatch_modifier",
            "R12b",
            f"IMPROVE_MORE with unaddressed deficiency {d.id} — continue modifying",
            target=d.id,
        )

    # R10: unaddressed actionable deficiency → modifier (first round, no validator yet).
    if (
        bb.diagnosis.status == "committed"
        and unaddressed
        and _cap_remaining(bb, settings, "modifier")
    ):
        d = unaddressed[0]
        return _na(
            "dispatch_modifier",
            "R10",
            f"unaddressed actionable deficiency {d.id} "
            f"({d.severity} {d.category} on {d.signal_name}) — address next",
            target=d.id,
        )

    # R12c: post-IMPROVE_MORE with all addressed but concerns remain → re-diagnose.
    if (
        bb.validation.status == "committed"
        and val is not None
        and val.verdict == "IMPROVE_MORE"
        and val.remaining_concerns
        and not unaddressed
        and not _has_diag_dispatch_since_validator(bb)
        and _cap_remaining(bb, settings, "diagnostician")
    ):
        return _na(
            "dispatch_diagnostician",
            "R12c",
            "IMPROVE_MORE; all current deficiencies addressed but "
            "validator concerns remain — re-diagnose for fresh evidence",
        )

    # R11: all actionable addressed, mods landed since last validator → validate.
    if (
        bb.diagnosis.status == "committed"
        and not unaddressed
        and (
            bb.validation.status != "committed"
            or _last_modifier_after_validator(bb)
        )
        and _cap_remaining(bb, settings, "validator")
    ):
        return _na(
            "dispatch_validator",
            "R11",
            "every actionable deficiency has a modifier record — validate",
        )

    # R13: validator GOOD → reporter.
    if (
        bb.validation.status == "committed"
        and val is not None
        and val.verdict == "GOOD"
        and bb.output.status != "committed"
        and _cap_remaining(bb, settings, "reporter")
    ):
        return _na(
            "dispatch_reporter",
            "R13",
            "validator verdict GOOD; output pending — report",
        )

    # R12d: post-IMPROVE_MORE with no further path → reporter.
    if (
        bb.validation.status == "committed"
        and val is not None
        and val.verdict == "IMPROVE_MORE"
        and bb.output.status != "committed"
        and _cap_remaining(bb, settings, "reporter")
    ):
        return _na(
            "dispatch_reporter",
            "R12d",
            "IMPROVE_MORE; no actionable unaddressed deficiency or "
            "diagnostician headroom remains — report partial result",
        )

    # R22: all paths capped or blocked → best-effort report or finalize.
    if (
        val is not None
        and val.verdict in ("GOOD", "IMPROVE_MORE")
        and bb.output.status != "committed"
        and _cap_remaining(bb, settings, "reporter")
    ):
        return _na(
            "dispatch_reporter",
            "R22",
            "caps exhausted on other paths — best-effort report",
        )

    # ── Safety net (R-default) — bug indicator ────────────────────────

    caps_summary = {
        a: f"{bb.dispatch_counts.get(a, 0)}/"
           f"{settings.dispatch_caps.get(a, '∞')}"
        for a in ("profiler", "diagnostician", "modifier", "validator", "reporter")
    }
    logger.error(
        "state_machine: no rule matched. profile=%s diag=%s mods=%s "
        "val=%s(%s) output=%s caps=%s",
        bb.profile.status,
        bb.diagnosis.status,
        bb.modifications.status,
        bb.validation.status,
        (val.verdict if val else "n/a"),
        bb.output.status,
        caps_summary,
    )
    return _na(
        "finalize",
        "R-default",
        "state_machine: no rule matched — safety-net finalize",
        finalize_reason="state_machine_no_rule_matched",
    )
