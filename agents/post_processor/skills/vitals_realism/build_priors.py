#!/usr/bin/env python
"""Build empirical vitals priors from VitalDB.

One-shot ETL: stratified sample of VitalDB cases, pull HR / BP / SpO2 /
RR / TV / Temp tracks at 1-Hz numerics, compute per-channel metrics
via ``metrics.py``, aggregate quantile bands per cohort, write
``vitals_priors.json`` next to this file.

Source: Lee et al. 2022, "VitalDB, a high-fidelity multi-parameter
vital signs database in surgical patients", Sci. Data 9:279
(doi:10.1038/s41597-022-01411-5), CC-BY 4.0.

Runtime requirement (already in .venv): ``vitaldb`` package.

Usage::

    uv run python agents/post_processor/skills/vitals_realism/build_priors.py
    uv run python ... build_priors.py --max-subjects 5     # smoke test
    uv run python ... build_priors.py --skip-summaries     # no LLM prose
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agents.post_processor.skills.vitals_realism.metrics import (  # noqa: E402
    compute_hr_metrics, compute_bp_metrics, compute_spo2_metrics,
    compute_rr_metrics, compute_tv_metrics, compute_temp_metrics,
)

DATA_DIR = PROJECT_ROOT / "data" / "vitaldb"
OUTPUT_PATH = Path(__file__).parent / "vitals_priors.json"

# Tracks to pull per case — one per Pulse-aligned channel
TRACK_MAP = {
    "heart_rate":      "Solar8000/HR",
    "sbp":             "Solar8000/ART_SBP",     # arterial line — more dynamic than NIBP cuff
    "dbp":             "Solar8000/ART_DBP",
    "spo2":            "Solar8000/PLETH_SPO2",
    "respiration":     "Solar8000/VENT_RR",     # ventilator (intra-op)
    "tidal_volume":    "Solar8000/VENT_TV",
    "temperature":     "Solar8000/BT",
}

# ECG track is loaded separately at native (500 Hz) rate and a single
# 60-s mid-case slice is metric-extracted, since per-second numerics
# don't capture per-beat morphology. Lead II is what VitalDB records;
# Pulse outputs Lead III. Lead-axis mismatch is a known limitation
# (SKILL.md §G).
ECG_TRACK = "SNUADC/ECG_II"
ECG_SAMPLE_FS_HZ = 500.0
ECG_SAMPLE_DURATION_S = 60

# Physiologic clip ranges to drop sensor-zero / disconnect artifacts
# (low_cap, high_cap) — anything outside is set to NaN before metrics.
CLIP_RANGES = {
    "heart_rate":   (20, 200),
    "sbp":          (30, 250),
    "dbp":          (20, 160),
    "spo2":         (50, 100),
    "respiration":  (1, 40),
    "tidal_volume": (20, 1500),
    "temperature":  (30, 42),
}

logger = logging.getLogger("build_vitals_priors")


# ── Per-case extraction ──────────────────────────────────────────────


@dataclass
class CaseMetrics:
    caseid: int
    age: float
    sex: str            # "M" / "F"
    height_cm: float | None
    weight_kg: float | None
    bmi: float | None
    department: str
    opname: str
    duration_s: int
    metrics: dict[str, dict[str, float]] = field(default_factory=dict)
    # metrics is keyed by channel name ("heart_rate", "sbp", "dbp", "spo2",
    # "respiration", "tidal_volume", "temperature") → flat metric dict.


def _clip(arr: np.ndarray, lo: float, hi: float) -> np.ndarray:
    out = arr.astype(float, copy=True)
    out[(out < lo) | (out > hi)] = np.nan
    return out


def _slice_mid_case(col: np.ndarray, fs: float,
                    window_s: float = 60.0,
                    target_offset_s: float = 30 * 60) -> np.ndarray:
    """Return a fixed *window_s*-second slice from *col*, centered on the
    30-min mid-case mark (post-induction, stable intra-op).

    Falls back to the last *window_s* seconds if the case is shorter
    than (target_offset + window) or if the chosen window has > 5% NaN.

    Applied to all 8 channels at priors-build time so every per-case
    metric (HR, BP, SpO2, RR, TV, temp, ECG) describes the same temporal
    snapshot. Without this, the 7 numeric tracks would average over the
    full case (often hours) while ECG would use a 60-s slice — different
    physiological time-scales producing inconsistent cohort bands.
    """
    total = col.size
    want = int(window_s * fs)
    if total <= want:
        return col
    start = min(int(target_offset_s * fs), max(0, total - want))
    end = start + want
    slice_ = col[start:end]
    if slice_.size and np.isfinite(slice_).mean() < 0.95:
        start = max(0, total - want)
        slice_ = col[start:]
    return slice_


def _process_case(caseid: int, demographics: dict, *, max_duration_s: int = None,
                  include_ecg: bool = True) -> CaseMetrics | None:
    import vitaldb
    tracks_to_pull = list(TRACK_MAP.values())
    try:
        arr = vitaldb.load_case(caseid, tracks_to_pull, interval=1.0)
    except Exception as exc:
        logger.warning("case %s: load failed: %s", caseid, exc)
        return None
    if arr is None or arr.size == 0:
        return None
    if max_duration_s is not None and arr.shape[0] > max_duration_s:
        arr = arr[:max_duration_s]

    # Compute per-channel metrics on the same 60-s mid-case slice that
    # ECG uses, so all 8 channels' priors describe the same temporal
    # snapshot of each surgical case.
    out_metrics: dict[str, dict[str, float]] = {}
    for channel, track in TRACK_MAP.items():
        col_idx = tracks_to_pull.index(track)
        col = arr[:, col_idx]
        lo, hi = CLIP_RANGES[channel]
        col = _clip(col, lo, hi)
        col = _slice_mid_case(col, fs=1.0)
        if channel == "heart_rate":
            m = compute_hr_metrics(col, fs=1.0)
        elif channel == "sbp":
            m = compute_bp_metrics(col, fs=1.0, label="sbp")
        elif channel == "dbp":
            m = compute_bp_metrics(col, fs=1.0, label="dbp")
        elif channel == "spo2":
            m = compute_spo2_metrics(col, fs=1.0)
        elif channel == "respiration":
            m = compute_rr_metrics(col, fs=1.0)
        elif channel == "tidal_volume":
            m = compute_tv_metrics(col, fs=1.0)
        elif channel == "temperature":
            m = compute_temp_metrics(col, fs=1.0)
        else:
            m = {}
        out_metrics[channel] = m

    # ECG II — pull native-rate waveform and slice with the same mid-case
    # rule used for the 7 numeric channels above. All 8 channels' metrics
    # now describe the same 60-s temporal snapshot per case.
    if include_ecg:
        try:
            from agents.post_processor.skills.ecg_realism.metrics import compute_ecg_metrics
            ecg_arr = vitaldb.load_case(caseid, [ECG_TRACK], interval=1.0/ECG_SAMPLE_FS_HZ)
            if ecg_arr is not None and ecg_arr.size > 0:
                slice_ = _slice_mid_case(
                    ecg_arr[:, 0], fs=ECG_SAMPLE_FS_HZ,
                    window_s=ECG_SAMPLE_DURATION_S,
                )
                if np.isfinite(slice_).mean() > 0.95:
                    out_metrics["ecg"] = compute_ecg_metrics(slice_, ECG_SAMPLE_FS_HZ)
        except Exception:
            logger.warning("case %s: ECG II extraction failed", caseid, exc_info=True)

    age = demographics.get("age")
    sex = demographics.get("sex")
    height = demographics.get("height")
    weight = demographics.get("weight")
    bmi = None
    if isinstance(height, (int, float)) and isinstance(weight, (int, float)) and height > 50:
        bmi = float(weight) / ((float(height) / 100.0) ** 2)

    return CaseMetrics(
        caseid=int(caseid),
        age=float(age) if isinstance(age, (int, float)) else float("nan"),
        sex=str(sex) if sex else "?",
        height_cm=float(height) if isinstance(height, (int, float)) else None,
        weight_kg=float(weight) if isinstance(weight, (int, float)) else None,
        bmi=bmi,
        department=str(demographics.get("department", "?")),
        opname=str(demographics.get("opname", "?")),
        duration_s=int(arr.shape[0]),
        metrics=out_metrics,
    )


# ── Stratified sampling ──────────────────────────────────────────────


def _stratified_sample(cdf, target_per_bucket: int, *, seed: int = 42) -> list[int]:
    """Pick caseids stratified by sex × age bucket."""
    rng = np.random.default_rng(seed)
    cdf = cdf.copy()
    # Define age buckets
    cdf["age_bucket"] = "?"
    cdf.loc[cdf["age"].between(18, 45),  "age_bucket"] = "young"
    cdf.loc[cdf["age"].between(45, 65),  "age_bucket"] = "middle"
    cdf.loc[cdf["age"] > 65,             "age_bucket"] = "elderly"
    cdf = cdf[cdf["age_bucket"] != "?"]
    cdf = cdf[cdf["sex"].isin(["M", "F"])]
    selected: list[int] = []
    for sex in ("M", "F"):
        for bucket in ("young", "middle", "elderly"):
            sub = cdf[(cdf["sex"] == sex) & (cdf["age_bucket"] == bucket)]
            n_take = min(target_per_bucket, len(sub))
            if n_take == 0:
                continue
            chosen = sub.sample(n=n_take, random_state=int(rng.integers(2**31)))
            selected.extend(chosen["caseid"].astype(int).tolist())
    return selected


# ── Cohort aggregation ───────────────────────────────────────────────


def _quantiles(values: Iterable[float]) -> dict | None:
    arr = np.array(
        [v for v in values if isinstance(v, (int, float)) and np.isfinite(v)],
        dtype=float,
    )
    if arr.size == 0:
        return None
    return {
        "q5":  float(np.quantile(arr, 0.05)),
        "q25": float(np.quantile(arr, 0.25)),
        "q50": float(np.quantile(arr, 0.50)),
        "q75": float(np.quantile(arr, 0.75)),
        "q95": float(np.quantile(arr, 0.95)),
        "n":   int(arr.size),
    }


def _keep_keys_per_channel() -> dict[str, set[str]]:
    """Whitelist of metric keys to retain per channel, mirroring the
    trimmed runtime label tables. Anything not listed is dropped at
    build time so the priors JSON stays compact and the build doesn't
    persist quantile bands no consumer reads.
    """
    from agents.post_processor.skills.vitals_realism.metrics import METRIC_LABELS
    from agents.post_processor.skills.ecg_realism.metrics import ECG_METRIC_LABELS
    keep: dict[str, set[str]] = {}
    # Vitals: blood_pressure_sbp and _dbp both map to 'sbp' / 'dbp'
    # channel keys in the priors JSON; merge them onto the channel name.
    label_to_channel = {
        "heart_rate":          "heart_rate",
        "blood_pressure_sbp":  "sbp",
        "blood_pressure_dbp":  "dbp",
        "spo2":                "spo2",
        "respiration":         "respiration",
        "tidal_volume":        "tidal_volume",
        "temperature":         "temperature",
    }
    for label_key, labels in METRIC_LABELS.items():
        ch = label_to_channel.get(label_key, label_key)
        keep.setdefault(ch, set()).update(k for k, _ in labels)
    keep["ecg"] = {k for k, _ in ECG_METRIC_LABELS}
    return keep


def _build_cohort(cases: list[CaseMetrics], *, label: str) -> dict | None:
    if not cases:
        return None
    cohort_metrics: dict[str, dict[str, dict]] = {}
    keep = _keep_keys_per_channel()
    # ECG is the 8th channel — included as "ecg" alongside the 7 vitals
    all_channels = list(TRACK_MAP.keys()) + ["ecg"]
    for channel in all_channels:
        wanted = keep.get(channel, set())
        # Collect every metric key seen across cases, build quantile bands
        all_keys: set[str] = set()
        for c in cases:
            all_keys.update((c.metrics.get(channel) or {}).keys())
        per_channel: dict[str, dict] = {}
        for k in sorted(all_keys):
            if wanted and k not in wanted:
                continue
            band = _quantiles((c.metrics.get(channel) or {}).get(k) for c in cases)
            if band is not None:
                per_channel[k] = band
        cohort_metrics[channel] = per_channel
    return {
        "n": len(cases),
        "label": label,
        "case_ids_sample": [c.caseid for c in cases[:30]],
        "metrics": cohort_metrics,
    }


def _build_subjects(cases: list[CaseMetrics]) -> list[dict]:
    """Per-case records for k-NN matching."""
    keep = _keep_keys_per_channel()
    # Union of all retained metric names across channels — the flat
    # ``subjects[*].metrics`` dict is consulted by name, not by channel,
    # so this is what the kNN side actually needs.
    keep_flat: set[str] = set()
    for s in keep.values():
        keep_flat.update(s)
    out = []
    for c in cases:
        feat: dict = {"age_yr": c.age, "sex": 1 if c.sex == "M" else 0}
        if c.bmi is not None: feat["bmi"] = c.bmi
        if c.height_cm is not None: feat["height_m"] = c.height_cm / 100.0
        if c.weight_kg is not None: feat["weight_kg"] = c.weight_kg
        if "heart_rate" in c.metrics and "hr_mean_bpm" in c.metrics["heart_rate"]:
            feat["baseline_hr_bpm"] = c.metrics["heart_rate"]["hr_mean_bpm"]
        # Metrics: flatten one level — channel.metric_name. Drop keys the
        # runtime no longer flags so the priors JSON stays compact.
        flat_metrics: dict[str, float] = {}
        for ch, mdict in c.metrics.items():
            for k, v in mdict.items():
                if k not in keep_flat:
                    continue
                flat_metrics[k] = round(float(v), 4)
        out.append({
            "id": str(c.caseid),
            "cohort": "vitaldb",
            "department": c.department,
            "opname": c.opname,
            "duration_s": c.duration_s,
            "features": feat,
            "metrics": flat_metrics,
        })
    out.sort(key=lambda r: int(r["id"]))
    return out


# ── Driver ───────────────────────────────────────────────────────────


def build_priors(*, target_per_bucket: int = 17, max_duration_s: int = 7200,
                 max_subjects: int | None = None) -> dict:
    """Build vitals_priors.json from a stratified VitalDB sample."""
    import vitaldb

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logger.info("Querying VitalDB for caseids with all required tracks ...")
    # We require all 7 tracks (any case missing one is skipped)
    caseids = vitaldb.find_cases(list(TRACK_MAP.values()))
    logger.info("  candidates with all tracks: %d", len(caseids))

    # Pull demographics — load_clinical_data is fast
    cdf = vitaldb.load_clinical_data(caseids)
    cdf = cdf[cdf["caseid"].isin(caseids)].reset_index(drop=True)
    logger.info("  loaded clinical metadata for %d cases", len(cdf))

    sampled_ids = _stratified_sample(cdf, target_per_bucket=target_per_bucket)
    if max_subjects is not None:
        sampled_ids = sampled_ids[:max_subjects]
    logger.info("  stratified sample: %d caseids", len(sampled_ids))

    # Demographics map
    cdf_idx = cdf.set_index("caseid")
    cases: list[CaseMetrics] = []
    for i, cid in enumerate(sampled_ids):
        row = cdf_idx.loc[cid]
        demo = {
            "age": row.get("age"),
            "sex": row.get("sex"),
            "height": row.get("height"),
            "weight": row.get("weight"),
            "department": row.get("department"),
            "opname": row.get("opname"),
        }
        result = _process_case(int(cid), demo, max_duration_s=max_duration_s)
        if result is not None:
            cases.append(result)
        if (i + 1) % 10 == 0:
            logger.info("  processed %d / %d  (valid: %d)", i + 1, len(sampled_ids), len(cases))
    logger.info("Built %d case records", len(cases))

    # Cohort buckets:
    #  • adult_pooled — every case
    #  • adult_male / adult_female
    #  • young / middle / elderly
    cohorts: dict[str, dict] = {}
    cohorts["adult_pooled"] = _build_cohort(cases, label="adult_pooled")
    cohorts["adult_male"]   = _build_cohort([c for c in cases if c.sex == "M"], label="adult_male")
    cohorts["adult_female"] = _build_cohort([c for c in cases if c.sex == "F"], label="adult_female")
    cohorts["young"]        = _build_cohort([c for c in cases if 18 <= c.age <= 45], label="young")
    cohorts["middle"]       = _build_cohort([c for c in cases if 45 < c.age <= 65], label="middle")
    cohorts["elderly"]      = _build_cohort([c for c in cases if c.age > 65], label="elderly")

    subjects = _build_subjects(cases)

    return {
        "schema_version": 1,
        "summary_model": None,
        "source": (
            "Lee et al. 2022, VitalDB (PhysioNet), "
            "doi:10.13026/x4td-x982 (PhysioNet) / 10.1038/s41597-022-01411-5 (paper), CC-BY 4.0"
        ),
        "tracks_used": dict(TRACK_MAP),
        "channel_keys": list(TRACK_MAP.keys()),
        "metric_definitions": {
            "hr_*":            "Heart-rate variability metrics (mean, SD, RMSSD, pNN5, drift)",
            "sbp_* / dbp_*":   "Blood pressure variability + Mayer-band power",
            "spo2_*":          "Saturation distribution + ODI (oxygen desaturation index)",
            "rr_*":            "Respiration-rate variability",
            "tv_*":            "Tidal-volume variability + sigh frequency",
            "temp_*":          "Temperature drift + variability",
        },
        "consumer_note": (
            "Stratified sample of VitalDB intra-op cases by sex × age bucket. "
            "Cohorts: adult_pooled, adult_male, adult_female, young, middle, elderly. "
            "Cases are anesthetized surgical patients on ventilators; HRV/BPV "
            "values reflect that population, NOT awake-resting reference."
        ),
        "cohorts": {k: v for k, v in cohorts.items() if v is not None},
        "subjects": subjects,
    }


def smoke_check(priors: dict) -> None:
    pooled = priors["cohorts"].get("adult_pooled")
    if pooled is None:
        raise AssertionError("missing adult_pooled cohort")
    if pooled["n"] < 3:
        raise AssertionError(f"pooled n={pooled['n']} (expected >= 3)")
    hr_mean = pooled["metrics"]["heart_rate"].get("hr_mean_bpm")
    if hr_mean is None:
        raise AssertionError("pooled heart_rate.hr_mean_bpm missing")
    if not (40 <= hr_mean["q50"] <= 110):
        raise AssertionError(f"pooled HR q50={hr_mean['q50']:.1f} out of [40, 110]")
    print("smoke_check OK")
    print(f"  cases:        {pooled['n']}")
    print(f"  HR  q50:      {hr_mean['q50']:.1f} bpm  band [{hr_mean['q5']:.1f}, {hr_mean['q95']:.1f}]")
    sbp = pooled["metrics"]["sbp"].get("sbp_mean_mmhg")
    if sbp:
        print(f"  SBP q50:      {sbp['q50']:.1f} mmHg  band [{sbp['q5']:.1f}, {sbp['q95']:.1f}]")
    spo2 = pooled["metrics"]["spo2"].get("spo2_mean_pct")
    if spo2:
        print(f"  SpO2 q50:     {spo2['q50']:.1f} %     band [{spo2['q5']:.1f}, {spo2['q95']:.1f}]")
    n_subj = len(priors.get("subjects", []))
    print(f"  subjects:     {n_subj}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--max-subjects", type=int, default=None,
                        help="cap number of cases (smoke testing)")
    parser.add_argument("--target-per-bucket", type=int, default=17,
                        help="cases per (sex × age-bucket) → 6 buckets × N each")
    parser.add_argument("--max-duration-s", type=int, default=7200,
                        help="cap each case at this many seconds (default 2 h)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    priors = build_priors(
        target_per_bucket=args.target_per_bucket,
        max_duration_s=args.max_duration_s,
        max_subjects=args.max_subjects,
    )
    OUTPUT_PATH.write_text(json.dumps(priors, indent=2), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH} ({OUTPUT_PATH.stat().st_size:,} bytes)")
    if args.smoke:
        smoke_check(priors)
    return 0


if __name__ == "__main__":
    sys.exit(main())
