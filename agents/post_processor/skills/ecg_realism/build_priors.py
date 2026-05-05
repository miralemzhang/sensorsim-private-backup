#!/usr/bin/env python
"""Build empirical ECG priors from the PTB-XL dataset.

One-shot ETL: downloads the PTB-XL records via the ``wfdb`` package
(PhysioNet, no credentialing), extracts each subject's Lead III strip,
computes per-strip metrics (HR/HRV/QRS/QT/PR/R-amp/T-amp/SNR/baseline
wander/powerline RMS) using the shared ``metrics.py`` module,
classifies into SCP-ECG superclass cohorts, aggregates quantile bands,
optionally calls the LLM summarizer, and writes ``ecg_priors.json``
next to this file.

Source: Wagner et al. 2020, "PTB-XL, a large publicly available
electrocardiography dataset", Sci. Data 7:154
(doi:10.13026/x4td-x982), CC-BY 4.0.

Runtime requirements (already in .venv):
- ``wfdb>=4`` to read PhysioNet records
- ``neurokit2`` to compute QRS/HRV/etc (via metrics.py)

Usage::

    uv run python agents/post_processor/skills/ecg_realism/build_priors.py
    uv run python agents/post_processor/skills/ecg_realism/build_priors.py --smoke
    uv run python agents/post_processor/skills/ecg_realism/build_priors.py --skip-summaries
    uv run python agents/post_processor/skills/ecg_realism/build_priors.py --max-subjects 200
"""

from __future__ import annotations

import argparse
import ast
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

from agents.post_processor.skills.ecg_realism.metrics import (  # noqa: E402
    ECG_METRIC_KEYS, compute_ecg_metrics,
)

DATA_DIR = PROJECT_ROOT / "data" / "ptb_xl"
OUTPUT_PATH = Path(__file__).parent / "ecg_priors.json"

# PTB-XL is hosted on PhysioNet; wfdb.dl_database expects the project
# slug. The ``ptbxl`` slug points at the latest released version.
PTBXL_PHYSIONET_SLUG = "ptb-xl/1.0.3"

# We use the 100 Hz lite version — adequate for QRS / QT / PR delineation
# (well above the 125 Hz floor in metrics.py for most purposes; the
# build only computes intervals for records where neurokit2 succeeds).
DEFAULT_FS_HZ = 100.0
LEAD_III_INDEX = 2  # 12-lead order: I, II, III, aVR, aVL, aVF, V1..V6


# SCP-ECG superclass mapping. PTB-XL ships ``scp_codes`` as a Python
# literal dict per record (e.g. {'NORM': 100.0}). Each code maps into
# one of five canonical superclasses. We use the 'diagnostic_class' aka
# 'diagnostic_superclass' column from scp_statements.csv when available;
# this hand-curated table is the documented fallback.
_SCP_TO_SUPERCLASS: dict[str, str] = {
    "NORM": "NORM",
    # Myocardial infarction
    "IMI": "MI", "ASMI": "MI", "ILMI": "MI", "AMI": "MI", "ALMI": "MI",
    "INJAS": "MI", "LMI": "MI", "INJAL": "MI", "IPLMI": "MI", "IPMI": "MI",
    "INJIN": "MI", "INJLA": "MI", "PMI": "MI", "INJIL": "MI",
    # ST/T changes
    "NDT": "STTC", "NST_": "STTC", "DIG": "STTC", "LNGQT": "STTC",
    "ISC_": "STTC", "ISCAL": "STTC", "ISCIN": "STTC", "ISCIL": "STTC",
    "ISCAS": "STTC", "ISCLA": "STTC", "ANEUR": "STTC", "EL": "STTC",
    "ISCAN": "STTC", "STD_": "STTC", "STE_": "STTC",
    # Conduction disturbance
    "LAFB": "CD", "IRBBB": "CD", "1AVB": "CD", "IVCD": "CD",
    "CRBBB": "CD", "CLBBB": "CD", "LPFB": "CD", "WPW": "CD", "ILBBB": "CD",
    "3AVB": "CD", "2AVB": "CD",
    # Hypertrophy
    "LVH": "HYP", "LAO/LAE": "HYP", "RAO/RAE": "HYP", "RVH": "HYP",
    "SEHYP": "HYP",
}

logger = logging.getLogger("build_ecg_priors")


# ── Download / load ──────────────────────────────────────────────────


def fetch_dataset(target_dir: Path) -> Path:
    """Download PTB-XL records via wfdb if not cached; return target_dir."""
    target_dir.mkdir(parents=True, exist_ok=True)
    metadata_csv = target_dir / "ptbxl_database.csv"
    if metadata_csv.is_file():
        logger.info("PTB-XL already cached at %s", target_dir)
        return target_dir
    try:
        import wfdb
    except ImportError as exc:
        raise RuntimeError(
            "wfdb package required: pip install wfdb"
        ) from exc
    logger.info(
        "Downloading PTB-XL (%s) into %s ... this is ~2.5 GB",
        PTBXL_PHYSIONET_SLUG, target_dir,
    )
    wfdb.dl_database(PTBXL_PHYSIONET_SLUG, dl_dir=str(target_dir))
    return target_dir


def _load_metadata(target_dir: Path):
    """Parse ``ptbxl_database.csv`` (or sampled subset) into records.

    If a ``ptbxl_database_sampled.csv`` exists alongside the full one, it
    is preferred — we use it when only a stratified subset of records100
    has been downloaded (typical when avoiding the 1.7 GB full pull).
    """
    import pandas as pd  # local import keeps top-level lighter
    sampled = target_dir / "ptbxl_database_sampled.csv"
    full = target_dir / "ptbxl_database.csv"
    csv_path = sampled if sampled.is_file() else full
    if not csv_path.is_file():
        raise FileNotFoundError(csv_path)
    df = pd.read_csv(csv_path)
    df["scp_codes_dict"] = df["scp_codes"].apply(
        lambda s: ast.literal_eval(s) if isinstance(s, str) else {}
    )
    return df


def _resolve_superclass(scp_codes: dict[str, float]) -> str | None:
    """Return the dominant SCP-ECG superclass for one record."""
    if not isinstance(scp_codes, dict) or not scp_codes:
        return None
    # Pick the highest-confidence code that maps to a superclass.
    # PTB-XL likelihood values are 0..100; ties go to the highest-confidence
    # superclass-mapped code.
    best: tuple[float, str] | None = None
    for code, conf in scp_codes.items():
        sup = _SCP_TO_SUPERCLASS.get(code)
        if sup is None:
            continue
        score = float(conf) if isinstance(conf, (int, float)) else 0.0
        if best is None or score > best[0]:
            best = (score, sup)
    return best[1] if best else None


# ── Per-record computation ───────────────────────────────────────────


@dataclass
class StripMetrics:
    """One Lead III strip's metrics + summary context."""

    record_id: str
    superclass: str
    age_yr: float
    sex: int  # 0=F, 1=M (PTB-XL convention)
    height_cm: float | None
    weight_kg: float | None
    bmi: float | None
    fs: float
    duration_s: float
    n_samples: int
    metrics: dict[str, float]
    decimated_trace: list[float] = field(default_factory=list)
    decimated_fs: float = 0.0
    notable_events: list[str] = field(default_factory=list)


def _decimate_for_summary(
    arr: np.ndarray, fs: float, target_n: int = 200,
) -> tuple[list[float], float]:
    """Return ``target_n`` evenly spaced samples + the resulting fs."""
    if arr.size == 0 or target_n <= 0:
        return [], 0.0
    if arr.size <= target_n:
        return [float(x) for x in arr], fs
    step = arr.size / target_n
    idx = np.array([int(i * step) for i in range(target_n)])
    return [float(arr[i]) for i in idx], fs * (target_n / arr.size)


def _notable_events(arr: np.ndarray, fs: float) -> list[str]:
    """Quick list of large excursions / saturation events."""
    out: list[str] = []
    if arr.size == 0 or fs <= 0:
        return out
    # Saturation: >2.5 mV is well above typical ECG amplitudes
    sat_idx = np.where(np.abs(arr) > 2.5)[0]
    if sat_idx.size > 0:
        first = sat_idx[0] / fs
        out.append(f"saturation event at t={first*1000:.0f}ms (|v|>2.5 mV)")
    # Largest 1-sample step (electrode pop-like)
    if arr.size >= 2:
        d = np.abs(np.diff(arr))
        i = int(np.argmax(d))
        if d[i] > 1.0:
            out.append(
                f"step {d[i]:.2f} mV at t={i/fs*1000:.0f}ms (electrode pop)"
            )
    return out


def _process_record(
    record_path: Path, row, target_fs: float,
) -> StripMetrics | None:
    """Read one .dat/.hea pair via wfdb, extract Lead III, compute metrics."""
    try:
        import wfdb
    except ImportError:
        return None
    try:
        rec = wfdb.rdrecord(str(record_path))
    except Exception:
        logger.exception("wfdb.rdrecord failed for %s", record_path)
        return None
    if rec.p_signal is None or rec.p_signal.shape[1] <= LEAD_III_INDEX:
        return None
    fs = float(rec.fs or target_fs)
    lead3 = np.asarray(rec.p_signal[:, LEAD_III_INDEX], dtype=float)
    metrics = compute_ecg_metrics(lead3, fs)
    if not metrics:
        return None
    superclass = _resolve_superclass(row.get("scp_codes_dict", {}))
    if superclass is None:
        return None
    age = row.get("age")
    age_yr = float(age) if isinstance(age, (int, float)) and not _isnan(age) else float("nan")
    sex = row.get("sex")
    sex_i = int(sex) if isinstance(sex, (int, float)) and not _isnan(sex) else -1
    height = row.get("height")
    weight = row.get("weight")
    bmi = None
    height_cm = float(height) if isinstance(height, (int, float)) and not _isnan(height) else None
    weight_kg = float(weight) if isinstance(weight, (int, float)) and not _isnan(weight) else None
    if height_cm and weight_kg and height_cm > 50:
        bmi = weight_kg / ((height_cm / 100.0) ** 2)

    decimated, dec_fs = _decimate_for_summary(lead3, fs)
    return StripMetrics(
        record_id=str(row.get("ecg_id", record_path.name)),
        superclass=superclass,
        age_yr=age_yr,
        sex=sex_i,
        height_cm=height_cm,
        weight_kg=weight_kg,
        bmi=bmi,
        fs=fs,
        duration_s=lead3.size / fs if fs > 0 else 0.0,
        n_samples=int(lead3.size),
        metrics=metrics,
        decimated_trace=decimated,
        decimated_fs=dec_fs,
        notable_events=_notable_events(lead3, fs),
    )


def _isnan(x) -> bool:
    try:
        return bool(np.isnan(x))
    except (TypeError, ValueError):
        return False


# ── Cohort aggregation ───────────────────────────────────────────────


def _quantiles(values: Iterable[float]) -> dict | None:
    arr = np.array([v for v in values if isinstance(v, (int, float)) and not np.isnan(v)], dtype=float)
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


def _build_cohort(strips: list[StripMetrics]) -> dict | None:
    if not strips:
        return None
    metrics: dict = {}
    for f in ECG_METRIC_KEYS:
        q = _quantiles(s.metrics.get(f, float("nan")) for s in strips)
        if q is not None:
            metrics[f] = q
    record_ids = sorted({s.record_id for s in strips})
    return {
        "n": len(record_ids),
        "record_ids_sample": record_ids[:50],  # avoid bloating JSON
        "metrics": metrics,
    }


def _build_subjects(strips: list[StripMetrics]) -> list[dict]:
    """One record per Lead-III strip — PTB-XL has one strip per subject."""
    out: list[dict] = []
    for s in strips:
        feat: dict = {"age_yr": s.age_yr, "sex": s.sex}
        if s.bmi is not None:
            feat["bmi"] = s.bmi
        if s.height_cm is not None:
            feat["height_m"] = s.height_cm / 100.0
        if s.weight_kg is not None:
            feat["weight_kg"] = s.weight_kg
        feat["scp_superclass"] = s.superclass
        if "hr_bpm" in s.metrics:
            feat["baseline_hr_bpm"] = s.metrics["hr_bpm"]
        out.append({
            "id": s.record_id,
            "cohort": "ptbxl",
            "scp_superclass": s.superclass,
            "n_strips": 1,
            "features": feat,
            "metrics": {k: round(float(v), 3) for k, v in s.metrics.items()},
        })
    out.sort(key=lambda r: r["id"])
    return out


def _build_sensor_priors(strips: list[StripMetrics]) -> dict:
    """Pool device-level priors (baseline wander, powerline, SNR) across all strips."""
    bw = [s.metrics.get("baseline_wander_mv_pp") for s in strips]
    pl50 = [s.metrics.get("powerline_50hz_mv_rms") for s in strips]
    pl60 = [s.metrics.get("powerline_60hz_mv_rms") for s in strips]
    snr = [s.metrics.get("snr_db") for s in strips]
    return {
        "device": "12-lead clinical ECG (PTB-XL, mixed Schiller AT-?? hardware)",
        "sampling_rate_hz": DEFAULT_FS_HZ,
        "lead": "III",
        "n_strips_pooled": len(strips),
        "baseline_wander_mv_pp": _quantiles([v for v in bw if isinstance(v, (int, float))]),
        "powerline_50hz_mv_rms": _quantiles([v for v in pl50 if isinstance(v, (int, float))]),
        "powerline_60hz_mv_rms": _quantiles([v for v in pl60 if isinstance(v, (int, float))]),
        "snr_db": _quantiles([v for v in snr if isinstance(v, (int, float))]),
        "note": (
            "PTB-XL is mixed-vendor clinical hardware. The values above are "
            "pooled across all included strips and capture realistic clinical "
            "noise levels (not the IEC 60601-2-25 device-only floor of "
            "<= 30 µV pp / <= 15 µV RMS, which is met by hardware in clean "
            "conditions but rarely seen in field data with patient movement)."
        ),
    }


# ── Driver ───────────────────────────────────────────────────────────


def _scan_records(
    target_dir: Path, max_subjects: int | None,
) -> list[StripMetrics]:
    """Walk ``ptbxl_database.csv`` and process each referenced record."""
    df = _load_metadata(target_dir)
    if max_subjects is not None:
        df = df.head(max_subjects)
    out: list[StripMetrics] = []
    n_processed = 0
    for _, row in df.iterrows():
        rec_path_str = row.get("filename_lr") or row.get("filename_hr")
        if not isinstance(rec_path_str, str):
            continue
        record_path = target_dir / rec_path_str
        if not (record_path.parent / (record_path.name + ".hea")).is_file():
            # Some PTB-XL releases use .hea and .dat with same stem
            stem = record_path
            if not stem.with_suffix(".hea").is_file():
                continue
        strip = _process_record(record_path, row.to_dict(), DEFAULT_FS_HZ)
        if strip is not None:
            out.append(strip)
        n_processed += 1
        if n_processed % 250 == 0:
            logger.info("Processed %d records (%d valid)", n_processed, len(out))
    return out


def _build_summary_plans(
    subjects: list[dict], strips: list[StripMetrics],
) -> list[dict]:
    """Group strips by subject and turn each into a summarizer-input dict."""
    by_id = {s.record_id: s for s in strips}
    plans: list[dict] = []
    for subj in subjects:
        s = by_id.get(subj["id"])
        if s is None:
            continue
        plans.append({
            "id": subj["id"],
            "superclass": subj["scp_superclass"],
            "features": subj.get("features", {}),
            "strips_context": [{
                "duration_s": s.duration_s,
                "fs": s.fs,
                "n_samples": s.n_samples,
                "metrics": s.metrics,
                "decimated_trace": s.decimated_trace,
                "decimated_fs": s.decimated_fs,
                "notable_events": s.notable_events,
            }],
        })
    return plans


def _attach_summaries(
    subjects: list[dict], strips: list[StripMetrics], model: str | None = None,
) -> str | None:
    """Generate per-subject LLM summaries and mutate ``subjects`` in place."""
    import asyncio

    from agents.post_processor.config.loader import load_dotenv
    from agents.post_processor.config.schema import Config
    from agents.post_processor.providers.registry import create_provider
    from agents.post_processor.skills.ecg_realism.llm_summarizer import summarize_all

    load_dotenv()
    config_path = PROJECT_ROOT / "config.yaml"
    config = Config.from_yaml(str(config_path))
    provider = create_provider(config)
    used_model = model or provider.get_default_model()

    plans = _build_summary_plans(subjects, strips)
    if not plans:
        logger.warning("_attach_summaries: no subjects to summarize")
        return None
    logger.info("Summarizing %d ECG strips via %s ...", len(plans), used_model)

    summaries = asyncio.run(summarize_all(plans, provider, used_model))

    n_attached = 0
    for s in subjects:
        summ = summaries.get(s["id"])
        if summ:
            s["summary"] = summ
            n_attached += 1
    logger.info(
        "Attached %d/%d strip summaries (%d failed)",
        n_attached, len(plans), len(plans) - n_attached,
    )
    return used_model


def build_priors(
    skip_summaries: bool = False,
    summary_model: str | None = None,
    max_subjects: int | None = None,
) -> dict:
    fetch_dataset(DATA_DIR)
    strips = _scan_records(DATA_DIR, max_subjects=max_subjects)
    logger.info("Built %d valid Lead III strips", len(strips))

    cohorts: dict[str, dict] = {}
    cohorts["adult_pooled"] = _build_cohort(strips)
    for sup in ("NORM", "MI", "STTC", "CD", "HYP"):
        sub = [s for s in strips if s.superclass == sup]
        c = _build_cohort(sub)
        if c is not None and c["n"] >= 20:
            cohorts[f"adult_{sup.lower()}"] = c
        else:
            logger.info(
                "Skipped adult_%s (n=%s, need ≥20)",
                sup.lower(), c["n"] if c else 0,
            )

    subjects = _build_subjects(strips)
    sensor_priors = _build_sensor_priors(strips)

    used_summary_model: str | None = None
    if not skip_summaries:
        used_summary_model = _attach_summaries(
            subjects, strips, model=summary_model,
        )

    return {
        "schema_version": 1,
        "summary_model": used_summary_model,
        "source": (
            "Wagner et al. 2020, PTB-XL (PhysioNet), "
            "doi:10.13026/x4td-x982, CC-BY 4.0"
        ),
        "metric_definitions": {
            "hr_bpm": "Heart rate (60 / median RR), neurokit2.ecg_findpeaks",
            "sdnn_ms": "SD of NN intervals (HRV time-domain, neurokit2)",
            "rmssd_ms": "RMS of successive RR differences (HRV)",
            "rr_cv_pct": "100 * SD / mean RR interval",
            "qrs_duration_ms": "Median R-onset to R-offset (DWT delineation)",
            "qt_interval_ms": "Median R-onset to T-offset",
            "qtc_bazett_ms": "QT corrected by Bazett (QT / sqrt(RR_s))",
            "pr_interval_ms": "Median P-onset to R-onset",
            "r_amplitude_mv": "Median R-peak amplitude vs pre-R baseline",
            "t_amplitude_mv": "Median T-peak amplitude vs pre-R baseline",
            "baseline_wander_mv_pp": "Peak-to-peak of <0.5 Hz lowpass component",
            "powerline_50hz_mv_rms": "Narrowband RMS in [49, 51] Hz (Welch PSD)",
            "powerline_60hz_mv_rms": "Narrowband RMS in [59, 61] Hz",
            "snr_db": "10 * log10(QRS-window energy / between-beat energy)",
        },
        "consumer_note": (
            "Quantile bands are PTB-XL Lead III population priors. The "
            "CompareReferenceTool selects the most specific cohort whose "
            "engine action/condition matches the simulated subject "
            "(NORMAL_SINUS → adult_norm; arrhythmia rhythms → adult_sttc; "
            "cardiac dysfunction → adult_cd ∪ adult_hyp); fall back to "
            "adult_pooled when n < 20 for the sub-cohort."
        ),
        "cohorts": {k: v for k, v in cohorts.items() if v is not None},
        "subjects": subjects,
        "sensor_priors": sensor_priors,
    }


def smoke_check(priors: dict) -> None:
    """Sanity-check the produced JSON. Raises on failure."""
    pooled = priors["cohorts"].get("adult_pooled")
    if pooled is None:
        raise AssertionError("missing adult_pooled cohort")
    if pooled["n"] < 50:
        raise AssertionError(f"adult_pooled n={pooled['n']} (expected ≥50)")
    hr = pooled["metrics"].get("hr_bpm")
    if hr is None:
        raise AssertionError("pooled cohort missing hr_bpm")
    if not (40 <= hr["q50"] <= 130):
        raise AssertionError(f"adult_pooled HR q50={hr['q50']:.1f} out of [40,130]")
    norm = priors["cohorts"].get("adult_norm")
    if norm is not None and norm["n"] >= 20:
        norm_hr = norm["metrics"]["hr_bpm"]
        if not (50 <= norm_hr["q50"] <= 100):
            raise AssertionError(
                f"adult_norm HR q50={norm_hr['q50']:.1f} out of [50,100]"
            )

    subjects = priors.get("subjects", [])
    if len(subjects) < 50:
        raise AssertionError(f"too few subjects: {len(subjects)}")
    n_with_age = sum(1 for s in subjects if isinstance(
        s.get("features", {}).get("age_yr"), (int, float)
    ))
    if n_with_age < len(subjects) * 0.5:
        raise AssertionError(f"only {n_with_age}/{len(subjects)} subjects have age")
    sp = priors.get("sensor_priors")
    if sp is None or sp["n_strips_pooled"] < 50:
        raise AssertionError("sensor_priors missing or n < 50")

    print("smoke_check OK")
    print(
        f"  adult_pooled  n={pooled['n']}  "
        f"HR_q50={hr['q50']:.1f}bpm  "
        f"R_amp_q50={pooled['metrics'].get('r_amplitude_mv',{}).get('q50',float('nan')):.2f}mV"
    )
    for k in ("adult_norm", "adult_mi", "adult_sttc", "adult_cd", "adult_hyp"):
        sub = priors["cohorts"].get(k)
        if sub is None:
            print(f"  {k:14s} (skipped, insufficient n)")
            continue
        sub_hr = sub["metrics"].get("hr_bpm", {})
        print(
            f"  {k:14s} n={sub['n']}  HR_q50={sub_hr.get('q50',float('nan')):.1f}bpm"
        )
    print(f"  subjects     total={len(subjects)}; with age={n_with_age}")
    bw = sp.get("baseline_wander_mv_pp", {})
    print(
        f"  sensor_priors n_strips={sp['n_strips_pooled']}  "
        f"baseline_wander_pp q50={bw.get('q50', float('nan')):.3f} mV"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--smoke", action="store_true", help="run sanity checks on output")
    parser.add_argument(
        "--skip-summaries",
        action="store_true",
        help="skip the LLM-based per-strip summarization pass (no API calls)",
    )
    parser.add_argument(
        "--summary-model",
        default=None,
        help="override the LLM model used for per-strip summarization "
             "(default: agent's default model)",
    )
    parser.add_argument(
        "--max-subjects",
        type=int,
        default=None,
        help="cap the number of records processed (useful for fast iteration)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    priors = build_priors(
        skip_summaries=args.skip_summaries,
        summary_model=args.summary_model,
        max_subjects=args.max_subjects,
    )
    OUTPUT_PATH.write_text(json.dumps(priors, indent=2), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH} ({OUTPUT_PATH.stat().st_size:,} bytes)")
    if args.smoke:
        smoke_check(priors)
    return 0


if __name__ == "__main__":
    sys.exit(main())
