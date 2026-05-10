"""Build-time per-day LLM summarization for the Shanghai T1DM cohort.

Each (patient, 24h-window) row from the Shanghai dataset is fed to an LLM
which produces a fixed-schema prose summary describing the patterns it
observes that day (postprandial dynamics, noise character, dawn
phenomenon, anomalies, rate-of-change distribution, overall realism
signature). The result is stored under each subject's per-day
``day_summaries[i].summary`` field in ``cgm_priors.json`` and surfaced at
runtime by ``compare_reference`` so the Diagnostician/Modifier see
concrete day-level exemplars from real data alongside the statistical
quantile bands. Per-day rather than per-patient because the simulator
runs one day at a time — a day-level exemplar is the right unit to
compare against.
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
    "postprandial_pattern",
    "noise_character",
    "diurnal_pattern",
    "anomalies_observed",
    "rate_of_change",
    "realism_signature",
)


_SYSTEM_PROMPT = """\
You are a CGM (continuous glucose monitor) data analyst. You will be shown
the actual recorded glucose trace and metadata for one real patient from
the Shanghai T1DM dataset (Zhao et al. 2023, FreeStyle Libre H, 15-min
sampling). Your job is to read the actual numbers and write a short,
specific, evidence-based summary of what makes this patient's trace look
"real" — the patterns a synthetic simulator would need to reproduce to
match the data you are seeing.

Focus on signal-level structure that is visible in the numbers, not
clinical interpretation. Quote ranges and times you observe directly in
the trace. Avoid generic phrases like "typical T1DM pattern" — describe
what THIS patient's data actually shows.

Respond with a single JSON object (no prose around it) using exactly
these keys:

{
  "postprandial_pattern": "Peak amplitudes (mg/dL above baseline), rise/decay timing, when meals appear in the trace.",
  "noise_character": "Sample-to-sample variation magnitude, periodicity, any drift you can see.",
  "diurnal_pattern": "Dawn phenomenon (rise during 03:00-07:00), nocturnal stability, when peaks occur during the day.",
  "anomalies_observed": "Compression lows, dropouts, sensor artifacts, hypo episodes — quote times if visible.",
  "rate_of_change": "Typical mg/dL per 15-min step, max excursions, when fast changes occur.",
  "realism_signature": "One-sentence summary of what makes this trace look like real CGM data (vs a simulator)."
}

Each value should be 1–3 sentences. Be concrete. Reference the actual
numbers and hours-of-day from the data shown.
"""


def _format_decimated_trace(trace: list[float]) -> str:
    """Render a 96-sample (15-min × 24h) trace as compact `HH:MM=val` lines."""
    if not trace:
        return "(no decimated trace available)"
    lines = []
    for i, v in enumerate(trace):
        hh = (i * 15) // 60
        mm = (i * 15) % 60
        if v != v:  # NaN
            lines.append(f"{hh:02d}:{mm:02d}=NaN")
        else:
            lines.append(f"{hh:02d}:{mm:02d}={v:.0f}")
    # 8 entries per line for readability
    out = []
    for i in range(0, len(lines), 8):
        out.append("  " + "  ".join(lines[i:i + 8]))
    return "\n".join(out)


def _format_diurnal(diurnal: list[float]) -> str:
    if not diurnal or len(diurnal) != 24:
        return "(no diurnal pattern)"
    parts = []
    for h, v in enumerate(diurnal):
        parts.append(f"{h:02d}h={v:.0f}" if v == v else f"{h:02d}h=NaN")
    return "  ".join(parts)


def _format_metrics(m: dict[str, float]) -> str:
    keys = (
        "mean_mgdl", "sd_mgdl", "cv_pct", "tir_pct",
        "tbr1_pct", "tbr2_pct", "tar1_pct", "tar2_pct",
        "gmi_pct", "mage_mgdl",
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
        sex = "F" if features["sex"] == 1 else ("M" if features["sex"] == 2 else "?")
        parts.append(f"sex={sex}")
    if "weight_kg" in features:
        parts.append(f"weight={features['weight_kg']:.1f}kg")
    if "height_m" in features:
        parts.append(f"height={features['height_m']:.2f}m")
    if "bmi" in features:
        parts.append(f"BMI={features['bmi']:.1f}")
    if "hba1c_pct_ngsp" in features:
        parts.append(f"HbA1c={features['hba1c_pct_ngsp']:.1f}%")
    if "duration_yr" in features:
        parts.append(f"T1DM_duration={features['duration_yr']:.0f}yr")
    return ", ".join(parts)


def _format_meals(meals: list[dict[str, Any]]) -> list[str]:
    """Render recorded meal events as one HH:MM line each."""
    if not meals:
        return []
    out: list[str] = []
    for m in meals:
        time = m.get("time") or "??:??"
        total_g = m.get("total_g")
        items = m.get("items", "")
        # Items are multi-line in the source; collapse to one line for prompt.
        items_oneline = " / ".join(s.strip() for s in items.split("\n") if s.strip())
        size = f"{total_g:.0f}g total" if isinstance(total_g, (int, float)) else "?g"
        out.append(f"  • {time}  {size}  — {items_oneline}")
    return out


def _format_boluses(boluses: list[dict[str, Any]]) -> list[str]:
    """Render recorded bolus events as one HH:MM line each."""
    if not boluses:
        return []
    out: list[str] = []
    for b in boluses:
        time = b.get("time") or "??:??"
        iu = b.get("iu")
        name = b.get("name", "")
        iu_str = f"{iu:.1f} IU" if isinstance(iu, (int, float)) else "? IU"
        out.append(f"  • {time}  {iu_str}  ({name})")
    return out


def _build_user_prompt(
    patient_id: str,
    regimen: str,
    features: dict[str, Any],
    day_context: dict[str, Any],
) -> str:
    """Assemble the per-day prompt body the LLM sees.

    *day_context* describes a single 24h window for this patient and must
    contain ``day_idx``, ``date``, ``metrics``, ``diurnal_mean``,
    ``decimated_trace`` (96 samples), ``notable_events``, ``meals``, and
    ``boluses``. The recorded meal and bolus log lets the LLM ground its
    prose in actual food intake / insulin events instead of inferring them
    from the trace alone.
    """
    day_idx = day_context.get("day_idx", 0)
    date = day_context.get("date") or "(date unknown)"
    head = (
        f"Patient {patient_id} ({regimen.upper()} regimen), "
        f"day {day_idx + 1} of recording (date {date}).\n"
        f"Demographics: {_format_features(features)}.\n"
        f"Source: Shanghai T1DM dataset (Zhao et al. 2023), "
        f"FreeStyle Libre H, 15-min sampling.\n"
    )
    blocks = [head]
    blocks.append(f"\n── 24h window (day {day_idx + 1}, {date}) ──")
    blocks.append(
        f"Duration: {day_context.get('duration_h', 0):.1f}h, "
        f"n_samples={day_context.get('n_samples', 0)}"
    )
    blocks.append(f"Computed metrics: {_format_metrics(day_context.get('metrics', {}))}")
    blocks.append("Hour-of-day mean glucose (mg/dL):")
    blocks.append("  " + _format_diurnal(day_context.get("diurnal_mean", [])))
    blocks.append("Trace at 15-min cadence for this day (mg/dL):")
    blocks.append(_format_decimated_trace(day_context.get("decimated_trace", [])))

    meals_lines = _format_meals(day_context.get("meals", []))
    if meals_lines:
        blocks.append("Recorded meals on this day (time, total grams, items):")
        blocks.extend(meals_lines)
    boluses_lines = _format_boluses(day_context.get("boluses", []))
    if boluses_lines:
        blocks.append("Recorded subcutaneous insulin doses on this day:")
        blocks.extend(boluses_lines)

    events = day_context.get("notable_events") or []
    if events:
        blocks.append("Notable signal events observed during this day:")
        for ev in events:
            blocks.append(f"  • {ev}")

    blocks.append(
        "\nWrite the JSON summary for THIS DAY. When the recorded meal log "
        "is provided, anchor your `postprandial_pattern` description in the "
        "actual meal times and gram amounts shown — name when each peak "
        "follows a recorded meal. Different days for the same patient may "
        "show different meals, peak amplitudes, or events. No surrounding "
        "prose, just the JSON."
    )
    return "\n".join(blocks)


def _extract_json(text: str) -> dict[str, Any] | None:
    """Pull the first balanced ``{...}`` block out of *text* and parse it."""
    if not text:
        return None
    # Try direct parse first
    try:
        obj = json.loads(text.strip())
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Find the first { ... } that parses (greedy match for outermost braces)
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


async def summarize_day(
    patient_id: str,
    regimen: str,
    features: dict[str, Any],
    day_context: dict[str, Any],
    provider: LLMProvider,
    model: str,
    max_tokens: int = 1500,
    temperature: float = 0.2,
) -> dict[str, str]:
    """Call the LLM with one (patient, day) and return the parsed summary.

    Returns ``{}`` on any failure; the caller treats a missing summary as
    "this day simply doesn't have prose yet" and keeps the metric data.
    """
    user_prompt = _build_user_prompt(patient_id, regimen, features, day_context)
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    label = f"{patient_id}/d{day_context.get('day_idx', 0)}"
    try:
        response = await provider.chat_with_retry(
            messages=messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
        )
    except Exception as exc:
        logger.warning("summarize_day(%s): LLM call failed: %s", label, exc)
        return {}
    parsed = _extract_json(response.content or "")
    if not parsed:
        logger.warning(
            "summarize_day(%s): could not parse JSON from response", label,
        )
        return {}
    summary = _validate_summary(parsed)
    if not summary:
        logger.warning(
            "summarize_day(%s): JSON had no expected schema keys", label,
        )
    else:
        logger.info("summarize_day(%s): %d fields", label, len(summary))
    return summary


async def summarize_all(
    plans: list[dict[str, Any]],
    provider: LLMProvider,
    model: str,
    concurrency: int = 4,
) -> dict[tuple[str, int], dict[str, str]]:
    """Run :func:`summarize_day` over many (patient, day) plans with bounded
    concurrency.

    *plans* is a list of dicts: ``{"id", "regimen", "features", "day_context"}``
    where ``day_context["day_idx"]`` identifies which day of that patient.
    Returns ``{(patient_id, day_idx): summary_dict}`` for every plan that
    produced a non-empty summary.
    """
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _one(
        plan: dict[str, Any],
    ) -> tuple[tuple[str, int], dict[str, str]]:
        async with sem:
            day_ctx = plan["day_context"]
            summary = await summarize_day(
                plan["id"], plan["regimen"], plan["features"],
                day_ctx, provider, model,
            )
            return (plan["id"], int(day_ctx.get("day_idx", 0))), summary

    results = await asyncio.gather(*(_one(p) for p in plans), return_exceptions=True)
    out: dict[tuple[str, int], dict[str, str]] = {}
    for r in results:
        if isinstance(r, Exception):
            logger.warning("summarize_all: task raised: %s", r)
            continue
        key, summ = r
        if summ:
            out[key] = summ
    return out
