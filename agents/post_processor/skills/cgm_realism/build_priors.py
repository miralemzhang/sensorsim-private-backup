#!/usr/bin/env python
"""Build empirical CGM priors from the Shanghai T1DM/T2DM dataset.

One-shot ETL: downloads the dataset zip from Figshare, parses every patient
workbook, classifies regimen (MDI vs CSII), computes per-period summary
metrics (TIR/TBR/TAR/CV/MAGE/GMI/diurnal mean), aggregates per patient and
per cohort, and writes ``cgm_priors.json`` next to this file.

Source: Zhao et al. 2023, "Chinese diabetes datasets for data-driven machine
learning", Scientific Data 10:35 (DOI 10.1038/s41597-023-01940-7), CC-BY 4.0.

Runtime requirement (not in pyproject.toml): ``xlrd>=2.0`` to read the .xls
workbooks. Install ad-hoc with ``uv pip install xlrd``. Pandas, openpyxl, and
requests are already locked.

Usage::

    uv run python agents/post_processor/skills/cgm_realism/build_priors.py
    uv run python agents/post_processor/skills/cgm_realism/build_priors.py --smoke
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd
import requests

PROJECT_ROOT = Path(__file__).resolve().parents[4]
# When invoked directly (`python agents/.../build_priors.py`) the project
# root is not on sys.path, so absolute imports of sibling agent modules
# fail. Insert it before the agents.* import below.
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agents.post_processor.skills.cgm_realism.metrics import mage  # noqa: E402

DATA_DIR = PROJECT_ROOT / "data" / "shanghai_diabetes"
RAW_DIR = DATA_DIR / "raw"
UNPACKED_DIR = DATA_DIR / "unpacked"
OUTPUT_PATH = Path(__file__).parent / "cgm_priors.json"

FIGSHARE_URL = "https://ndownloader.figshare.com/files/42966622"
EXPECTED_MD5 = "4bfb61cfa506b48155fd9e841ee48e21"

TIR_LOW, TIR_HIGH = 70.0, 180.0  # Battelino consensus 2019
TBR2_HIGH = 54.0
TAR2_LOW = 250.0

logger = logging.getLogger("build_cgm_priors")


# ── Download / unpack ────────────────────────────────────────────────

def _md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_dataset() -> Path:
    """Download the Figshare zip if needed; return its path."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = RAW_DIR / "diabetes_datasets.zip"
    if zip_path.exists() and _md5(zip_path) == EXPECTED_MD5:
        logger.info("Cached zip OK: %s", zip_path)
        return zip_path
    logger.info("Downloading from %s", FIGSHARE_URL)
    r = requests.get(FIGSHARE_URL, timeout=60)
    r.raise_for_status()
    zip_path.write_bytes(r.content)
    actual = _md5(zip_path)
    if actual != EXPECTED_MD5:
        raise RuntimeError(
            f"MD5 mismatch: got {actual}, expected {EXPECTED_MD5}"
        )
    return zip_path


def unpack(zip_path: Path) -> Path:
    """Extract the zip into ``UNPACKED_DIR``; return that directory."""
    UNPACKED_DIR.mkdir(parents=True, exist_ok=True)
    if (UNPACKED_DIR / "Shanghai_T1DM").is_dir() and (
        UNPACKED_DIR / "Shanghai_T2DM"
    ).is_dir():
        return UNPACKED_DIR
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(UNPACKED_DIR)
    return UNPACKED_DIR


# ── Column resolution (case- and unit-suffix-insensitive) ────────────

def _find_column(columns: list[str], *prefixes: str) -> str | None:
    """Return the first column whose lowercased text starts with any prefix."""
    lc = [(c, str(c).lower().strip()) for c in columns]
    for prefix in prefixes:
        p = prefix.lower()
        for original, lower in lc:
            if lower.startswith(p):
                return original
    return None


@dataclass
class PeriodMetrics:
    """One 24h window from a single patient workbook (schema v3: patient-day).

    Each row corresponds to one (patient, day) — the metrics are computed on
    a 96-sample (24h × 15-min) clean window. Sensor-level fields (noise σ,
    dropout, calibration pairs) are workbook-level: noise/dropout repeat
    across all days of the same workbook (de-dup'd downstream by patient
    averaging); calibration pairs are attached to ``day_idx == 0`` only to
    avoid duplicating the same pair list N times across N days.
    """

    patient_id: str
    period: str
    cohort: str  # "t1dm" | "t2dm"
    regimen: str  # "mdi" | "csii"
    n_samples: int
    duration_h: float
    mean_mgdl: float
    sd_mgdl: float
    cv_pct: float
    tir_pct: float
    tbr1_pct: float  # < 70
    tbr2_pct: float  # < 54
    tar1_pct: float  # > 180
    tar2_pct: float  # > 250
    gmi_pct: float
    mage_mgdl: float
    diurnal_mean_mgdl: list[float]  # 24 hour-of-day bins
    # Sensor-level stats (device-level, pooled across cohorts downstream).
    noise_sigma_mgdl: float          # residual SD vs 1h rolling mean (workbook-level)
    dropout_rate_pct: float          # % NaN samples in raw 15-min grid (workbook-level)
    cgm_cbg_pairs: list[tuple[float, float]]  # (cgm, cbg) for calibration fit
    # Per-day identity (added in schema v3).
    day_idx: int = 0                  # 0-based index within the patient's workbook
    date: str = ""                    # YYYY-MM-DD of the window start
    # Per-day recorded events extracted from the Shanghai workbooks (schema v3).
    # ``meals`` and ``boluses`` enable meal-pattern matching at runtime: the
    # comparator picks the neighbor day whose recorded meal schedule is
    # closest to the simulator's planned schedule, so the surfaced exemplar
    # actually reflects similar food intake events, not just similar metrics.
    meals: list[dict] = field(default_factory=list)
    boluses: list[dict] = field(default_factory=list)
    # In-memory only (not persisted in the JSON output) — fed to the LLM
    # summarizer so it sees actual signal shape, not just aggregate stats.
    decimated_trace_mgdl: list[float] = field(default_factory=list)
    notable_events: list[str] = field(default_factory=list)


def _classify_regimen(df: pd.DataFrame) -> str:
    """Classify a patient as ``"csii"`` if any pump-column value is recorded."""
    bolus = _find_column(df.columns, "csii - bolus", "csii-bolus")
    basal = _find_column(df.columns, "csii - basal", "csii-basal")
    has_csii = False
    for col in (bolus, basal):
        if col and df[col].notna().sum() >= 5:
            has_csii = True
            break
    return "csii" if has_csii else "mdi"


def _extract_24h_windows(
    cgm_full: np.ndarray, timestamps_full: np.ndarray
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Return all clean non-overlapping 24h windows from a recording.

    A "clean" window is 96 contiguous valid samples with no NaN gap. Windows
    are non-overlapping (step = 96 samples = 24h) — patients with ~12 days
    of clean data yield ~12 windows. Falls back to one shorter window from
    the longest valid run (if ≥6h) when no full day is clean.

    *cgm_full* and *timestamps_full* are the raw arrays BEFORE NaN removal,
    aligned on the 15-min grid.
    """
    if cgm_full.size == 0:
        return []
    valid = ~np.isnan(cgm_full)
    # Find runs of consecutive valid samples.
    runs: list[tuple[int, int]] = []
    i = 0
    while i < len(valid):
        if valid[i]:
            j = i
            while j < len(valid) and valid[j]:
                j += 1
            runs.append((i, j))
            i = j
        else:
            i += 1
    if not runs:
        return []

    windows: list[tuple[np.ndarray, np.ndarray]] = []
    for a, b in runs:
        # Iterate non-overlapping 96-sample windows within this run.
        start = a
        while start + 96 <= b:
            end = start + 96
            windows.append(
                (cgm_full[start:end].copy(), timestamps_full[start:end].copy())
            )
            start = end

    if not windows:
        # No full day available — fall back to the longest valid run if ≥6h.
        runs.sort(key=lambda r: r[1] - r[0], reverse=True)
        a, b = runs[0]
        if (b - a) >= 24:
            windows.append(
                (cgm_full[a:b].copy(), timestamps_full[a:b].copy())
            )
    return windows


def _top_events(cgm_full: np.ndarray, timestamps_full: np.ndarray, k: int = 5) -> list[str]:
    """Top-k notable signal events: large 1-hour rate-of-change excursions
    and dropout windows ≥30 min. Each event is a short human-readable string
    with the time-of-day for context.
    """
    out: list[str] = []
    if cgm_full.size < 4:
        return out
    valid = ~np.isnan(cgm_full)

    # Dropout windows ≥ 30 min (≥ 2 consecutive missing 15-min samples).
    gap_run: int = 0
    gap_start: int = 0
    dropouts: list[tuple[int, int]] = []
    for i, v in enumerate(valid):
        if not v:
            if gap_run == 0:
                gap_start = i
            gap_run += 1
        else:
            if gap_run >= 2:
                dropouts.append((gap_start, gap_start + gap_run))
            gap_run = 0
    if gap_run >= 2:
        dropouts.append((gap_start, gap_start + gap_run))
    dropouts.sort(key=lambda r: r[1] - r[0], reverse=True)
    for a, b in dropouts[:2]:
        ts = pd.to_datetime(timestamps_full[a]) if a < len(timestamps_full) else None
        when = ts.strftime("%H:%M") if ts is not None and not pd.isna(ts) else "?"
        out.append(f"dropout {((b - a) * 15)} min starting {when}")

    # Largest 1-hour rate-of-change excursions (4 samples = 1 hour).
    cgm_v = np.where(valid, cgm_full, np.nan)
    deltas: list[tuple[float, int]] = []
    for i in range(4, len(cgm_v)):
        a, b = cgm_v[i - 4], cgm_v[i]
        if np.isnan(a) or np.isnan(b):
            continue
        deltas.append((b - a, i))
    deltas.sort(key=lambda x: abs(x[0]), reverse=True)
    for d, i in deltas[:k]:
        ts = pd.to_datetime(timestamps_full[i]) if i < len(timestamps_full) else None
        when = ts.strftime("%H:%M") if ts is not None and not pd.isna(ts) else "?"
        direction = "rise" if d > 0 else "drop"
        out.append(f"{abs(d):.0f} mg/dL {direction} over 1h ending {when}")

    return out[:k + 2]


def _diurnal(values: np.ndarray, hours: np.ndarray) -> list[float]:
    """Return a 24-element list of mean glucose per hour-of-day."""
    out: list[float] = []
    for h in range(24):
        mask = hours == h
        if not mask.any():
            out.append(float("nan"))
            continue
        out.append(float(np.nanmean(values[mask])))
    return out


# ── Recorded events (meals + boluses) ───────────────────────────────

# Sums every "<num> g" or "<num>g" pattern in the dietary intake text. Real
# Shanghai entries look like "Coarse grain 85 g\nEgg 39 g\nMilk 187 g".
# Total grams correlates well with carb load for the East-Asian diet pattern
# in this dataset, even without a food→CHO lookup table.
_GRAM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*g\b", re.IGNORECASE)
# Insulin entries look like "Humulin R, 5 IU" or "insulin degludec, 12 IU".
# Capture (drug-name, integer/decimal IU).
_BOLUS_RE = re.compile(
    r"^\s*(?P<name>[^,]+?)\s*,\s*(?P<iu>\d+(?:\.\d+)?)\s*IU\b",
    re.IGNORECASE,
)


def _parse_grams(text: str) -> float:
    """Sum every gram-quantity token in *text*. Returns 0.0 if none found."""
    if not isinstance(text, str) or not text:
        return 0.0
    total = 0.0
    for m in _GRAM_RE.finditer(text):
        try:
            total += float(m.group(1))
        except ValueError:
            continue
    return total


def _parse_bolus(text: str) -> tuple[str, float] | None:
    """Parse "<name>, <iu> IU" into (name, iu); ``None`` if unparseable."""
    if not isinstance(text, str) or not text:
        return None
    m = _BOLUS_RE.match(text)
    if not m:
        return None
    try:
        return (m.group("name").strip(), float(m.group("iu")))
    except ValueError:
        return None


def _extract_workbook_events(df: pd.DataFrame) -> list[dict]:
    """Extract meal and bolus events from a Shanghai workbook.

    Each event is ``{"ts": Timestamp, "kind": "meal"|"bolus", ...}`` with
    payload depending on kind:
      - meal:  ``{"items": str, "total_g": float}``
      - bolus: ``{"name": str, "iu": float}``

    Returns events sorted by timestamp. Events whose timestamp is unparseable
    are dropped.
    """
    date_col = _find_column(df.columns, "date")
    if date_col is None:
        return []
    diet_col = _find_column(df.columns, "dietary intake", "dietary")
    sc_col = _find_column(df.columns, "insulin dose - s.c.", "insulin dose")
    out: list[dict] = []
    timestamps = pd.to_datetime(df[date_col], errors="coerce")
    for i, ts in enumerate(timestamps):
        if pd.isna(ts):
            continue
        if diet_col is not None:
            val = df[diet_col].iloc[i]
            if isinstance(val, str) and val.strip():
                total_g = _parse_grams(val)
                if total_g > 0:
                    out.append({
                        "ts": ts,
                        "kind": "meal",
                        "items": val.strip(),
                        "total_g": round(total_g, 1),
                    })
        if sc_col is not None:
            val = df[sc_col].iloc[i]
            if isinstance(val, str) and val.strip():
                parsed = _parse_bolus(val)
                if parsed is not None:
                    name, iu = parsed
                    out.append({
                        "ts": ts,
                        "kind": "bolus",
                        "name": name,
                        "iu": iu,
                    })
    out.sort(key=lambda e: e["ts"])
    return out


def _serialize_event(e: dict) -> dict:
    """Convert an internal event (with pd.Timestamp) to JSON-friendly form."""
    ts = e["ts"]
    out: dict = {
        "time": ts.strftime("%H:%M") if pd.notna(ts) else "",
        "kind": e["kind"],
    }
    if e["kind"] == "meal":
        out["items"] = e.get("items", "")
        out["total_g"] = float(e.get("total_g", 0.0))
    elif e["kind"] == "bolus":
        out["name"] = e.get("name", "")
        out["iu"] = float(e.get("iu", 0.0))
    return out


def _compute_workbook_sensor_stats(
    df: pd.DataFrame,
) -> tuple[np.ndarray, np.ndarray, float, float, list[tuple[float, float]]] | None:
    """Compute workbook-level inputs and sensor stats.

    Returns (cgm_full, timestamps_full, noise_sigma, dropout_pct, pairs) or
    ``None`` if the workbook lacks required columns or data. Sensor stats
    are computed once per workbook (not per day) because they describe the
    device's behavior over its entire wear period.
    """
    cgm_col = _find_column(df.columns, "cgm")
    cbg_col = _find_column(df.columns, "cbg")
    date_col = _find_column(df.columns, "date")
    if cgm_col is None or date_col is None:
        return None
    cgm = pd.to_numeric(df[cgm_col], errors="coerce").to_numpy()
    valid = ~np.isnan(cgm)
    if valid.sum() < 24:  # < 6 hours of valid data anywhere in the workbook
        return None
    cgm_v_full = cgm[valid]
    timestamps = pd.to_datetime(df[date_col], errors="coerce").to_numpy()

    # Noise σ vs 1h rolling smooth (window=4 at 15-min cadence). Workbook-
    # level so it sees enough samples to be stable and so per-day rows
    # inherit a consistent device noise estimate.
    smooth = (
        pd.Series(cgm_v_full).rolling(window=4, center=True, min_periods=2).mean()
    ).to_numpy()
    noise_sigma = float(np.nanstd(cgm_v_full - smooth))
    dropout_pct = float((~valid).sum() / len(cgm) * 100) if len(cgm) > 0 else 0.0

    pairs: list[tuple[float, float]] = []
    if cbg_col is not None:
        cbg = pd.to_numeric(df[cbg_col], errors="coerce").to_numpy()
        both = (~np.isnan(cgm)) & (~np.isnan(cbg))
        for c, b in zip(cgm[both], cbg[both]):
            if 30 <= c <= 500 and 30 <= b <= 500:
                pairs.append((float(c), float(b)))

    return cgm, timestamps, noise_sigma, dropout_pct, pairs


def _events_in_window(
    workbook_events: list[dict],
    ts_start: pd.Timestamp,
    ts_end: pd.Timestamp,
) -> tuple[list[dict], list[dict]]:
    """Slice the workbook event list by ``[ts_start, ts_end]`` and split into
    (meals, boluses), each already serialized to JSON-friendly form.
    """
    meals: list[dict] = []
    boluses: list[dict] = []
    for e in workbook_events:
        ts = e["ts"]
        if pd.isna(ts) or ts < ts_start or ts > ts_end:
            continue
        ser = _serialize_event(e)
        if e["kind"] == "meal":
            meals.append(ser)
        elif e["kind"] == "bolus":
            boluses.append(ser)
    return meals, boluses


def _compute_day_period(
    cgm_day: np.ndarray,
    timestamps_day: np.ndarray,
    *,
    patient_id: str,
    period: str,
    cohort: str,
    regimen: str,
    day_idx: int,
    workbook_noise_sigma: float,
    workbook_dropout_pct: float,
    workbook_pairs: list[tuple[float, float]],
    workbook_events: list[dict] | None = None,
) -> PeriodMetrics | None:
    """Compute per-day metrics on a single 24h window (96 samples).

    *cgm_day* / *timestamps_day* come from ``_extract_24h_windows`` and are
    already a clean run (no NaN gaps), but we mask defensively. Sensor-
    level stats are passed in from the workbook so all days of one workbook
    share consistent device characteristics.
    """
    valid = ~np.isnan(cgm_day)
    if valid.sum() < 24:  # < 6 hours of valid data in this window
        return None
    cgm_v = cgm_day[valid]
    timestamps_v = timestamps_day[valid]
    hours = pd.DatetimeIndex(timestamps_v).hour.to_numpy()

    mean = float(np.mean(cgm_v))
    sd = float(np.std(cgm_v))
    cv_pct = float(sd / mean * 100) if mean > 0 else float("nan")

    tir = float(np.mean((cgm_v >= TIR_LOW) & (cgm_v <= TIR_HIGH)) * 100)
    tbr1 = float(np.mean(cgm_v < TIR_LOW) * 100)
    tbr2 = float(np.mean(cgm_v < TBR2_HIGH) * 100)
    tar1 = float(np.mean(cgm_v > TIR_HIGH) * 100)
    tar2 = float(np.mean(cgm_v > TAR2_LOW) * 100)
    gmi = 3.31 + 0.02392 * mean
    mage_val = mage(cgm_v)
    duration_h = float(
        (timestamps_v[-1] - timestamps_v[0]).astype("timedelta64[s]").astype(float)
        / 3600.0
    )

    date_str = ""
    ts0 = pd.to_datetime(timestamps_day[0], errors="coerce")
    if pd.notna(ts0):
        date_str = ts0.strftime("%Y-%m-%d")

    # Slice workbook-level events to this 24h window. The window's
    # bracketing timestamps are inclusive on both ends so a meal recorded
    # at exactly the window boundary still attaches to one of the two
    # adjacent days (lands on whichever day appears first in the scan).
    meals: list[dict] = []
    boluses: list[dict] = []
    if workbook_events:
        ts_start = pd.to_datetime(timestamps_day[0], errors="coerce")
        ts_end = pd.to_datetime(timestamps_day[-1], errors="coerce")
        if pd.notna(ts_start) and pd.notna(ts_end):
            meals, boluses = _events_in_window(workbook_events, ts_start, ts_end)

    return PeriodMetrics(
        patient_id=patient_id,
        period=period,
        cohort=cohort,
        regimen=regimen,
        n_samples=int(valid.sum()),
        duration_h=duration_h,
        mean_mgdl=mean,
        sd_mgdl=sd,
        cv_pct=cv_pct,
        tir_pct=tir,
        tbr1_pct=tbr1,
        tbr2_pct=tbr2,
        tar1_pct=tar1,
        tar2_pct=tar2,
        gmi_pct=gmi,
        mage_mgdl=mage_val,
        diurnal_mean_mgdl=_diurnal(cgm_v, hours),
        decimated_trace_mgdl=[float(x) for x in cgm_day],
        notable_events=_top_events(cgm_day, timestamps_day),
        noise_sigma_mgdl=workbook_noise_sigma,
        dropout_rate_pct=workbook_dropout_pct,
        # Caller is responsible for passing pairs only on the first day of
        # each workbook so the per-patient calibration fit doesn't double-
        # count the same (cgm, cbg) samples N times across N days.
        cgm_cbg_pairs=workbook_pairs,
        day_idx=day_idx,
        date=date_str,
        meals=meals,
        boluses=boluses,
    )


# ── Patient summary table reader ─────────────────────────────────────

_HBA1C_NGSP = lambda mmol_mol: round(0.0915 * float(mmol_mol) + 2.15, 2)


def _read_summary(path: Path) -> dict[str, dict]:
    """Return ``{patient_id: features_dict}`` from a summary workbook.

    Deduplicates across recording periods by taking the median per-patient
    feature value (some patients appear in multiple summary rows because they
    have multiple recording periods).
    """
    df = pd.read_excel(path, sheet_name=0)
    # Patient Number column is e.g. "1001_0_20210730"; the leading group is
    # the patient ID.
    pid_col = _find_column(df.columns, "patient number", "patient")
    if pid_col is None:
        return {}
    df["_pid"] = df[pid_col].astype(str).str.split("_").str[0]
    cols = {
        "age_yr":            _find_column(df.columns, "age"),
        "sex":               _find_column(df.columns, "gender"),
        "height_m":          _find_column(df.columns, "height"),
        "weight_kg":         _find_column(df.columns, "weight"),
        "bmi":               _find_column(df.columns, "bmi"),
        "hba1c_mmol_mol":    _find_column(df.columns, "hba1c"),
        "duration_yr":       _find_column(df.columns, "duration of diabetes"),
    }
    out: dict[str, dict] = {}
    for pid, group in df.groupby("_pid"):
        feat: dict = {}
        for k, c in cols.items():
            if c is None:
                continue
            vals = pd.to_numeric(group[c], errors="coerce")
            v = vals.median()
            if not np.isnan(v):
                feat[k] = float(v)
        if "hba1c_mmol_mol" in feat:
            feat["hba1c_pct_ngsp"] = _HBA1C_NGSP(feat["hba1c_mmol_mol"])
        out[str(pid)] = feat
    return out


# ── Cohort aggregation ───────────────────────────────────────────────

_METRIC_FIELDS = (
    "mean_mgdl",
    "sd_mgdl",
    "cv_pct",
    "tir_pct",
    "tbr1_pct",
    "tbr2_pct",
    "tar1_pct",
    "tar2_pct",
    "gmi_pct",
    "mage_mgdl",
)


def _patient_means(periods: list[PeriodMetrics]) -> dict[str, dict]:
    """Average period metrics per patient (within a single cohort/regimen)."""
    by_patient: dict[str, list[PeriodMetrics]] = {}
    for p in periods:
        by_patient.setdefault(p.patient_id, []).append(p)
    out: dict[str, dict] = {}
    for pid, ps in by_patient.items():
        agg: dict = {}
        for f in _METRIC_FIELDS:
            vals = [getattr(p, f) for p in ps if not np.isnan(getattr(p, f))]
            agg[f] = float(np.mean(vals)) if vals else float("nan")
        diurnals = np.array([p.diurnal_mean_mgdl for p in ps], dtype=float)
        agg["diurnal_mean_mgdl"] = np.nanmean(diurnals, axis=0).tolist()
        agg["regimen"] = ps[0].regimen
        out[pid] = agg
    return out


def _quantiles(values: Iterable[float]) -> dict | None:
    arr = np.array([v for v in values if not np.isnan(v)], dtype=float)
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


def _build_cohort(patients: dict[str, dict]) -> dict | None:
    if not patients:
        return None
    metrics: dict = {}
    for f in _METRIC_FIELDS:
        q = _quantiles(p[f] for p in patients.values())
        if q is not None:
            metrics[f] = q
    diurnals = np.array(
        [p["diurnal_mean_mgdl"] for p in patients.values()], dtype=float
    )
    return {
        "n": len(patients),
        "patient_ids": sorted(patients.keys()),
        "metrics": metrics,
        "diurnal_mean_mgdl": {
            "q50": np.nanmedian(diurnals, axis=0).round(2).tolist(),
            "q5":  np.nanquantile(diurnals, 0.05, axis=0).round(2).tolist(),
            "q95": np.nanquantile(diurnals, 0.95, axis=0).round(2).tolist(),
        },
    }


def _build_cohort_from_day_periods(
    periods: list[PeriodMetrics],
) -> dict | None:
    """Build a cohort band by i.i.d. flattening over (patient, day) rows.

    Each PeriodMetrics row contributes one observation to the quantile band.
    A patient with 12 days contributes 12 rows. Quantile estimates are over
    n_patient_days (typically ~12× larger than the patient count), giving
    much more stable q5/q95 than the legacy patient-mean approach. The
    runtime comparison code at signal_analysis.py reads ``metrics[*].q5/q95/n``
    unchanged; ``n`` here is the patient-day count to reflect the actual
    sample size used for the band.
    """
    if not periods:
        return None
    metrics: dict = {}
    for f in _METRIC_FIELDS:
        q = _quantiles(getattr(p, f) for p in periods)
        if q is not None:
            metrics[f] = q
    diurnals = np.array(
        [p.diurnal_mean_mgdl for p in periods], dtype=float
    )
    patient_ids = sorted({p.patient_id for p in periods})
    return {
        "n": len(patient_ids),  # distinct patients
        "n_patient_days": len(periods),
        "patient_ids": patient_ids,
        "metrics": metrics,
        "diurnal_mean_mgdl": {
            "q50": np.nanmedian(diurnals, axis=0).round(2).tolist(),
            "q5":  np.nanquantile(diurnals, 0.05, axis=0).round(2).tolist(),
            "q95": np.nanquantile(diurnals, 0.95, axis=0).round(2).tolist(),
        },
    }


# ── Per-subject records (k-NN data) ──────────────────────────────────

def _build_subjects(
    periods: list[PeriodMetrics],
    summary: dict[str, dict],
    cohort_label: str,
) -> list[dict]:
    """One record per unique patient for k-NN matching at runtime.

    The top-level ``metrics`` field is the patient's mean across their
    per-day rows — this is what kNN neighbor display shows at runtime.
    Per-day metrics are also exposed in ``day_summaries`` so consumers can
    inspect within-patient variability without re-reading the dataset.
    """
    by_patient: dict[str, list[PeriodMetrics]] = {}
    for p in periods:
        by_patient.setdefault(p.patient_id, []).append(p)

    out: list[dict] = []
    for pid, ps in by_patient.items():
        ps_sorted = sorted(ps, key=lambda p: p.day_idx)
        agg_metrics: dict = {}
        for f in _METRIC_FIELDS:
            vals = [getattr(p, f) for p in ps_sorted if not np.isnan(getattr(p, f))]
            if vals:
                agg_metrics[f] = round(float(np.mean(vals)), 3)
        feat = dict(summary.get(pid, {}))
        # Per-day metric snapshots — populated here without LLM prose.
        # ``_attach_day_summaries`` may later add a ``summary`` key to each
        # entry with the LLM-generated narrative for that day.
        day_records: list[dict] = []
        for p in ps_sorted:
            day_metrics: dict = {}
            for f in _METRIC_FIELDS:
                v = getattr(p, f)
                if not np.isnan(v):
                    day_metrics[f] = round(float(v), 3)
            day_records.append({
                "day_idx": p.day_idx,
                "date": p.date,
                "metrics": day_metrics,
                "meals": p.meals,
                "boluses": p.boluses,
            })
        record = {
            "id": pid,
            "cohort": cohort_label,
            "regimen": ps_sorted[0].regimen,
            "n_periods": len(ps_sorted),
            "n_days": len(ps_sorted),
            "features": feat,
            "metrics": agg_metrics,
            "day_summaries": day_records,
        }
        out.append(record)
    out.sort(key=lambda r: r["id"])
    return out


# ── Sensor priors (device-level, pooled across cohorts) ──────────────

def _fit_calibration_per_patient(
    pairs_by_patient: dict[str, list[tuple[float, float]]],
) -> tuple[list[float], list[float]]:
    """Per-patient OLS: ``CGM ≈ a · CBG + b``.

    Returns (a_list, b_list), one entry per patient with ≥5 paired samples.
    """
    a_list: list[float] = []
    b_list: list[float] = []
    for pid, pairs in pairs_by_patient.items():
        if len(pairs) < 5:
            continue
        arr = np.asarray(pairs, dtype=float)
        cgm, cbg = arr[:, 0], arr[:, 1]
        # OLS: cgm = a*cbg + b
        a, b = np.polyfit(cbg, cgm, 1)
        if np.isfinite(a) and np.isfinite(b):
            a_list.append(float(a))
            b_list.append(float(b))
    return a_list, b_list


def _build_sensor_priors(all_periods: list[PeriodMetrics]) -> dict:
    """Pool every patient's sensor stats across cohorts (T1DM + T2DM).

    Sensor noise / dropout / calibration drift are device properties of the
    FreeStyle Libre H, not disease properties — so pooling 112 patients is
    statistically valid and far more robust than n=12.
    """
    # Per-patient aggregation
    by_patient_noise: dict[str, list[float]] = {}
    by_patient_dropout: dict[str, list[float]] = {}
    by_patient_pairs: dict[str, list[tuple[float, float]]] = {}
    for p in all_periods:
        by_patient_noise.setdefault(p.patient_id, []).append(p.noise_sigma_mgdl)
        by_patient_dropout.setdefault(p.patient_id, []).append(p.dropout_rate_pct)
        by_patient_pairs.setdefault(p.patient_id, []).extend(p.cgm_cbg_pairs)

    noise_per_pat = [
        float(np.nanmean(v)) for v in by_patient_noise.values() if v
    ]
    dropout_per_pat = [
        float(np.nanmean(v)) for v in by_patient_dropout.values() if v
    ]
    a_list, b_list = _fit_calibration_per_patient(by_patient_pairs)
    n_pairs_total = sum(len(p) for p in by_patient_pairs.values())
    n_pat_with_pairs = sum(1 for p in by_patient_pairs.values() if len(p) >= 5)

    return {
        "device": "FreeStyle Libre H (Abbott)",
        "sampling_interval_min": 15,
        "n_subjects_pooled": len({p.patient_id for p in all_periods}),
        "n_paired_cgm_cbg_total": n_pairs_total,
        "n_subjects_with_calibration_fit": n_pat_with_pairs,
        "noise_sigma_mgdl": _quantiles(noise_per_pat),
        "dropout_rate_pct": _quantiles(dropout_per_pat),
        "calibration_drift": {
            "model": "CGM = a * CBG + b (per-patient OLS, fingerstick CBG as reference)",
            "a_gain": _quantiles(a_list),
            "b_offset_mgdl": _quantiles(b_list),
            "note": (
                "CBG fingerstick is itself ~10% MARD; this biases b but a is "
                "robust. Drift over sensor lifetime (Vettoretti's a1·t term) "
                "is not refit because Shanghai workbooks lack day-since-insert "
                "metadata; the static a/b is interpreted as the median "
                "Libre-H gain/offset across the 14-day wear period."
            ),
        },
    }


# ── Driver ───────────────────────────────────────────────────────────

def _scan_cohort(folder: Path, cohort_label: str) -> list[PeriodMetrics]:
    """Walk every workbook in *folder* and emit one ``PeriodMetrics`` per
    (patient, 24h-window). Patients with multiple workbooks have day_idx
    counted continuously across workbooks for the same patient.
    """
    out: list[PeriodMetrics] = []
    next_day_idx: dict[str, int] = {}
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() not in {".xls", ".xlsx"}:
            continue
        if path.name.startswith("~$") or path.name.startswith("."):
            continue
        # Filenames look like 1001_0_20210730.xlsx
        stem = path.stem
        parts = stem.split("_")
        if len(parts) < 2:
            continue
        patient_id = parts[0]
        period = parts[1]
        try:
            df = pd.read_excel(path, sheet_name=0)
        except Exception as exc:
            logger.warning("Failed to read %s: %s", path.name, exc)
            continue

        sensor = _compute_workbook_sensor_stats(df)
        if sensor is None:
            logger.warning("Skipped (insufficient data): %s", path.name)
            continue
        cgm_full, timestamps_full, noise_sigma, dropout_pct, pairs = sensor
        regimen = _classify_regimen(df)
        workbook_events = _extract_workbook_events(df)

        windows = _extract_24h_windows(cgm_full, timestamps_full)
        if not windows:
            logger.warning("No clean 24h windows: %s", path.name)
            continue

        # Calibration pairs are workbook-level — attach to the FIRST window
        # of this workbook only. If the same patient has multiple workbooks,
        # each workbook still gets one pair-bearing day_idx.
        first_window = True
        for cgm_day, ts_day in windows:
            day_idx = next_day_idx.get(patient_id, 0)
            m = _compute_day_period(
                cgm_day,
                ts_day,
                patient_id=patient_id,
                period=period,
                cohort=cohort_label,
                regimen=regimen,
                day_idx=day_idx,
                workbook_noise_sigma=noise_sigma,
                workbook_dropout_pct=dropout_pct,
                workbook_pairs=pairs if first_window else [],
                workbook_events=workbook_events,
            )
            first_window = False
            if m is None:
                continue
            out.append(m)
            next_day_idx[patient_id] = day_idx + 1
    return out


def _build_summary_plans(
    subjects: list[dict], periods: list[PeriodMetrics], cohort_filter: str = "t1dm",
) -> list[dict]:
    """Build one summarizer-input dict per (patient, day).

    Each plan describes a single 24h window so the LLM can write a day-level
    prose summary. ``id`` is the patient_id; ``day_context["day_idx"]``
    identifies which day. The returned plans can have many entries per
    patient (~12 for a typical Shanghai recording).
    """
    by_pid: dict[str, list[PeriodMetrics]] = {}
    for p in periods:
        if p.cohort != cohort_filter:
            continue
        by_pid.setdefault(p.patient_id, []).append(p)
    plans: list[dict] = []
    for s in subjects:
        if s.get("cohort") != cohort_filter:
            continue
        ps = sorted(by_pid.get(s["id"], []), key=lambda p: p.day_idx)
        if not ps:
            continue
        for p in ps:
            day_context = {
                "day_idx": p.day_idx,
                "date": p.date,
                "duration_h": p.duration_h,
                "n_samples": p.n_samples,
                "metrics": {
                    "mean_mgdl": p.mean_mgdl,
                    "sd_mgdl": p.sd_mgdl,
                    "cv_pct": p.cv_pct,
                    "tir_pct": p.tir_pct,
                    "tbr1_pct": p.tbr1_pct,
                    "tbr2_pct": p.tbr2_pct,
                    "tar1_pct": p.tar1_pct,
                    "tar2_pct": p.tar2_pct,
                    "gmi_pct": p.gmi_pct,
                    "mage_mgdl": p.mage_mgdl,
                },
                "diurnal_mean": p.diurnal_mean_mgdl,
                "decimated_trace": p.decimated_trace_mgdl,
                "notable_events": p.notable_events,
                "meals": p.meals,
                "boluses": p.boluses,
            }
            plans.append({
                "id": s["id"],
                "regimen": s.get("regimen", "?"),
                "features": s.get("features", {}),
                "day_context": day_context,
            })
    return plans


def _attach_summaries(
    subjects: list[dict], periods: list[PeriodMetrics], model: str | None = None,
) -> str | None:
    """Generate per-day LLM summaries and mutate ``subjects`` in place.

    Each subject's ``day_summaries`` list (built by ``_build_subjects``) is
    enriched with a ``summary`` key per entry, holding the day-level prose
    description. Returns the model identifier actually used, or ``None``
    if summarization was skipped.
    """
    import asyncio

    from agents.post_processor.config.loader import load_dotenv
    from agents.post_processor.config.schema import Config
    from agents.post_processor.providers.registry import create_provider
    from agents.post_processor.skills.cgm_realism.llm_summarizer import summarize_all

    load_dotenv()
    config_path = PROJECT_ROOT / "config.yaml"
    config = Config.from_yaml(str(config_path))
    provider = create_provider(config)
    used_model = model or provider.get_default_model()

    plans = _build_summary_plans(subjects, periods, cohort_filter="t1dm")
    if not plans:
        logger.warning("_attach_summaries: no T1DM patient-days to summarize")
        return None
    n_patients = len({p["id"] for p in plans})
    logger.info(
        "Summarizing %d patient-days across %d T1DM patients via %s ...",
        len(plans), n_patients, used_model,
    )

    # Returns {(patient_id, day_idx): summary_dict}
    summaries = asyncio.run(summarize_all(plans, provider, used_model))

    n_attached = 0
    for s in subjects:
        for day_rec in s.get("day_summaries", []):
            key = (s["id"], int(day_rec.get("day_idx", 0)))
            summ = summaries.get(key)
            if summ:
                day_rec["summary"] = summ
                n_attached += 1
    logger.info(
        "Attached %d/%d day summaries (%d failed)",
        n_attached, len(plans), len(plans) - n_attached,
    )
    return used_model


def build_priors(skip_summaries: bool = False, summary_model: str | None = None) -> dict:
    zip_path = fetch_dataset()
    unpack(zip_path)

    t1_periods = _scan_cohort(UNPACKED_DIR / "Shanghai_T1DM", "t1dm")
    t2_periods = _scan_cohort(UNPACKED_DIR / "Shanghai_T2DM", "t2dm")
    t1_summary = _read_summary(UNPACKED_DIR / "Shanghai_T1DM_Summary.xlsx")
    t2_summary = _read_summary(UNPACKED_DIR / "Shanghai_T2DM_Summary.xlsx")
    logger.info(
        "Read %d T1DM periods (%d summary rows), %d T2DM periods (%d summary rows)",
        len(t1_periods),
        len(t1_summary),
        len(t2_periods),
        len(t2_summary),
    )

    cohorts: dict[str, dict] = {}
    # Pooled T1DM — quantile band over patient-days (i.i.d. flatten).
    cohorts["t1dm_adult"] = _build_cohort_from_day_periods(t1_periods)
    # MDI/CSII subsets — drop the cohort if <3 distinct patients (n_patient_days
    # is much larger but the distinct-patient floor preserves the previous
    # behavior of skipping cohorts with too few unique subjects).
    for regimen in ("mdi", "csii"):
        sub = [p for p in t1_periods if p.regimen == regimen]
        cohort_key = f"t1dm_adult_{regimen}"
        c = _build_cohort_from_day_periods(sub)
        if c is not None and c["n"] >= 3:
            cohorts[cohort_key] = c
        else:
            logger.info(
                "Skipped %s (n=%s, need ≥3)",
                cohort_key,
                c["n"] if c else 0,
            )
    # Pooled T2DM
    cohorts["t2dm_adult"] = _build_cohort_from_day_periods(t2_periods)

    subjects = (
        _build_subjects(t1_periods, t1_summary, "t1dm")
        + _build_subjects(t2_periods, t2_summary, "t2dm")
    )
    sensor_priors = _build_sensor_priors(t1_periods + t2_periods)

    used_summary_model: str | None = None
    if not skip_summaries:
        used_summary_model = _attach_summaries(
            subjects, t1_periods, model=summary_model,
        )

    return {
        "schema_version": 3,
        "granularity": "patient_day",
        "summary_model": used_summary_model,
        "source": (
            "Zhao et al. 2023, Shanghai T1DM/T2DM, "
            "doi:10.1038/s41597-023-01940-7, CC-BY 4.0 "
            "(https://figshare.com/articles/dataset/diabetes_datasets_zip/21600933)"
        ),
        "raw_data_md5": EXPECTED_MD5,
        "metric_definitions": {
            "tir_pct": "% of samples in [70, 180] mg/dL (Battelino 2019)",
            "tbr1_pct": "% of samples < 70 mg/dL",
            "tbr2_pct": "% of samples < 54 mg/dL",
            "tar1_pct": "% of samples > 180 mg/dL",
            "tar2_pct": "% of samples > 250 mg/dL",
            "cv_pct": "100 * SD / mean glucose",
            "gmi_pct": "3.31 + 0.02392 * mean_mgdl",
            "mage_mgdl": "Mean amplitude of glycemic excursions > 1 SD (Service 1970)",
            "diurnal_mean_mgdl": "Hour-of-day mean (24 elements, 0..23)",
        },
        "consumer_note": (
            "Quantile bands are population priors. The CompareReferenceTool "
            "should select the most specific cohort whose engine "
            "controller_name matches the simulated subject (OpenLoop → "
            "t1dm_adult_mdi; closed-loop/HCL → t1dm_adult_csii); fall back "
            "to t1dm_adult when n < 5. T2DM cohort is provided for future "
            "use only — no T2DM engine exists today."
        ),
        "cohorts": {k: v for k, v in cohorts.items() if v is not None},
        "subjects": subjects,
        "sensor_priors": sensor_priors,
    }


def smoke_check(priors: dict) -> None:
    """Sanity-check the produced JSON. Raises on failure."""
    if priors.get("granularity") != "patient_day":
        raise AssertionError(
            f"granularity={priors.get('granularity')} (expected 'patient_day')"
        )
    t1 = priors["cohorts"].get("t1dm_adult")
    if t1 is None:
        raise AssertionError("missing t1dm_adult cohort")
    if t1["n"] < 10:
        raise AssertionError(f"t1dm_adult n={t1['n']} (expected ≥10 distinct patients)")
    n_pd_t1 = t1.get("n_patient_days", 0)
    if n_pd_t1 < 50:
        raise AssertionError(
            f"t1dm_adult n_patient_days={n_pd_t1} (expected ≥50)"
        )
    tir = t1["metrics"]["tir_pct"]
    if not (10 <= tir["q50"] <= 90):
        raise AssertionError(f"t1dm_adult TIR q50={tir['q50']:.1f} out of [10,90]")
    cv = t1["metrics"]["cv_pct"]
    if not (15 <= cv["q50"] <= 60):
        raise AssertionError(f"t1dm_adult CV q50={cv['q50']:.1f} out of [15,60]")
    t2 = priors["cohorts"].get("t2dm_adult")
    if t2 is None or t2["n"] < 50:
        raise AssertionError(f"t2dm_adult missing or n<50")

    # Phase 2 additions
    subjects = priors.get("subjects", [])
    n_t1 = sum(1 for s in subjects if s["cohort"] == "t1dm")
    n_t2 = sum(1 for s in subjects if s["cohort"] == "t2dm")
    if n_t1 < 10 or n_t2 < 50:
        raise AssertionError(f"subjects undercount t1={n_t1} t2={n_t2}")
    n_with_hba1c = sum(
        1 for s in subjects if "hba1c_pct_ngsp" in s.get("features", {})
    )
    if n_with_hba1c < 100:
        raise AssertionError(f"subjects with HbA1c={n_with_hba1c} (expected ≥100)")
    sp = priors.get("sensor_priors")
    if sp is None or sp["n_subjects_pooled"] < 100:
        raise AssertionError("sensor_priors missing or n < 100")
    if sp["n_subjects_with_calibration_fit"] < 50:
        raise AssertionError("calibration fit n < 50")

    print("smoke_check OK")
    print(
        f"  t1dm_adult     n={t1['n']} patient_days={t1.get('n_patient_days', '?')}  "
        f"TIR_q50={tir['q50']:.1f}%  CV_q50={cv['q50']:.1f}%"
    )
    print(
        f"  t2dm_adult     n={t2['n']} patient_days={t2.get('n_patient_days', '?')}  "
        f"TIR_q50={t2['metrics']['tir_pct']['q50']:.1f}%  "
        f"CV_q50={t2['metrics']['cv_pct']['q50']:.1f}%"
    )
    for k in ("t1dm_adult_mdi", "t1dm_adult_csii"):
        sub = priors["cohorts"].get(k)
        if sub is None:
            print(f"  {k:14s} (skipped, insufficient n)")
            continue
        print(
            f"  {k:14s} n={sub['n']} patient_days={sub.get('n_patient_days', '?')}  "
            f"TIR_q50={sub['metrics']['tir_pct']['q50']:.1f}%  "
            f"CV_q50={sub['metrics']['cv_pct']['q50']:.1f}%"
        )
    print(
        f"  subjects      total={len(subjects)} (T1DM={n_t1}, T2DM={n_t2}); "
        f"with HbA1c={n_with_hba1c}"
    )
    a = sp["calibration_drift"]["a_gain"]
    b = sp["calibration_drift"]["b_offset_mgdl"]
    print(
        f"  sensor_priors n_subj={sp['n_subjects_pooled']} "
        f"n_pairs={sp['n_paired_cgm_cbg_total']} "
        f"calib_fit_subj={sp['n_subjects_with_calibration_fit']}"
    )
    print(
        f"    noise_sigma q50={sp['noise_sigma_mgdl']['q50']:.2f} mg/dL  "
        f"dropout q50={sp['dropout_rate_pct']['q50']:.2f}%"
    )
    print(
        f"    a_gain q50={a['q50']:.3f}  b_offset q50={b['q50']:+.2f} mg/dL"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--smoke", action="store_true", help="run sanity checks on output")
    parser.add_argument(
        "--skip-summaries",
        action="store_true",
        help="skip the LLM-based per-patient summarization pass (no API calls)",
    )
    parser.add_argument(
        "--summary-model",
        default=None,
        help="override the LLM model used for per-patient summarization "
             "(default: agent's default model)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    priors = build_priors(
        skip_summaries=args.skip_summaries, summary_model=args.summary_model,
    )
    OUTPUT_PATH.write_text(json.dumps(priors, indent=2), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH} ({OUTPUT_PATH.stat().st_size:,} bytes)")
    if args.smoke:
        smoke_check(priors)
    return 0


if __name__ == "__main__":
    sys.exit(main())
