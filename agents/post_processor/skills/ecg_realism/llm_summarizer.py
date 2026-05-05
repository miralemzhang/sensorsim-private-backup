"""Build-time per-subject LLM summarization for the PTB-XL cohort.

Each PTB-XL Lead III strip + computed metrics is fed to an LLM which
produces a fixed-schema prose summary (QRS morphology, rhythm
pattern, T/P-wave features, noise character, anomalies, realism
signature). The result is stored under each subject's ``summary``
field in ``ecg_priors.json`` and surfaced at runtime by
``compare_reference`` so the Diagnostician sees concrete exemplars
from real ECG alongside the statistical quantile bands.

Mirrors ``skills/cgm_realism/llm_summarizer.py`` byte-for-byte where
the structure is shared; only the schema keys, prompt, and trace
formatting differ.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from agents.post_processor.providers.base import LLMProvider

logger = logging.getLogger(__name__)


_SUMMARY_SCHEMA_KEYS = (
    "qrs_morphology",
    "rhythm_pattern",
    "t_p_wave_features",
    "noise_character",
    "anomalies_observed",
    "realism_signature",
)


_SYSTEM_PROMPT = """\
You are an ECG (electrocardiogram) waveform analyst. You will be shown
the actual recorded Lead III strip and metadata for one real patient
from the PTB-XL dataset (Wagner et al. 2020, 12-lead clinical ECG, 100
or 500 Hz, 10 seconds). Your job is to read the actual numbers (or the
decimated trace lines) and write a short, specific, evidence-based
summary of what makes this patient's strip look "real" — the patterns
a synthetic simulator would need to reproduce to match it.

Focus on signal-level structure that is visible in the trace, not
clinical interpretation. Quote amplitudes (mV) and intervals (ms) you
observe directly. Avoid generic phrases like "typical sinus rhythm" —
describe what THIS patient's strip actually shows.

Respond with a single JSON object (no prose around it) using exactly
these keys:

{
  "qrs_morphology": "R-peak amplitudes (mV), QRS width (ms), Q/S notching, axis cues from Lead III polarity.",
  "rhythm_pattern": "Regularity, RR-interval range (ms), beat count in the strip, ectopic/aberrant beats if any.",
  "t_p_wave_features": "T-wave polarity and amplitude (mV), P-wave visibility/inversion in Lead III, ST-segment level.",
  "noise_character": "Baseline wander magnitude (mV pp), powerline contamination (50/60 Hz visible), muscle artifact bursts.",
  "anomalies_observed": "Electrode pop, lead dropout, saturation, motion artifact, premature beats — quote sample indices or times if visible.",
  "realism_signature": "One-sentence summary of what makes this strip look like real Lead III ECG (vs a synthetic simulator)."
}

Each value should be 1–3 sentences. Be concrete. Reference the actual
numbers and sample indices from the data shown.
"""


def _format_decimated_trace(trace: list[float], fs_dec: float) -> str:
    """Render a decimated trace as compact ``t=ms:val_mV`` lines."""
    if not trace:
        return "(no decimated trace available)"
    lines = []
    for i, v in enumerate(trace):
        ms = int(round(i * 1000.0 / fs_dec)) if fs_dec > 0 else i
        if v != v:  # NaN
            lines.append(f"t={ms:4d}ms=NaN")
        else:
            lines.append(f"t={ms:4d}ms={v:+.3f}")
    # 6 entries per line for readability
    out = []
    for i in range(0, len(lines), 6):
        out.append("  " + "  ".join(lines[i:i + 6]))
    return "\n".join(out)


def _format_metrics(m: dict[str, float]) -> str:
    keys = (
        "hr_bpm", "sdnn_ms", "rmssd_ms", "rr_cv_pct",
        "qrs_duration_ms", "qt_interval_ms", "qtc_bazett_ms",
        "pr_interval_ms", "r_amplitude_mv", "t_amplitude_mv",
        "baseline_wander_mv_pp", "powerline_50hz_mv_rms",
        "powerline_60hz_mv_rms", "snr_db",
    )
    parts = []
    for k in keys:
        v = m.get(k)
        if isinstance(v, (int, float)):
            parts.append(f"{k}={v:.2f}")
    return ", ".join(parts)


def _format_features(features: dict[str, Any]) -> str:
    parts = []
    if "age_yr" in features:
        parts.append(f"age={features['age_yr']:.0f}yr")
    if "sex" in features:
        sex = features["sex"]
        if isinstance(sex, (int, float)):
            sex_s = "F" if sex == 0 else ("M" if sex == 1 else "?")
        else:
            sex_s = str(sex)
        parts.append(f"sex={sex_s}")
    if "height_m" in features:
        parts.append(f"height={features['height_m']:.2f}m")
    if "weight_kg" in features:
        parts.append(f"weight={features['weight_kg']:.0f}kg")
    if "bmi" in features:
        parts.append(f"BMI={features['bmi']:.1f}")
    if "scp_superclass" in features:
        parts.append(f"class={features['scp_superclass']}")
    if "baseline_hr_bpm" in features:
        parts.append(f"HR={features['baseline_hr_bpm']:.0f}bpm")
    return ", ".join(parts)


def _build_user_prompt(
    patient_id: str,
    superclass: str,
    features: dict[str, Any],
    strips_context: list[dict[str, Any]],
) -> str:
    """Assemble the per-patient prompt body the LLM sees."""
    head = (
        f"Patient {patient_id} ({superclass} superclass). "
        f"Demographics: {_format_features(features)}.\n"
        f"Source: PTB-XL dataset (Wagner et al. 2020), 12-lead clinical "
        f"ECG, Lead III, {len(strips_context)} strip(s).\n"
    )
    blocks = [head]
    for i, ctx in enumerate(strips_context):
        blocks.append(f"\n── Strip {i} ──")
        blocks.append(
            f"Duration: {ctx.get('duration_s', 0):.1f} s, "
            f"native fs={ctx.get('fs', 0):.0f} Hz, "
            f"n_samples={ctx.get('n_samples', 0)}"
        )
        blocks.append(f"Computed metrics: {_format_metrics(ctx.get('metrics', {}))}")
        blocks.append(
            "Decimated trace (Lead III, mV, with timestamps in ms):"
        )
        blocks.append(_format_decimated_trace(
            ctx.get("decimated_trace", []),
            ctx.get("decimated_fs", 100.0),
        ))
        events = ctx.get("notable_events") or []
        if events:
            blocks.append("Notable events observed in this strip:")
            for ev in events:
                blocks.append(f"  • {ev}")
    blocks.append(
        "\nWrite the JSON summary now. No surrounding prose, just the JSON."
    )
    return "\n".join(blocks)


def _extract_json(text: str) -> dict[str, Any] | None:
    """Pull the first balanced ``{...}`` block out of *text* and parse it."""
    if not text:
        return None
    try:
        obj = json.loads(text.strip())
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        obj = json.loads(match.group(0))
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _validate_summary(obj: dict[str, Any]) -> dict[str, str]:
    """Keep only the expected keys with string values; drop the rest."""
    out: dict[str, str] = {}
    for k in _SUMMARY_SCHEMA_KEYS:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()
    return out


async def summarize_patient(
    patient_id: str,
    superclass: str,
    features: dict[str, Any],
    strips_context: list[dict[str, Any]],
    provider: LLMProvider,
    model: str,
    max_tokens: int = 1500,
    temperature: float = 0.2,
) -> dict[str, str]:
    """Call the LLM with one patient's data and return the parsed summary dict.

    Returns ``{}`` (empty) on any failure — the caller treats a missing
    summary as "this patient simply doesn't have one yet" and keeps going.
    """
    user_prompt = _build_user_prompt(
        patient_id, superclass, features, strips_context,
    )
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    try:
        response = await provider.chat_with_retry(
            messages=messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
        )
    except Exception as exc:
        logger.warning("summarize_patient(%s): LLM call failed: %s", patient_id, exc)
        return {}
    parsed = _extract_json(response.content or "")
    if not parsed:
        logger.warning(
            "summarize_patient(%s): could not parse JSON from response", patient_id,
        )
        return {}
    summary = _validate_summary(parsed)
    if not summary:
        logger.warning(
            "summarize_patient(%s): JSON had no expected schema keys", patient_id,
        )
    else:
        logger.info("summarize_patient(%s): %d fields", patient_id, len(summary))
    return summary


async def summarize_all(
    plans: list[dict[str, Any]],
    provider: LLMProvider,
    model: str,
    concurrency: int = 4,
) -> dict[str, dict[str, str]]:
    """Run :func:`summarize_patient` over many patients with bounded concurrency.

    *plans* is a list of dicts:
    ``{"id", "superclass", "features", "strips_context"}``. Returns
    ``{patient_id: summary_dict}`` for every patient that produced a
    non-empty summary.
    """
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _one(plan: dict[str, Any]) -> tuple[str, dict[str, str]]:
        async with sem:
            summary = await summarize_patient(
                plan["id"], plan["superclass"], plan["features"],
                plan["strips_context"], provider, model,
            )
            return plan["id"], summary

    results = await asyncio.gather(*(_one(p) for p in plans), return_exceptions=True)
    out: dict[str, dict[str, str]] = {}
    for r in results:
        if isinstance(r, Exception):
            logger.warning("summarize_all: task raised: %s", r)
            continue
        pid, summ = r
        if summ:
            out[pid] = summ
    return out
