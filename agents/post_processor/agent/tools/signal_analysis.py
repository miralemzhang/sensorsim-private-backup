"""Signal analysis tools — inspect_signal and compare_reference."""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from agents.post_processor.agent.signal_type_resolver import classify_signal
from agents.post_processor.agent.slot_schemas import (
    BINARY_SIGNAL_TYPES,
    CONTINUOUS_SIGNAL_TYPES,
)
from agents.post_processor.agent.tools.base import Tool
from agents.post_processor.agent.tools.signal_modifier import physiological_warnings
from agents.post_processor.skills.cgm_realism.metrics import mage as cgm_mage

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────
# Built-in reference ranges (literature-sourced)
# ────────────��─────────────────────────────────────────

REFERENCE_RANGES: dict[str, dict[str, Any]] = {
    "ecg": {
        # Keys match agents/post_processor/skills/ecg_realism/metrics.py
        # so _analyze_ecg can compare measured metrics directly. Amplitude
        # ranges are Lead II — Pulse emits Lead III (~3-5x lower amplitudes).
        "hr_bpm": {"normal": (60, 100), "source": "Standard"},
        "qrs_duration_ms": {"normal": (70, 100), "max": 120, "source": "AHA/ACC/HRS 2007"},
        "qt_interval_ms": {"normal": (350, 450), "source": "Standard cardiology"},
        "pr_interval_ms": {"normal": (120, 200), "source": "Standard cardiology"},
        "r_amplitude_mv": {"normal": (0.5, 2.0), "source": "Standard cardiology (Lead II)"},
        "t_amplitude_mv": {"normal": (0.1, 0.5), "source": "ECGWaves.com"},
        "sdnn_ms": {"range": (32, 93), "source": "Nunan et al. 2010"},
        "rmssd_ms": {"range": (19, 75), "source": "Nunan et al. 2010"},
    },
    "heart_rate": {
        "resting_bpm": {"normal": (60, 100), "source": "Standard"},
        "hrv_sdnn_ms": {"mean": 50, "std": 16, "range": (32, 93), "source": "Nunan et al. 2010 (n=21,438)"},
        "hrv_rmssd_ms": {"mean": 42, "std": 15, "range": (19, 75), "source": "Nunan et al. 2010"},
        "lf_hf_ratio": {"mean": 2.8, "std": 2.6, "range": (1.1, 11.6), "source": "Nunan et al. 2010"},
    },
    "blood_pressure": {
        "sbp_mmhg": {"normal": (90, 140), "source": "Standard"},
        "dbp_mmhg": {"normal": (60, 90), "source": "Standard"},
        "beat_sbp_sd_mmhg": {"mean": 15.2, "std": 3.5, "source": "Pstras et al. PMC5394576"},
        "beat_dbp_sd_mmhg": {"mean": 13.0, "std": 2.6, "source": "Pstras et al."},
        "monitor_mean_diff_mmhg": {"max": 5, "source": "ISO 81060-2:2018"},
        "monitor_sd_mmhg": {"max": 8, "source": "ISO 81060-2:2018"},
    },
    "spo2": {
        "normal_pct": {"normal": (95, 100), "source": "Standard"},
        "arms_pct": {"max": 3.0, "source": "ISO 80601-2-61:2025 FDIS"},
        "odi_events_per_hour": {"max_normal": 5, "source": "PMC8889990"},
    },
    "respiration": {
        "tidal_volume_cv_pct": {"mean": 26.0, "std": 7.5, "range": (19, 34), "source": "Loveridge et al. 1984"},
        "respiratory_rate_cv_pct": {"range": (16, 22), "source": "PMC8339683"},
        "sigh_frequency_per_hour": {"normal": 12, "source": "Ramirez 2014"},
        "sigh_amplitude_multiplier": {"range": (2, 5), "source": "Ramirez 2014"},
    },
    "temperature": {
        "circadian_amplitude_degc": {"range": (0.25, 0.5), "source": "PMC7678948"},
        "nadir_hour": {"normal": 4, "source": "PMC7678948"},
        "peak_hour": {"normal": 18, "source": "PMC7678948"},
        "measurement_accuracy_degc": {"max": 0.3, "source": "ISO 80601-2-56:2017"},
    },
    "cgm": {
        "tir_pct": {"min": 70, "source": "Battelino et al. 2019"},
        "tbr_level1_pct": {"max": 4, "source": "Battelino et al. 2019"},
        "tar_level1_pct": {"max": 25, "source": "Battelino et al. 2019"},
        "cv_pct": {"max": 36, "preferred_max": 33, "source": "International Consensus 2019"},
        "mage_normal_mgdl": {"range": (30, 40), "source": "Yu et al. 2018"},
        "mage_t1d_mgdl": {"range": (80, 150), "source": "Yu et al. 2018"},
    },
    "emg": {
        "amplitude_mvc_uv_rms": {"range": (500, 5000), "source": "SENIAM; Konrad 2005"},
        "amplitude_rest_uv_rms": {"range": (1, 5), "source": "Merletti et al. 2020"},
        "mdf_forearm_ext_hz": {"range": (70, 110), "source": "Merletti et al. 2020"},
        "mdf_forearm_flex_hz": {"range": (60, 90), "source": "General literature"},
        "bandwidth_hz": {"range": (20, 500), "dominant": (20, 150), "source": "SENIAM; ISEK"},
    },
    # Continuous wearable IMU (wimusim / RealDisp body-worn layout)
    "imu_accel": {
        "rest_magnitude_ms2":     {"normal": (9.5, 10.1), "source": "1g gravity +/- wearable noise"},
        "activity_magnitude_ms2": {"range": (0, 30), "source": "HAR / RealDisp literature"},
        "walking_step_freq_hz":   {"range": (1.4, 2.4), "source": "gait analysis"},
        "running_step_freq_hz":   {"range": (2.5, 3.5), "source": "gait analysis"},
    },
    "imu_gyro": {
        "rest_magnitude_rads":     {"max": 0.1, "source": "rest"},
        "activity_magnitude_rads": {"range": (0, 10), "source": "HAR literature"},
    },
}


# Binary ambient-sensor reference ranges (virtualhome-style PIR / contact /
# appliance-power traces already resampled to a uint8 grid).
REFERENCE_RANGES_BINARY: dict[str, dict[str, Any]] = {
    "ambient_motion": {
        "duty_cycle_pct":        {"range": (2, 15),  "source": "CASAS occupied-home typical"},
        "events_per_hour":       {"range": (0, 60),  "source": "PIR baseline"},
        "min_active_duration_s": {"min": 2,          "source": "PIR cooldown default 30s"},
    },
    "ambient_contact": {
        "events_per_hour":        {"range": (0, 50),  "source": "door/cupboard daily use"},
        "mean_active_duration_s": {"range": (2, 600), "source": "door open duration"},
    },
    "ambient_power": {
        "duty_cycle_pct":     {"range": (0, 100),   "source": "device-dependent"},
        "mean_on_duration_s": {"range": (60, 7200), "source": "appliance runtime"},
    },
}


# ──────────────────────────────────────────────────────
# Empirical priors (per-cohort quantile bands, ETLed offline)
# ──────────────────────────────────────────────────────

# JSON lives next to each signal-type's SKILL.md so the priors and the
# LLM guidance ship together. See ``skills/<signal>_realism/build_priors.py``.
_CGM_PRIORS_PATH = (
    Path(__file__).resolve().parents[2]
    / "skills" / "cgm_realism" / "cgm_priors.json"
)
_ECG_PRIORS_PATH = (
    Path(__file__).resolve().parents[2]
    / "skills" / "ecg_realism" / "ecg_priors.json"
)
_VITALS_PRIORS_PATH = (
    Path(__file__).resolve().parents[2]
    / "skills" / "vitals_realism" / "vitals_priors.json"
)


@lru_cache(maxsize=1)
def _load_cgm_priors() -> dict | None:
    """Return the parsed ``cgm_priors.json`` dict, or None if unavailable.

    Cached for the process lifetime; re-running ``build_priors.py`` requires
    a process restart to take effect (acceptable for our agent loop).
    """
    if not _CGM_PRIORS_PATH.is_file():
        return None
    try:
        return json.loads(_CGM_PRIORS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("failed to load %s", _CGM_PRIORS_PATH)
        return None


@lru_cache(maxsize=1)
def _load_ecg_priors() -> dict | None:
    """Return the parsed ``ecg_priors.json`` dict, or None if unavailable."""
    if not _ECG_PRIORS_PATH.is_file():
        return None
    try:
        return json.loads(_ECG_PRIORS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("failed to load %s", _ECG_PRIORS_PATH)
        return None


@lru_cache(maxsize=1)
def _load_vitals_priors() -> dict | None:
    """Return parsed ``vitals_priors.json`` (VitalDB), or None if unavailable.

    Used by the non-ECG continuous channels Pulse emits (heart_rate,
    blood_pressure SBP/DBP, spo2, respiration, tidal_volume, temperature)
    to surface a real surgical-cohort distribution to the diagnostician.
    """
    if not _VITALS_PRIORS_PATH.is_file():
        return None
    try:
        return json.loads(_VITALS_PRIORS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("failed to load %s", _VITALS_PRIORS_PATH)
        return None


def _vitals_features_from_bb(bb: "Blackboard | None") -> dict | None:
    """Extract demographic feature vector for vitals k-NN matching.

    Same signature as ``_ecg_features_from_bb`` but without rhythm
    parsing — k-NN over (age, sex, bmi, baseline_hr) is sufficient
    for vitals matching since VitalDB doesn't have lead-specific
    diagnostic labels.
    """
    if bb is None:
        return None
    params = (bb.request or {}).get("parameters", {}) or {}
    if not params:
        return None
    out: dict[str, float | str | int] = {}
    age = params.get("age") or params.get("age_yr")
    if age is not None:
        try: out["age_yr"] = float(age)
        except (TypeError, ValueError): pass
    sex = params.get("sex")
    if sex is not None:
        if isinstance(sex, str):
            s = sex.strip().lower()
            if s.startswith("f"): out["sex"] = 0
            elif s.startswith("m"): out["sex"] = 1
        elif isinstance(sex, (int, float)):
            out["sex"] = int(sex)
    weight = params.get("body_weight") or params.get("weight") or params.get("weight_kg")
    height = params.get("height") or params.get("height_cm")
    try:
        if weight is not None:
            out["weight_kg"] = float(weight)
        if height is not None:
            h_m = float(height) / 100.0 if float(height) > 3 else float(height)
            out["height_m"] = h_m
        if "weight_kg" in out and "height_m" in out and out["height_m"] > 0:
            out["bmi"] = out["weight_kg"] / (out["height_m"] ** 2)
    except (TypeError, ValueError):
        pass
    hr = params.get("heart_rate_bpm") or params.get("baseline_hr_bpm") or params.get("heart_rate")
    if hr is not None:
        try: out["baseline_hr_bpm"] = float(hr)
        except (TypeError, ValueError): pass
    return out or None


@lru_cache(maxsize=1)
def _vitals_feature_scales() -> dict[str, float]:
    """Per-feature SD across all VitalDB cases. Cached for process lifetime."""
    priors = _load_vitals_priors() or {}
    subjects = priors.get("subjects", [])
    keys = ("age_yr", "sex", "bmi", "baseline_hr_bpm")
    out: dict[str, float] = {}
    for k in keys:
        vals = [s["features"].get(k) for s in subjects
                if k in s.get("features", {})]
        vals = [v for v in vals if isinstance(v, (int, float))]
        if vals:
            sd = float(np.std(vals))
            out[k] = sd if sd > 0 else 1.0
    return out


def _select_vitals_cohort(bb: "Blackboard | None", priors: dict) -> str:
    """Pick the most specific VitalDB cohort (sex × age bucket → pooled fallback)."""
    cohorts = priors.get("cohorts", {}) or {}
    pooled = "adult_pooled"
    if bb is None:
        return pooled
    feat = _vitals_features_from_bb(bb) or {}
    sex_idx = feat.get("sex")
    age = feat.get("age_yr")
    candidates = []
    if isinstance(sex_idx, (int, float)):
        candidates.append("adult_male" if sex_idx == 1 else "adult_female")
    if isinstance(age, (int, float)):
        if 18 <= age <= 45:
            candidates.append("young")
        elif 45 < age <= 65:
            candidates.append("middle")
        elif age > 65:
            candidates.append("elderly")
    # Pick the first cohort with sufficient n
    for c in candidates:
        sub = cohorts.get(c)
        if sub and sub.get("n", 0) >= 20:
            return c
    return pooled


def _ecg_features_from_bb(bb: "Blackboard | None") -> dict | None:
    """Extract feature vector for ECG k-NN matching.

    Mirrors ``_sim_features_from_bb`` for CGM but uses age / sex / BMI /
    baseline HR / SCP-ECG superclass instead of HbA1c / regimen.
    """
    if bb is None:
        return None
    params = (bb.request or {}).get("parameters", {}) or {}
    if not params:
        return None
    out: dict[str, float | str | int] = {}
    age = params.get("age") or params.get("age_yr")
    if age is not None:
        try:
            out["age_yr"] = float(age)
        except (TypeError, ValueError):
            pass
    sex = params.get("sex")
    if sex is not None:
        # Accept "M"/"F" strings or 0/1 numerics; map to PTB-XL convention
        # (0 = female, 1 = male)
        if isinstance(sex, str):
            s = sex.strip().lower()
            if s.startswith("f"):
                out["sex"] = 0
            elif s.startswith("m"):
                out["sex"] = 1
        elif isinstance(sex, (int, float)):
            out["sex"] = int(sex)
    weight = params.get("body_weight") or params.get("weight")
    height = params.get("height")
    try:
        if weight is not None:
            out["weight_kg"] = float(weight)
        if height is not None:
            h_m = float(height) / 100.0 if float(height) > 3 else float(height)
            out["height_m"] = h_m
        if "weight_kg" in out and "height_m" in out and out["height_m"] > 0:
            out["bmi"] = out["weight_kg"] / (out["height_m"] ** 2)
    except (TypeError, ValueError):
        pass
    hr = params.get("heart_rate_bpm") or params.get("baseline_hr_bpm") or params.get("heart_rate")
    if hr is not None:
        try:
            out["baseline_hr_bpm"] = float(hr)
        except (TypeError, ValueError):
            pass
    # SCP-ECG superclass derived from the actual Pulse input shape:
    #   • timed_actions[i].rhythm  — for Arrhythmia entries
    #   • conditions[i].type       — for ChronicVentricularSystolicDysfunction
    #     and the few other conditions that map to a non-NORM bucket.
    # Anything we cannot map confidently stays absent (the cohort selector
    # then falls back to adult_pooled — a safer default than NORM).

    # 1. Look for an Arrhythmia in timed_actions (this is where Pulse
    #    actually puts the rhythm — never at the top level of params).
    rhythm: str | None = None
    actions = params.get("timed_actions") or []
    if isinstance(actions, list):
        for a in actions:
            if not isinstance(a, dict):
                continue
            if str(a.get("type", "")).strip() == "Arrhythmia":
                r = a.get("rhythm")
                if isinstance(r, str) and r.strip():
                    rhythm = r.strip()
                    break

    # Pulse rhythm enum → SCP-ECG superclass. NormalSinus is the only one
    # that maps to NORM; everything else is a rhythm/conduction abnormality
    # that we route to STTC (the only PTB-XL bucket whose contents include
    # rhythm-class strips of comparable cohort size).
    _RHYTHM_SUPERCLASS = {
        "NormalSinus":                       "NORM",
        "SinusBradycardia":                  "STTC",
        "SinusTachycardia":                  "STTC",
        "Asystole":                          "STTC",
        "CoarseVentricularFibrillation":     "STTC",
        "FineVentricularFibrillation":       "STTC",
        "PulselessVentricularTachycardia":   "STTC",
        "StableVentricularTachycardia":      "STTC",
        "UnstableVentricularTachycardia":    "STTC",
        "SinusPulselessElectricalActivity":  "STTC",
    }

    # 2. Normalize conditions to a list of type-strings.
    cond = params.get("conditions") or []
    if isinstance(cond, str):
        cond = [cond]
    cond_types: list[str] = []
    for c in cond:
        if isinstance(c, dict):
            t = c.get("type") or c.get("name")
            if isinstance(t, str): cond_types.append(t.strip())
        elif isinstance(c, str):
            cond_types.append(c.strip())

    # Pulse condition type → SCP-ECG superclass (the only ones with
    # a defensible mapping; others — Anemia, Pneumonia, Dehydration,
    # Sepsis, COPD, etc. — affect ECG too subtly to bucket reliably,
    # so we leave them unmapped and let the matcher fall back to
    # adult_pooled.)
    _CONDITION_SUPERCLASS = {
        "ChronicVentricularSystolicDysfunction": "CD",
        "ChronicPericardialEffusion":            "CD",
    }

    # 3. Pick the most specific superclass available. Order of authority:
    #    arrhythmia rhythm  >  cardiac condition  >  default NORM (only if
    #    we can prove it's truly NormalSinus / no condition; otherwise
    #    leave unset so the cohort selector falls back to pooled).
    sup: str | None = None
    if rhythm in _RHYTHM_SUPERCLASS:
        sup = _RHYTHM_SUPERCLASS[rhythm]
    if sup is None or sup == "NORM":
        for t in cond_types:
            mapped = _CONDITION_SUPERCLASS.get(t)
            if mapped is not None:
                sup = mapped
                break
    if sup is None and not cond_types and (
        rhythm == "NormalSinus" or rhythm is None
    ):
        # Truly default: no rhythm action and no condition → assume NORM.
        sup = "NORM"

    if sup:
        out["scp_superclass"] = sup
    return out or None


def _sim_features_from_bb(bb: "Blackboard | None") -> dict | None:
    """Extract a feature vector for k-NN matching from the run's parameters.

    Returns ``None`` when the parameters dict is empty (typical pre-Profiler).
    Missing fields stay missing; the matcher down-weights them.
    """
    if bb is None:
        return None
    params = (bb.request or {}).get("parameters", {}) or {}
    if not params:
        return None
    out: dict[str, float | str] = {}
    if "HbA1c" in params:
        try:
            out["hba1c_pct_ngsp"] = float(params["HbA1c"])
        except (TypeError, ValueError):
            pass
    weight = params.get("body_weight")
    height = params.get("height")  # mgipsim PARAMETERS.json units = cm
    try:
        if weight is not None:
            out["weight_kg"] = float(weight)
        if height is not None:
            h_m = float(height) / 100.0 if float(height) > 3 else float(height)
            out["height_m"] = h_m
        if "weight_kg" in out and "height_m" in out and out["height_m"] > 0:
            out["bmi"] = out["weight_kg"] / (out["height_m"] ** 2)
    except (TypeError, ValueError):
        pass
    ctrl = str(params.get("controller_name", "")).strip().lower()
    if ctrl:
        if "openloop" in ctrl or ctrl in {"mdi", "open_loop"}:
            out["regimen"] = "mdi"
        elif any(k in ctrl for k in ("hcl", "closedloop", "closed_loop", "csii", "pump")):
            out["regimen"] = "csii"
    return out or None


# ── Sim meal pattern + per-day exemplar selection ────────────────────

# mgipsim exposes meal slots as ``<slot>_time_range`` (minutes since midnight)
# and ``<slot>_carb_range`` (grams) on ``bb.request.parameters``. We treat the
# midpoint of each range as the planned meal time / carb load. Slots with
# zero or missing ranges are skipped so a 3-meal sim doesn't synthesize
# phantom snacks.
_MGIPSIM_MEAL_SLOTS = (
    "breakfast",
    "am_snack",
    "lunch",
    "pm_snack",
    "dinner",
)


def _sim_meal_pattern_from_bb(bb: "Blackboard | None") -> list[tuple[float, float]]:
    """Return the simulator's planned meals as a list of ``(hour, grams)``.

    Reads ``<slot>_time_range`` (minutes since midnight) and
    ``<slot>_carb_range`` (grams) from ``bb.request.parameters``. Missing
    fields skip the slot. Returns ``[]`` when no meal config is present —
    the day-selector then falls back to metric-based matching.
    """
    if bb is None:
        return []
    params = (bb.request or {}).get("parameters", {}) or {}
    if not params:
        return []

    def _midpoint(rng: object) -> float | None:
        if not isinstance(rng, (list, tuple)) or len(rng) < 2:
            return None
        try:
            lo, hi = float(rng[0]), float(rng[1])
        except (TypeError, ValueError):
            return None
        return (lo + hi) / 2.0

    out: list[tuple[float, float]] = []
    for slot in _MGIPSIM_MEAL_SLOTS:
        t_mid = _midpoint(params.get(f"{slot}_time_range"))
        g_mid = _midpoint(params.get(f"{slot}_carb_range"))
        if t_mid is None or g_mid is None:
            continue
        if g_mid <= 0:
            continue
        out.append((t_mid / 60.0, g_mid))  # minutes-since-midnight → hours
    return out


def _meals_to_pattern(meals: list[dict]) -> list[tuple[float, float]]:
    """Convert a stored ``day_summaries[i].meals`` list to ``(hour, grams)``."""
    out: list[tuple[float, float]] = []
    for m in meals or []:
        t = m.get("time")
        g = m.get("total_g")
        if not isinstance(t, str) or ":" not in t or not isinstance(g, (int, float)):
            continue
        try:
            hh, mm = t.split(":")
            hour = float(hh) + float(mm) / 60.0
        except ValueError:
            continue
        if g > 0:
            out.append((hour, float(g)))
    return out


def _meal_pattern_distance(
    sim: list[tuple[float, float]],
    day: list[tuple[float, float]],
) -> float:
    """Greedy distance between two meal patterns — timing-only, soft.

    Sim meal carbs are recorded in CHO grams; Shanghai meal logs sum total
    *food* grams (rice, vegetables, meat, soup all contribute). The two
    are not on the same scale, so the gram delta has been dropped; we
    match purely on meal count and timing. Soft timing penalty: ``0`` if
    within 1h, linearly to ``1`` at 2h, plateau at ``1`` beyond. Unpaired
    meals on either side add ``1`` each. Lower is closer; no day pairs
    perfectly so the matcher stays usable when the sim's ranges and the
    Shanghai patient's recorded times don't overlap exactly. Hour
    differences wrap at midnight so a 23:30 meal vs a 00:30 sim plan
    counts as 1h apart, not 23h.
    """
    if not sim and not day:
        return 0.0
    if not sim or not day:
        return float(len(sim) + len(day))

    def _time_cost(s_hour: float, d_hour: float) -> float:
        # Wrap the hour difference around midnight: 23:30 vs 00:30 = 1h apart.
        raw = abs(s_hour - d_hour)
        a = min(raw, 24.0 - raw)
        if a <= 1.0:
            return 0.0
        if a >= 2.0:
            return 1.0
        return a - 1.0

    used = [False] * len(day)
    cost = 0.0
    for s_hour, _ in sim:
        best_idx = -1
        best_pair_cost = float("inf")
        for j, (d_hour, _) in enumerate(day):
            if used[j]:
                continue
            c = _time_cost(s_hour, d_hour)
            if c < best_pair_cost:
                best_pair_cost = c
                best_idx = j
        if best_idx >= 0:
            used[best_idx] = True
            cost += best_pair_cost
        else:
            cost += 1.0
    cost += 1.0 * sum(1 for u in used if not u)
    return cost


def _select_neighbor_day(
    subject: dict,
    sim_meal_pattern: list[tuple[float, float]],
    sim_metrics: dict[str, float] | None = None,
) -> dict | None:
    """Pick the most relevant day from a subject's ``day_summaries``.

    Selection priority:
      1. If ``sim_meal_pattern`` is non-empty: pick the day whose recorded
         meal events have the smallest meal-pattern distance.
      2. Otherwise (sim has no meal config): pick the day whose CV+MAGE+TIR
         vector is nearest the sim's measured metrics.
      3. Fallback: the median day by CV (a "typical" day for that patient).

    Returns the selected ``day_summaries[i]`` dict or ``None`` if the
    subject has no day records.
    """
    days = subject.get("day_summaries") or []
    if not days:
        return None

    if sim_meal_pattern:
        scored: list[tuple[float, dict]] = []
        for d in days:
            day_pat = _meals_to_pattern(d.get("meals", []))
            if not day_pat:
                continue
            scored.append((_meal_pattern_distance(sim_meal_pattern, day_pat), d))
        if scored:
            scored.sort(key=lambda x: x[0])
            return scored[0][1]

    if sim_metrics:
        def _metric_dist(day_metrics: dict) -> float:
            d = 0.0
            n = 0
            for k, scale in (("cv_pct", 10.0), ("mage_mgdl", 50.0), ("tir_pct", 25.0)):
                v_sim = sim_metrics.get(k)
                v_day = day_metrics.get(k)
                if isinstance(v_sim, (int, float)) and isinstance(v_day, (int, float)):
                    d += ((v_sim - v_day) / scale) ** 2
                    n += 1
            return float("inf") if n == 0 else (d / n) ** 0.5
        with_metrics = [(_metric_dist(d.get("metrics", {})), d) for d in days]
        with_metrics = [(c, d) for c, d in with_metrics if c != float("inf")]
        if with_metrics:
            with_metrics.sort(key=lambda x: x[0])
            return with_metrics[0][1]

    cv_sorted = sorted(
        days,
        key=lambda d: d.get("metrics", {}).get("cv_pct", float("inf")),
    )
    return cv_sorted[len(cv_sorted) // 2]


def _neighbor_day_distribution(subject: dict) -> dict:
    """Summarize the within-patient day-to-day variability of one neighbor.

    Returns per-metric q5/q50/q95 across the patient's day_summaries plus
    aggregate meal/bolus statistics. This is the band the diagnostician
    should compare a 1-day sim against — "where does this sim fall in
    *this neighbor's* typical-day distribution?" — instead of comparing
    to a single hand-picked exemplar day.
    """
    out: dict = {"n_days": 0, "metrics": {}, "meals": {}, "boluses": {}}
    days = subject.get("day_summaries") or []
    if not days:
        return out
    out["n_days"] = len(days)

    # Per-metric distribution over this patient's days. With ≥2 days we emit
    # a quantile band; with exactly 1 day we emit a single value record so
    # downstream code never sees a misleading "band" with q5=q50=q95.
    metric_keys = ("cv_pct", "mage_mgdl", "tir_pct", "tbr1_pct", "tar1_pct",
                   "mean_mgdl", "gmi_pct")
    for k in metric_keys:
        vals = [d.get("metrics", {}).get(k) for d in days]
        vals = [float(v) for v in vals if isinstance(v, (int, float))]
        if not vals:
            continue
        arr = np.asarray(vals, dtype=float)
        if arr.size == 1:
            out["metrics"][k] = {"value": float(arr[0]), "n": 1}
        else:
            out["metrics"][k] = {
                "q5":  float(np.quantile(arr, 0.05)),
                "q25": float(np.quantile(arr, 0.25)),
                "q50": float(np.quantile(arr, 0.50)),
                "q75": float(np.quantile(arr, 0.75)),
                "q95": float(np.quantile(arr, 0.95)),
                "n":   int(arr.size),
            }

    # Meal counts per day. Always emit count_per_day so the diagnostician
    # explicitly sees "0 meals/day" when the patient's meal log is empty
    # (real coverage gap in the Shanghai dataset, not a render bug).
    n_meals_per_day = [len(d.get("meals") or []) for d in days]
    arr = np.asarray(n_meals_per_day, dtype=float) if n_meals_per_day else np.zeros(0)
    out["meals"]["count_per_day"] = {
        "q50": float(np.quantile(arr, 0.50)) if arr.size else 0.0,
        "min": int(arr.min()) if arr.size else 0,
        "max": int(arr.max()) if arr.size else 0,
    }
    if arr.size == 0 or arr.max() == 0:
        out["meals"]["log_empty"] = True

    # Modal meal-time clusters: pool every meal hour across days, round
    # to nearest hour, take the most common 3-5 buckets so the report
    # can say "this patient eats around 07:30, 12:30, 18:30".
    all_hours: list[float] = []
    for d in days:
        for m in d.get("meals") or []:
            t = m.get("time")
            if isinstance(t, str) and ":" in t:
                try:
                    hh, mm = t.split(":")
                    all_hours.append(float(hh) + float(mm) / 60.0)
                except ValueError:
                    continue
    if all_hours:
        from collections import Counter
        buckets = Counter(int(round(h)) for h in all_hours)
        top = buckets.most_common(5)
        out["meals"]["top_hours"] = [
            {"hour": h, "count": c} for h, c in top
        ]

    n_boluses_per_day = [len(d.get("boluses") or []) for d in days]
    arr_b = np.asarray(n_boluses_per_day, dtype=float) if n_boluses_per_day else np.zeros(0)
    out["boluses"]["count_per_day"] = {
        "q50": float(np.quantile(arr_b, 0.50)) if arr_b.size else 0.0,
        "min": int(arr_b.min()) if arr_b.size else 0,
        "max": int(arr_b.max()) if arr_b.size else 0,
    }
    if arr_b.size == 0 or arr_b.max() == 0:
        out["boluses"]["log_empty"] = True

    return out


# Feature SDs computed once per process from the loaded subjects array.
@lru_cache(maxsize=1)
def _feature_scales() -> dict[str, float]:
    """Per-feature SD across all T1DM subjects, used to standardize distances.

    The CGM kNN feature set deliberately excludes age and sex — mgipsim's
    physiology equations do not consume either field (the ``age`` /
    ``gender`` attributes that exist in ``HCL0/DataContainer`` are dead
    storage, never read by the ODE solver), so the simulator can't supply
    age/sex-conditional priors that the matcher could exploit. Listing
    them here used to produce silent no-op slots that the comparator
    skipped at runtime; matching now happens on the 3 fields mgipsim
    actually parameterizes.
    """
    priors = _load_cgm_priors() or {}
    subjects = priors.get("subjects", [])
    t1 = [s for s in subjects if s.get("cohort") == "t1dm"]
    keys = ("hba1c_pct_ngsp", "bmi", "weight_kg")
    out: dict[str, float] = {}
    for k in keys:
        vals = [s["features"].get(k) for s in t1 if k in s.get("features", {})]
        vals = [v for v in vals if isinstance(v, (int, float))]
        if vals:
            sd = float(np.std(vals))
            out[k] = sd if sd > 0 else 1.0
    return out


@lru_cache(maxsize=1)
def _ecg_feature_scales() -> dict[str, float]:
    """Per-feature SD across all ECG subjects, used to standardize distances.

    Sex is included as a numeric 0/1 feature; PTB-XL is roughly balanced
    so its SD is ≈0.5, which gives a sex-mismatch contribution of about
    (1.0/0.5)² = 4 to the squared distance — appropriately heavy weight,
    since sex genuinely shifts QT, HR baseline, and QRS amplitude.
    """
    priors = _load_ecg_priors() or {}
    subjects = priors.get("subjects", [])
    keys = ("age_yr", "sex", "bmi", "baseline_hr_bpm")
    out: dict[str, float] = {}
    for k in keys:
        vals = [s["features"].get(k) for s in subjects if k in s.get("features", {})]
        vals = [v for v in vals if isinstance(v, (int, float))]
        if vals:
            sd = float(np.std(vals))
            out[k] = sd if sd > 0 else 1.0
    return out


def _knn_neighbors(
    sim: dict,
    subjects: list[dict],
    *,
    cohort_filter: str | None = "t1dm",
    k: int = 5,
    scales: dict[str, float] | None = None,
    same_class_key: str = "regimen",
) -> list[dict]:
    """Return top-k nearest subjects by standardized feature distance.

    Same-class patients get their distance halved so they're preferred when
    available; missing features on either side are skipped (no penalty).

    Generalized to support both the CGM matcher (cohort_filter="t1dm",
    same_class_key="regimen") and the ECG matcher (cohort_filter=None
    to scan all subjects, same_class_key="scp_superclass").
    """
    if scales is None:
        scales = _feature_scales()
    if cohort_filter is None:
        candidates = list(subjects)
    else:
        candidates = [s for s in subjects if s.get("cohort") == cohort_filter]
    if not candidates or not sim:
        return []
    sim_class = sim.get(same_class_key)
    scored: list[tuple[float, dict]] = []
    for s in candidates:
        feat = s.get("features", {})
        sq = 0.0
        n_used = 0
        for key, sd in scales.items():
            v_sim = sim.get(key)
            v_sub = feat.get(key)
            if not isinstance(v_sim, (int, float)) or not isinstance(v_sub, (int, float)):
                continue
            sq += ((v_sim - v_sub) / sd) ** 2
            n_used += 1
        if n_used == 0:
            continue
        d = (sq / n_used) ** 0.5  # mean-squared, normalized for #features
        sub_class = s.get(same_class_key) or feat.get(same_class_key)
        if sim_class and sub_class == sim_class:
            d *= 0.5  # prefer same-class
        scored.append((d, s))
    scored.sort(key=lambda x: x[0])
    return [{"distance": round(d, 3), "subject": s} for d, s in scored[:k]]


def _select_cgm_cohort(bb: "Blackboard | None", priors: dict) -> str:
    """Pick the most specific Shanghai T1DM cohort matching this run.

    OpenLoop (MDI) → ``t1dm_adult_mdi`` if n≥5; HCL / closed-loop / pump
    → ``t1dm_adult_csii`` if n≥5; otherwise the pooled ``t1dm_adult``.
    """
    cohorts = priors.get("cohorts", {}) or {}
    pooled = "t1dm_adult"
    if bb is None:
        return pooled
    params = (bb.request or {}).get("parameters", {}) or {}
    ctrl = str(params.get("controller_name", "")).strip().lower()
    if not ctrl:
        return pooled
    candidate = pooled
    if "openloop" in ctrl or ctrl in {"mdi", "open_loop"}:
        candidate = "t1dm_adult_mdi"
    elif any(k in ctrl for k in ("hcl", "closedloop", "closed_loop", "csii", "pump")):
        candidate = "t1dm_adult_csii"
    sub = cohorts.get(candidate)
    if sub and sub.get("n", 0) >= 5:
        return candidate
    return pooled


def _select_ecg_cohort(bb: "Blackboard | None", priors: dict) -> str:
    """Pick the most specific PTB-XL cohort matching this run.

    Pulse arrhythmia rhythm → ``adult_sttc``; cardiac dysfunction
    condition → ``adult_cd`` or ``adult_hyp``; otherwise ``adult_norm``
    when explicitly NORMAL_SINUS, falling back to ``adult_pooled`` when
    the chosen sub-cohort has n<20.
    """
    cohorts = priors.get("cohorts", {}) or {}
    pooled = "adult_pooled"
    if bb is None:
        return pooled
    feat = _ecg_features_from_bb(bb) or {}
    sup = feat.get("scp_superclass")
    candidate = pooled
    if sup == "STTC":
        candidate = "adult_sttc"
    elif sup == "CD":
        candidate = "adult_cd"
    elif sup == "HYP":
        candidate = "adult_hyp"
    elif sup == "MI":
        candidate = "adult_mi"
    elif sup == "NORM":
        candidate = "adult_norm"
    sub = cohorts.get(candidate)
    if sub and sub.get("n", 0) >= 20:
        return candidate
    return pooled


# ──────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────


def _binary_stats(arr: np.ndarray, fs: float) -> dict[str, Any]:
    """Duty cycle / events-per-hour / active-duration for a binary trace.

    ``arr`` is assumed to be 0/1 (cast to bool for masking). Rising edges
    count transitions 0 → 1; ``active_durations`` measures runs of 1's.
    Uses the sampling rate to convert sample counts to seconds / hours.
    """
    flat = np.asarray(arr).astype(np.uint8, copy=False).flatten()
    if flat.size == 0:
        return {
            "duty_cycle_pct": 0.0,
            "events_per_hour": 0.0,
            "mean_active_duration_s": 0.0,
            "n_transitions": 0,
        }
    duty_cycle = float(flat.mean())
    duty_cycle_pct = duty_cycle * 100.0

    # rising-edge count (0 → 1)
    diffs = np.diff(flat.astype(np.int16))
    n_rising = int((diffs == 1).sum())
    n_falling = int((diffs == -1).sum())

    # duration measured in seconds (fs == samples/s)
    duration_s = float(len(flat)) / float(fs) if fs > 0 else float(len(flat))
    duration_h = duration_s / 3600.0 if duration_s > 0 else 0.0
    events_per_hour = float(n_rising) / duration_h if duration_h > 0 else 0.0

    # Run-length encode 1-runs for active durations.
    # Pad with zeros so runs at boundaries close properly.
    padded = np.concatenate(([0], flat, [0])).astype(np.int16)
    diff_padded = np.diff(padded)
    starts = np.where(diff_padded == 1)[0]
    ends = np.where(diff_padded == -1)[0]
    active_samples = ends - starts if len(starts) == len(ends) else np.array([], dtype=np.int64)
    if active_samples.size > 0 and fs > 0:
        mean_active_duration_s = float(active_samples.mean()) / float(fs)
    else:
        mean_active_duration_s = 0.0

    return {
        "duty_cycle_pct": duty_cycle_pct,
        "events_per_hour": events_per_hour,
        "mean_active_duration_s": mean_active_duration_s,
        "n_transitions": n_rising + n_falling,
        "n_active_runs": int(active_samples.size),
    }


def _resolve_signal_type(
    bb: "Blackboard | None",
    signal_name: str,
) -> str:
    """Return the authoritative ``signal_type`` for *signal_name*.

    Priority (rev 3 R2):
      1. ``bb.profile.data.signals_summary[signal_name].signal_type``
         (Fact-Sheet — single source of truth once Profiler committed).
      2. ``classify_signal(signal_name)`` channel-name fallback, used when
         no Profile is committed yet (pre-Profiler or unit-test fixtures).
    """
    if bb is not None and bb.profile.data is not None:
        summary = bb.profile.data.signals_summary.get(signal_name)
        if summary is not None:
            return summary.signal_type
    return classify_signal(signal_name)


class InspectSignalTool(Tool):
    """Compute statistical, spectral, and signal-quality features."""

    name = "inspect_signal"
    description = "Analyze a loaded signal: statistics, frequency content, stationarity, morphology, signal quality"

    def __init__(
        self,
        data_store: dict[str, Any],
        *,
        bb: "Blackboard | None" = None,
    ) -> None:
        self._store = data_store
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string", "description": "Name of the signal channel to analyze"},
                "analysis_type": {
                    "type": "string",
                    "enum": ["statistics", "frequency", "stationarity", "morphology", "quality", "all"],
                    "description": "Type of analysis to perform (default: all). Ignored for binary ambient signals — they use a fixed duty-cycle/transition/active-duration branch.",
                },
            },
            "required": ["signal_name"],
        }

    async def execute(self, signal_name: str, analysis_type: str = "all", **_: Any) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            available = ", ".join(sorted(signals.keys()))
            return f"Error: Signal '{signal_name}' not found. Available: {available}"

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray):
            return f"Error: Signal '{signal_name}' is not a numeric array."
        if arr.size == 0:
            return f"Error: Signal '{signal_name}' is empty."

        if arr.ndim > 1:
            return (f"Error: Signal '{signal_name}' has shape {arr.shape}. "
                    f"Analysis requires 1D array. Please load individual channels.")

        fs = self._get_sampling_rate()

        # Rev 3 R2: resolve signal_type from the Blackboard (Fact-Sheet auth source),
        # NOT from arr.dtype or np.unique heuristics.
        signal_type = _resolve_signal_type(self._bb, signal_name)

        # Binary ambient-sensor branch — fixed duty-cycle / events / durations
        if signal_type in BINARY_SIGNAL_TYPES:
            return self._inspect_binary(signal_name, arr, fs, signal_type)

        # Continuous branch (default — same as legacy behaviour)
        results = [
            f"Analysis of '{signal_name}' "
            f"(n={len(arr)}, fs={fs:.1f} Hz, signal_type={signal_type}):"
        ]
        analyses = {
            "statistics": self._statistics,
            "frequency": self._frequency,
            "stationarity": self._stationarity,
            "morphology": self._morphology,
            "quality": self._quality,
        }

        if analysis_type == "all":
            for name, func in analyses.items():
                results.append(f"\n## {name.title()}")
                results.append(func(arr, fs))
        elif analysis_type in analyses:
            results.append(analyses[analysis_type](arr, fs))
        else:
            return f"Error: Unknown analysis type '{analysis_type}'"

        return "\n".join(results)

    @staticmethod
    def _inspect_binary(
        signal_name: str,
        arr: np.ndarray,
        fs: float,
        signal_type: str,
    ) -> str:
        """Fixed binary-trace analysis: duty cycle, events, active durations."""
        stats = _binary_stats(arr, fs)
        duration_s = float(len(arr)) / float(fs) if fs > 0 else float(len(arr))
        lines = [
            f"Binary signal analysis of '{signal_name}' "
            f"(n={len(arr)}, fs={fs:.1f} Hz, signal_type={signal_type}):",
            f"  Duration: {duration_s:.2f} s",
            f"  Duty cycle: {stats['duty_cycle_pct']:.2f}%",
            f"  Events per hour: {stats['events_per_hour']:.2f}",
            f"  Mean active duration: {stats['mean_active_duration_s']:.2f} s",
            f"  Total transitions (rising+falling): {stats['n_transitions']}",
            f"  Distinct active runs: {stats['n_active_runs']}",
        ]
        return "\n".join(lines)

    def _get_sampling_rate(self) -> float:
        meta = self._store.get("metadata", {})
        fs = meta.get("sampling_rate", 0)
        if fs:
            return float(fs)
        # Try to infer from time array (now stored independently)
        time = self._store.get("time")
        if time is not None and isinstance(time, np.ndarray) and len(time) > 1:
            dt = np.median(np.diff(time))
            return 1.0 / dt if dt > 0 else 1.0
        return 1.0

    @staticmethod
    def _statistics(arr: np.ndarray, fs: float) -> str:
        from scipy import stats as sp_stats
        lines = []
        lines.append(f"  Mean: {arr.mean():.6f}")
        lines.append(f"  Std: {arr.std():.6f}")
        lines.append(f"  Min: {arr.min():.6f}")
        lines.append(f"  Max: {arr.max():.6f}")
        lines.append(f"  Range: {arr.max() - arr.min():.6f}")
        lines.append(f"  Skewness: {sp_stats.skew(arr):.4f}")
        lines.append(f"  Kurtosis: {sp_stats.kurtosis(arr):.4f}")
        pcts = np.percentile(arr, [1, 5, 25, 50, 75, 95, 99])
        lines.append(f"  Percentiles (1,5,25,50,75,95,99): {[f'{p:.4f}' for p in pcts]}")
        lines.append(f"  CV%: {(arr.std() / abs(arr.mean()) * 100):.2f}%" if abs(arr.mean()) > 1e-10 else "  CV%: N/A")
        if fs > 1:
            lines.append(f"  Duration: {len(arr) / fs:.2f} s")
        return "\n".join(lines)

    @staticmethod
    def _frequency(arr: np.ndarray, fs: float) -> str:
        from scipy import signal as sp_signal
        lines = []

        # PSD via Welch
        nperseg = min(len(arr), int(fs * 4)) if fs > 1 else min(len(arr), 256)
        if nperseg < 4:
            return "  Insufficient data for frequency analysis."
        freqs, psd = sp_signal.welch(arr, fs=fs, nperseg=nperseg)

        # Dominant frequencies
        peak_indices = np.argsort(psd)[-5:][::-1]
        lines.append("  Dominant frequencies (Hz):")
        for idx in peak_indices:
            if idx < len(freqs):
                lines.append(f"    {freqs[idx]:.3f} Hz — PSD: {psd[idx]:.4e}")

        # Bandwidth (3dB)
        max_psd = psd.max()
        above_3db = freqs[psd >= max_psd / 2]
        if len(above_3db) > 0:
            lines.append(f"  3dB bandwidth: {above_3db[0]:.2f} - {above_3db[-1]:.2f} Hz")

        # Median frequency (MDF)
        cumulative = np.cumsum(psd)
        total_power = cumulative[-1]
        if total_power > 0:
            mdf_idx = np.searchsorted(cumulative, total_power / 2)
            mdf = freqs[min(mdf_idx, len(freqs) - 1)]
            lines.append(f"  Median frequency (MDF): {mdf:.3f} Hz")

            # Mean power frequency (MPF)
            mpf = np.sum(freqs * psd) / total_power
            lines.append(f"  Mean power frequency (MPF): {mpf:.3f} Hz")

            # Total power
            lines.append(f"  Total power: {total_power:.4e}")

        return "\n".join(lines)

    @staticmethod
    def _stationarity(arr: np.ndarray, fs: float) -> str:
        lines = []

        # Windowed mean/variance
        n_windows = min(10, max(2, len(arr) // 100))
        window_size = len(arr) // n_windows
        means = []
        variances = []
        for i in range(n_windows):
            chunk = arr[i * window_size:(i + 1) * window_size]
            means.append(chunk.mean())
            variances.append(chunk.var())

        lines.append(f"  Windowed analysis ({n_windows} windows of {window_size} samples):")
        lines.append(f"    Mean trend: {[f'{m:.4f}' for m in means]}")
        lines.append(f"    Var trend: {[f'{v:.4f}' for v in variances]}")
        lines.append(f"    Mean drift (max-min): {max(means) - min(means):.6f}")
        lines.append(f"    Var ratio (max/min): {max(variances) / min(variances):.4f}" if min(variances) > 1e-12 else "    Var ratio: N/A")

        # ADF test
        try:
            from statsmodels.tsa.stattools import adfuller
            # Use at most 10000 samples for speed
            test_arr = arr[:10000] if len(arr) > 10000 else arr
            result = adfuller(test_arr, maxlag=min(20, len(test_arr) // 4))
            lines.append(f"  ADF test statistic: {result[0]:.4f}")
            lines.append(f"  ADF p-value: {result[1]:.6f}")
            lines.append(f"  Stationary (p < 0.05): {'Yes' if result[1] < 0.05 else 'No'}")
        except ImportError:
            lines.append("  ADF test: statsmodels not available")
        except Exception as e:
            lines.append(f"  ADF test: {e}")

        return "\n".join(lines)

    @staticmethod
    def _morphology(arr: np.ndarray, fs: float) -> str:
        from scipy import signal as sp_signal
        lines = []

        # Peak detection
        height = arr.mean() + 0.5 * arr.std()
        distance = max(1, int(fs * 0.3)) if fs > 1 else 1
        peaks, properties = sp_signal.find_peaks(arr, height=height, distance=distance)

        lines.append(f"  Peaks detected: {len(peaks)}")
        if len(peaks) > 1:
            intervals = np.diff(peaks) / fs if fs > 1 else np.diff(peaks).astype(float)
            lines.append(f"  Mean peak interval: {intervals.mean():.4f} s")
            lines.append(f"  Peak interval std: {intervals.std():.4f} s")
            lines.append(f"  Peak interval CV%: {intervals.std() / intervals.mean() * 100:.2f}%")
            if fs > 1:
                rate = 60.0 / intervals.mean()
                lines.append(f"  Estimated rate: {rate:.1f} /min")

        # Peak amplitudes
        if len(peaks) > 0:
            peak_amps = arr[peaks]
            lines.append(f"  Peak amplitude mean: {peak_amps.mean():.4f}")
            lines.append(f"  Peak amplitude std: {peak_amps.std():.4f}")

        # Auto-correlation for periodicity
        if len(arr) > 10:
            autocorr = np.correlate(arr - arr.mean(), arr - arr.mean(), mode="full")
            autocorr = autocorr[len(autocorr) // 2:]
            autocorr /= autocorr[0] if autocorr[0] != 0 else 1
            # Find first significant peak after zero lag
            ac_peaks, _ = sp_signal.find_peaks(autocorr, height=0.3, distance=max(1, int(fs * 0.2)))
            if len(ac_peaks) > 0:
                period_samples = ac_peaks[0]
                period_s = period_samples / fs if fs > 1 else period_samples
                lines.append(f"  Autocorrelation period: {period_s:.4f} s ({period_samples} samples)")

        return "\n".join(lines)

    @staticmethod
    def _quality(arr: np.ndarray, fs: float) -> str:
        from scipy import stats as sp_stats
        lines = []

        # SQI metrics (Li et al. 2022)
        kurt = sp_stats.kurtosis(arr)
        skew = sp_stats.skew(arr)
        lines.append(f"  SQI_kur (kurtosis): {kurt:.4f} (threshold > 5 for noise-free)")
        lines.append(f"  SQI_skew (skewness): {skew:.4f} (acceptable: -0.8 to 0.8)")

        # Higher-order statistics SQI
        sqi_hos = abs(skew) * kurt / 5 if kurt != 0 else 0
        lines.append(f"  SQI_hos: {sqi_hos:.4f}")

        # SNR estimate (signal variance / noise variance via high-pass residual)
        if fs > 1 and len(arr) > 20:
            try:
                from scipy.signal import butter, filtfilt
                # Estimate noise as high-frequency component
                cutoff = min(fs / 4, 50)
                b, a = butter(4, cutoff / (fs / 2), btype="high")
                noise = filtfilt(b, a, arr)
                signal_var = arr.var()
                noise_var = noise.var()
                if noise_var > 1e-15:
                    snr_db = 10 * np.log10(signal_var / noise_var)
                    lines.append(f"  SQI_snr: {snr_db:.2f} dB (acceptable > 10 dB)")
                else:
                    lines.append("  SQI_snr: Very high (negligible noise)")
            except Exception:
                lines.append("  SQI_snr: Could not estimate")

        # Power ratio for ECG-like signals (5-15 Hz / 0-45 Hz)
        if fs >= 90:
            try:
                from scipy.signal import welch
                freqs, psd = welch(arr, fs=fs, nperseg=min(len(arr), int(fs * 4)))
                band_5_15 = psd[(freqs >= 5) & (freqs <= 15)].sum()
                band_0_45 = psd[(freqs >= 0) & (freqs <= 45)].sum()
                if band_0_45 > 0:
                    sqi_p = band_5_15 / band_0_45
                    lines.append(f"  SQI_p (QRS power ratio 5-15Hz/0-45Hz): {sqi_p:.4f} (ECG range: 0.5-0.8)")
            except Exception:
                pass

        # Missing data
        nan_count = np.isnan(arr).sum()
        if nan_count > 0:
            lines.append(f"  Missing values (NaN): {nan_count} ({nan_count / len(arr) * 100:.2f}%)")
        else:
            lines.append("  Missing values: None")

        return "\n".join(lines)


class CompareReferenceTool(Tool):
    """Compare simulated signal against real-world reference ranges.

    Rev 3 R2: ``signal_type`` is NOT an LLM-visible parameter. It is resolved
    from ``bb.profile.data.signals_summary[signal_name].signal_type`` — the
    Fact-Sheet authoritative source. Falls back to channel-name lookup via
    ``classify_signal()`` when no Profile is committed (pre-Profiler runs
    or unit-test fixtures).
    """

    name = "compare_reference"
    description = "Compare a simulated signal against real-world reference ranges and distributions"

    def __init__(
        self,
        data_store: dict[str, Any],
        *,
        bb: "Blackboard | None" = None,
    ) -> None:
        self._store = data_store
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string", "description": "Name of the signal to compare"},
                "reference_source": {
                    "type": "string",
                    "description": "Optional: path to real-world reference data file for direct comparison",
                },
            },
            "required": ["signal_name"],
        }

    async def execute(
        self,
        signal_name: str,
        reference_source: str | None = None,
        **_: Any,
    ) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            available = ", ".join(sorted(signals.keys()))
            return f"Error: Signal '{signal_name}' not found. Available: {available}"

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray) or arr.size == 0:
            return f"Error: Signal '{signal_name}' is not a valid numeric array."

        if arr.ndim > 1:
            arr = arr.flatten()

        # Authoritative signal_type — Blackboard first, classify_signal() fallback.
        signal_type = _resolve_signal_type(self._bb, signal_name)

        # Binary ambient signals → fixed binary comparison branch.
        if signal_type in BINARY_SIGNAL_TYPES:
            return self._compare_binary(signal_name, arr, signal_type)

        # Unknown signal_type → graceful sanity-check, no reference table.
        if signal_type not in CONTINUOUS_SIGNAL_TYPES:
            return (
                f"Reference comparison for '{signal_name}' "
                f"(type: {signal_type}): no reference available for "
                f"signal_type='{signal_type}'; sanity-check only.\n"
                f"  n={len(arr)}, mean={float(arr.mean()):.4f}, "
                f"sd={float(arr.std()):.4f}, min={float(arr.min()):.4f}, "
                f"max={float(arr.max()):.4f}"
            )

        # Auto-detect SpO2 in fraction (0-1) format and convert to percentage
        if signal_type == "spo2" and arr.max() <= 1.0:
            arr = arr * 100
            results = [
                f"Reference comparison for '{signal_name}' "
                f"(type: {signal_type}, auto-converted from fraction to %):"
            ]
        else:
            results = [
                f"Reference comparison for '{signal_name}' (type: {signal_type}):"
            ]

        # Compare against built-in reference ranges. ECG is excluded here
        # because every entry in REFERENCE_RANGES["ecg"] is a waveform-
        # derived metric (QRS duration, QT interval, R/T amplitudes, system
        # noise) — comparing those against the signal_mean of the raw mV
        # trace produces meaningless OUT-OF-RANGE flags. ECG emits its own
        # built-in range comparison from inside `_analyze_ecg` using the
        # actual computed metrics.
        ref = REFERENCE_RANGES.get(signal_type, {})
        if ref and signal_type != "ecg":
            results.append(f"\n## Built-in Reference Ranges ({signal_type})")
            results.extend(self._compare_ranges(arr, ref, signal_type))
        elif not ref:
            results.append(
                f"\n  Warning: No built-in references for signal type '{signal_type}'"
            )

        # Signal-type specific analysis
        fs = self._get_sampling_rate()
        results.extend(self._domain_analysis(arr, signal_type, fs, signal_name=signal_name))

        # Direct comparison with reference file
        if reference_source:
            results.append("\n## Direct Reference Comparison")
            results.extend(self._compare_with_reference(arr, reference_source))

        return "\n".join(results)

    def _compare_binary(self, signal_name: str, arr: np.ndarray, signal_type: str) -> str:
        """Compare a resampled binary ambient-sensor trace against the binary table."""
        fs = self._get_sampling_rate()
        stats = _binary_stats(arr, fs)
        ref = REFERENCE_RANGES_BINARY.get(signal_type, {})
        lines = [
            f"Reference comparison for '{signal_name}' (type: {signal_type}, binary):",
            f"  Duty cycle: {stats['duty_cycle_pct']:.2f}%",
            f"  Events per hour: {stats['events_per_hour']:.2f}",
            f"  Mean active duration: {stats['mean_active_duration_s']:.2f} s",
        ]
        if not ref:
            lines.append(
                f"  Warning: No binary reference ranges for signal_type='{signal_type}'."
            )
            return "\n".join(lines)

        lines.append(f"\n## Built-in Binary Reference Ranges ({signal_type})")
        # Key → value in our computed stats
        key_map = {
            "duty_cycle_pct": stats["duty_cycle_pct"],
            "events_per_hour": stats["events_per_hour"],
            "mean_active_duration_s": stats["mean_active_duration_s"],
            "min_active_duration_s": stats["mean_active_duration_s"],  # proxy
            "mean_on_duration_s": stats["mean_active_duration_s"],     # proxy
        }
        for metric, spec in ref.items():
            observed = key_map.get(metric)
            parts = [f"  {metric}:"]
            if observed is not None:
                parts.append(f"observed={observed:.2f}")
            if "range" in spec and isinstance(spec["range"], tuple):
                lo, hi = spec["range"]
                if observed is not None:
                    in_range = lo <= observed <= hi
                    parts.append(f"expected=({lo}, {hi})")
                    parts.append("OK" if in_range else "OUT OF RANGE")
                else:
                    parts.append(f"expected=({lo}, {hi})")
            if "max" in spec:
                parts.append(f"max_allowed={spec['max']}")
            if "min" in spec:
                parts.append(f"min_allowed={spec['min']}")
            if "source" in spec:
                parts.append(f"[{spec['source']}]")
            lines.append(" | ".join(parts))

        return "\n".join(lines)

    def _get_sampling_rate(self) -> float:
        meta = self._store.get("metadata", {})
        fs = meta.get("sampling_rate", 0)
        if fs:
            return float(fs)
        time = self._store.get("time")
        if time is not None and isinstance(time, np.ndarray) and len(time) > 1:
            dt = np.median(np.diff(time))
            return 1.0 / dt if dt > 0 else 1.0
        return 1.0

    @staticmethod
    def _compare_ranges(arr: np.ndarray, ref: dict[str, Any], signal_type: str) -> list[str]:
        lines = []
        signal_mean = arr.mean()
        signal_std = arr.std()

        for metric_name, spec in ref.items():
            line_parts = [f"  {metric_name}:"]

            if "normal" in spec and isinstance(spec["normal"], tuple):
                lo, hi = spec["normal"]
                in_range = lo <= signal_mean <= hi
                line_parts.append(f"signal mean={signal_mean:.4f}, range=({lo}, {hi})")
                line_parts.append("OK" if in_range else "OUT OF RANGE")

            if "mean" in spec and "std" in spec:
                ref_mean = spec["mean"]
                ref_std = spec["std"]
                z = abs(signal_mean - ref_mean) / ref_std if ref_std > 0 else 0
                line_parts.append(f"signal={signal_mean:.4f}, ref={ref_mean}+/-{ref_std}")
                line_parts.append(f"z-score={z:.2f}")

            if "max" in spec:
                line_parts.append(f"max_allowed={spec['max']}")

            if "range" in spec and isinstance(spec["range"], tuple):
                lo, hi = spec["range"]
                line_parts.append(f"expected_range=({lo}, {hi})")

            if "source" in spec:
                line_parts.append(f"[{spec['source']}]")

            lines.append(" | ".join(line_parts))

        return lines

    def _domain_analysis(self, arr: np.ndarray, signal_type: str, fs: float,
                          *, signal_name: str = "") -> list[str]:
        """Signal-type specific realism checks."""
        lines = [f"\n## Domain-Specific Analysis ({signal_type})"]

        if signal_type == "cgm":
            lines.extend(self._analyze_cgm(arr))
        elif signal_type == "heart_rate":
            lines.extend(self._analyze_hr(arr, fs))
            lines.extend(self._vitals_priors_block("heart_rate", signal_name, arr, fs))
            # Cross-channel coupling rules (HR:RR, HR consistency, SpO2-HR
            # compensation) anchored on the heart_rate channel — emits both
            # literature gates and the neighbor-band test against the same
            # 5 VitalDB cases used by the per-channel kNN.
            lines.extend(self._inter_channel_coupled(arr, fs))
        elif signal_type == "ecg":
            lines.extend(self._analyze_ecg(arr, fs))
        elif signal_type == "emg":
            lines.extend(self._analyze_emg(arr, fs))
        elif signal_type == "blood_pressure":
            lines.extend(self._analyze_bp(arr))
            lines.extend(self._vitals_priors_block("blood_pressure", signal_name, arr, fs))
        elif signal_type == "spo2":
            lines.extend(self._analyze_spo2(arr))
            lines.extend(self._vitals_priors_block("spo2", signal_name, arr, fs))
        elif signal_type == "respiration":
            lines.extend(self._analyze_resp(arr, fs))
            lines.extend(self._vitals_priors_block("respiration", signal_name, arr, fs))
        elif signal_type == "temperature":
            lines.extend(self._analyze_temp(arr, fs))
            lines.extend(self._vitals_priors_block("temperature", signal_name, arr, fs))

        return lines

    def _vitals_priors_block(self, signal_type: str, signal_name: str,
                              arr: np.ndarray, fs: float) -> list[str]:
        """Surface VitalDB cohort + neighbor band for a non-ECG continuous channel.

        Returns ``[]`` if vitals priors not loaded. Mirrors the structure of
        the ECG priors block in ``_analyze_ecg``: cohort band → k-NN
        neighbor band → match-quality warning.
        """
        priors = _load_vitals_priors()
        if not priors:
            return []

        # Pick which channel-key in the priors maps to this (signal_type, signal_name)
        if signal_type == "blood_pressure":
            sn = (signal_name or "").lower()
            channel_key = "dbp" if "diastolic" in sn else "sbp"
        elif signal_type == "respiration":
            channel_key = "respiration"  # priors store rr_mean_bpm metrics under "respiration"
        elif signal_type == "tidal_volume":
            channel_key = "tidal_volume"
        else:
            channel_key = signal_type

        # Compute synthetic metrics
        try:
            from agents.post_processor.skills.vitals_realism.metrics import (
                compute_hr_metrics, compute_bp_metrics, compute_spo2_metrics,
                compute_rr_metrics, compute_tv_metrics, compute_temp_metrics,
                METRIC_LABELS,
            )
        except ImportError:
            return []
        if signal_type == "heart_rate":
            measured = compute_hr_metrics(arr, fs)
            label_key = "heart_rate"
        elif signal_type == "blood_pressure":
            measured = compute_bp_metrics(arr, fs, label=channel_key)
            label_key = f"blood_pressure_{channel_key}"
        elif signal_type == "spo2":
            measured = compute_spo2_metrics(arr, fs)
            label_key = "spo2"
        elif signal_type == "respiration":
            measured = compute_rr_metrics(arr, fs)
            label_key = "respiration"
        elif signal_type == "tidal_volume":
            measured = compute_tv_metrics(arr, fs)
            label_key = "tidal_volume"
        elif signal_type == "temperature":
            measured = compute_temp_metrics(arr, fs)
            label_key = "temperature"
        else:
            return []
        if not measured:
            return []

        labels = METRIC_LABELS.get(label_key, [])
        cohort_key = _select_vitals_cohort(self._bb, priors)
        cohort = (priors.get("cohorts") or {}).get(cohort_key) or {}
        cohort_metrics = (cohort.get("metrics") or {}).get(channel_key, {})

        out: list[str] = []
        if cohort_metrics:
            out.append(
                f"\n  Empirical priors — VitalDB cohort '{cohort_key}' "
                f"(n={cohort.get('n')}):"
            )
            for k, lbl in labels:
                q = cohort_metrics.get(k)
                if not q:
                    continue
                v = measured.get(k)
                if v is not None and np.isfinite(v):
                    in_band = q["q5"] <= v <= q["q95"]
                    flag = "in-band" if in_band else "OUT-OF-BAND"
                    out.append(
                        f"    {lbl}: measured={v:.2f}  "
                        f"cohort [q5={q['q5']:.2f}, q50={q['q50']:.2f}, "
                        f"q95={q['q95']:.2f}] (n={q['n']}) → {flag}"
                    )
                else:
                    out.append(
                        f"    {lbl}: cohort [q5={q['q5']:.2f}, "
                        f"q50={q['q50']:.2f}, q95={q['q95']:.2f}] (n={q['n']})"
                    )

        # k-NN neighbor band
        sim = _vitals_features_from_bb(self._bb)
        subjects = priors.get("subjects") or []
        if sim and subjects:
            neighbors = _knn_neighbors(
                sim, subjects,
                cohort_filter=None, k=5,
                scales=_vitals_feature_scales(),
                same_class_key="department",  # surgical-department same-class hint
            )
            if neighbors:
                feat_str = ", ".join(
                    f"{k}={v}" for k, v in sim.items()
                    if isinstance(v, (int, float, str))
                )
                out.append(
                    f"\n  Phenotype-matched neighbors (k={len(neighbors)}, "
                    f"sim features: {feat_str}):"
                )
                nbrs_str = ", ".join(
                    f"{n['subject']['id']}(d={n['distance']})"
                    for n in neighbors
                )
                out.append(f"    Selected: {nbrs_str}")

                for k, lbl in labels:
                    vals = [
                        n["subject"].get("metrics", {}).get(k)
                        for n in neighbors
                        if isinstance(n["subject"].get("metrics", {}).get(k),
                                       (int, float))
                    ]
                    if len(vals) < 3:
                        continue
                    v_lo, v_med, v_hi = (
                        float(np.quantile(vals, 0.05)),
                        float(np.quantile(vals, 0.50)),
                        float(np.quantile(vals, 0.95)),
                    )
                    v = measured.get(k)
                    if v is not None and np.isfinite(v):
                        in_band = v_lo <= v <= v_hi
                        flag = "in-band" if in_band else "OUT-OF-BAND"
                        out.append(
                            f"    {lbl}: measured={v:.2f}  "
                            f"neighbor [q5={v_lo:.2f}, q50={v_med:.2f}, "
                            f"q95={v_hi:.2f}] (n={len(vals)}) → {flag}"
                        )

                median_d = float(np.median([n["distance"] for n in neighbors]))
                if median_d > 1.0:
                    out.append(
                        f"    Match quality: poor (median distance "
                        f"{median_d:.2f}). Treat neighbor band with caution."
                    )
        return out

    def _inter_channel_coupled(self, hr_arr: np.ndarray, fs: float) -> list[str]:
        """Cross-channel coupling checks against the same 5 VitalDB neighbors
        the per-channel kNN already selected. Anchored on the heart_rate
        channel — emitted once per run (from ``_analyze_hr``'s dispatch)
        rather than per channel.

        Three rules, each comparing the sim against BOTH a wide literature
        gate (sanity) AND the 5-neighbor empirical band (cohort coherence):

          1. HR:RR ratio. Literature: Loveridge 1984 (3–6:1). Neighbor:
             empirical q5/q95 of ``hr_mean_bpm / rr_mean_bpm`` across the
             5 selected VitalDB cases.

          2. HR-consistency between vitals_HR and ECG-derived HR.
             Literature: ≤ 5 bpm tolerance (same patient, two estimators).
             Neighbor: empirical q95 of ``|hr_mean_bpm - hr_bpm|`` across
             the 5 cases (where hr_mean_bpm is the vitals-track mean and
             hr_bpm is the ECG-derived rate, both stored at build time).

          3. SpO2-HR compensation. Sustained desat (< 88%) should drive
             tachycardia. Literature-only because VitalDB doesn't store
             per-case desat-episode HR-max pairs; would need a different
             prior shape to be neighbor-coupled.
        """
        out: list[str] = []
        signals = self._store.get("signals") or {}
        finite_hr = hr_arr[np.isfinite(hr_arr)]
        if finite_hr.size == 0:
            return []
        hr_mean = float(finite_hr.mean())
        if hr_mean <= 0:
            return []

        # Locate sibling channels by signal_type
        rr_arr = None
        ecg_arr = None
        spo2_arr = None
        for name, sig in signals.items():
            if not isinstance(sig, np.ndarray) or sig.size == 0:
                continue
            t = _resolve_signal_type(self._bb, name)
            if t == "respiration" and rr_arr is None:
                rr_arr = sig
            elif t == "ecg" and ecg_arr is None:
                ecg_arr = sig
            elif t == "spo2" and spo2_arr is None:
                spo2_arr = sig

        if rr_arr is None and ecg_arr is None and spo2_arr is None:
            return []

        # Pull the same kNN neighbors the rest of the run uses
        priors = _load_vitals_priors()
        neighbors: list[dict] = []
        if priors:
            sim = _vitals_features_from_bb(self._bb)
            subjects = priors.get("subjects") or []
            if sim and subjects:
                neighbors = _knn_neighbors(
                    sim, subjects, cohort_filter=None, k=5,
                    scales=_vitals_feature_scales(),
                    same_class_key="department",
                )

        nbrs_id_str = ", ".join(str(n["subject"]["id"]) for n in neighbors)
        out.append(
            f"\n  Inter-channel coupling "
            f"(vs same {len(neighbors)} VitalDB neighbors"
            f"{': ' + nbrs_id_str if nbrs_id_str else ''}):"
        )

        # ── Rule 1: HR:RR ratio ─────────────────────────────────────────
        if rr_arr is not None:
            finite_rr = rr_arr[np.isfinite(rr_arr)]
            if finite_rr.size:
                rr_mean = float(finite_rr.mean())
                if rr_mean > 0:
                    sim_ratio = hr_mean / rr_mean
                    lit_ok = 3.0 <= sim_ratio <= 6.0
                    out.append(
                        f"  HR:RR ratio: {sim_ratio:.1f}:1  "
                        f"(HR={hr_mean:.1f} / RR={rr_mean:.1f})"
                    )
                    out.append(
                        f"    literature [3.0, 6.0] (Loveridge 1984) → "
                        f"{'OK' if lit_ok else 'OUT-OF-RANGE'}"
                    )
                    ratios: list[float] = []
                    for n in neighbors:
                        m = n["subject"].get("metrics", {})
                        h, r = m.get("hr_mean_bpm"), m.get("rr_mean_bpm")
                        if (isinstance(h, (int, float))
                            and isinstance(r, (int, float)) and r > 0):
                            ratios.append(h / r)
                    if len(ratios) >= 3:
                        q5, q50, q95 = (
                            float(np.quantile(ratios, 0.05)),
                            float(np.quantile(ratios, 0.50)),
                            float(np.quantile(ratios, 0.95)),
                        )
                        in_nbr = q5 <= sim_ratio <= q95
                        out.append(
                            f"    neighbors  [{q5:.1f}, {q50:.1f}, {q95:.1f}] "
                            f"(n={len(ratios)}) → "
                            f"{'in-band' if in_nbr else 'OUT-OF-BAND'}"
                        )

        # ── Rule 2: HR consistency (vitals_HR vs ECG_HR) ────────────────
        if ecg_arr is not None:
            ecg_hr: float | None = None
            try:
                from agents.post_processor.skills.ecg_realism.metrics import (
                    compute_ecg_metrics,
                )
                ecg_metrics = compute_ecg_metrics(ecg_arr, fs)
                ecg_hr = ecg_metrics.get("hr_bpm")
            except Exception:
                ecg_hr = None
            if isinstance(ecg_hr, (int, float)) and ecg_hr > 0:
                sim_delta = abs(ecg_hr - hr_mean)
                lit_ok = sim_delta <= 5.0
                out.append(
                    f"  HR consistency: vitals_HR={hr_mean:.1f} bpm vs "
                    f"ECG_HR={ecg_hr:.1f} bpm  (Δ={sim_delta:.1f})"
                )
                out.append(
                    f"    literature ≤5 bpm → "
                    f"{'OK' if lit_ok else 'INCONSISTENT'}"
                )
                deltas: list[float] = []
                for n in neighbors:
                    m = n["subject"].get("metrics", {})
                    h, e = m.get("hr_mean_bpm"), m.get("hr_bpm")
                    if (isinstance(h, (int, float))
                        and isinstance(e, (int, float))):
                        deltas.append(abs(h - e))
                if len(deltas) >= 3:
                    q95 = float(np.quantile(deltas, 0.95))
                    in_nbr = sim_delta <= q95
                    out.append(
                        f"    neighbors  |Δ| q95={q95:.1f}  "
                        f"(n={len(deltas)}) → "
                        f"{'in-band' if in_nbr else 'OUT-OF-BAND'}"
                    )

        # ── Rule 3: SpO2-HR compensation (literature-only) ──────────────
        if spo2_arr is not None:
            finite_spo2 = spo2_arr[np.isfinite(spo2_arr)]
            if finite_spo2.size:
                if float(finite_spo2.max()) <= 1.0:
                    finite_spo2 = finite_spo2 * 100.0
                spo2_min = float(finite_spo2.min())
                hr_max = float(finite_hr.max())
                if spo2_min < 88.0:
                    if hr_max < 90.0:
                        out.append(
                            f"  SpO2-HR compensation: SpO2 min {spo2_min:.0f}% "
                            f"< 88% but HR max {hr_max:.1f} bpm < 90"
                        )
                        out.append(
                            "    literature: severe desat should drive "
                            "tachycardia → MISSING"
                        )
                    else:
                        out.append(
                            f"  SpO2-HR compensation: SpO2 min {spo2_min:.0f}% "
                            f"< 88%, HR max {hr_max:.1f} bpm — tachycardia "
                            f"present → OK"
                        )
                else:
                    out.append(
                        f"  SpO2-HR compensation: SpO2 min {spo2_min:.1f}% "
                        f"> 88% → skipped (no sustained desat)"
                    )

        return out

    def _analyze_cgm(self, arr: np.ndarray) -> list[str]:
        lines = []
        # Real CGM traces have ~10% missing-data dropouts (Aberer et al. 2024,
        # Libre H median). All clinical metrics are computed over the FINITE
        # samples — using NaN-naive numpy ops here would zero out CV/mean/GMI
        # whenever the dropout pass had run, producing false "destroyed
        # signal" verdicts at the validator.
        finite_mask = np.isfinite(arr)
        arr_finite = arr[finite_mask]
        n_finite = arr_finite.size

        if n_finite == 0:
            lines.append("  Signal is entirely NaN — cannot compute CGM metrics.")
            return lines

        tir = float(np.mean((arr_finite >= 70) & (arr_finite <= 180)) * 100)
        tbr1 = float(np.mean(arr_finite < 70) * 100)
        tbr2 = float(np.mean(arr_finite < 54) * 100)
        tar1 = float(np.mean(arr_finite > 180) * 100)
        tar2 = float(np.mean(arr_finite > 250) * 100)
        mean_g = float(np.mean(arr_finite))
        sd_g = float(np.std(arr_finite))
        # CV is undefined when mean is zero; return NaN so downstream
        # comparators don't read "0%" as "no variability" by mistake.
        cv = (sd_g / mean_g * 100) if mean_g > 0 else float("nan")
        gmi = 3.31 + 0.02392 * mean_g

        lines.append(f"  TIR (70-180 mg/dL): {tir:.1f}% (ADA target >70%)")
        lines.append(f"  TBR Level 1 (<70): {tbr1:.1f}% (ADA target <4%)")
        lines.append(f"  TBR Level 2 (<54): {tbr2:.1f}% (ADA target <1%; severe hypo)")
        lines.append(f"  TAR Level 1 (>180): {tar1:.1f}% (ADA target <25%)")
        lines.append(f"  TAR Level 2 (>250): {tar2:.1f}% (ADA target <5%; severe hyper)")
        lines.append(f"  CV%: {cv:.1f}% (ADA target <=36%, preferred <33%)")
        lines.append(f"  GMI: {gmi:.2f}%")
        lines.append(f"  Mean glucose: {mean_g:.1f} mg/dL")

        # MAGE — Service/Yu prominence-based; see skills/cgm_realism/metrics.py.
        # Same algorithm as build_priors so measured MAGE is directly comparable
        # to the neighbor/cohort bands emitted below.
        mage_val = cgm_mage(arr_finite)
        if np.isfinite(mage_val):
            # Shanghai T1DM patient-day quantiles for context (q25=46, q50=99,
            # q75=149); avoid "normal ~30-40" which is the non-diabetic ref.
            lines.append(
                f"  MAGE estimate: {mage_val:.1f} mg/dL "
                f"(Shanghai T1DM q25-q75: 46-149)"
            )

        # Check for quantization (integer values), computed on finite samples only.
        is_integer = n_finite > 0 and np.all(arr_finite == arr_finite.astype(int))
        lines.append(f"  Quantized to integers: {'Yes' if is_integer else 'No'} (real CGMs output integers)")

        # Missing data — divide by total length (including NaN) so this is the
        # raw dropout rate against the sampling grid. Reported for visibility
        # only; no modifier tool injects dropouts on synthesized traces (the
        # legacy add_signal_dropout was removed because it propagated NaN
        # through downstream transforms and made the simulated traces less
        # useful for ML training than they were without it).
        nan_pct = float((arr.size - n_finite) / arr.size * 100) if arr.size > 0 else 0.0
        lines.append(f"  Missing data: {nan_pct:.1f}% (informational — no dropout injection in this pipeline)")

        # Physiological-bound warnings: signal hit floor/ceiling clamps or
        # rate-of-change exceeds physiological maximum (~15 mg/dL/min for cgm).
        fs_local = self._get_sampling_rate()
        warnings = physiological_warnings(arr, "cgm", fs_local)
        if warnings:
            lines.append("  PHYSIOLOGICAL WARNINGS:")
            for w in warnings:
                lines.append(f"    ⚠ {w}")

        # Empirical priors — quantile bands from the matching real cohort
        priors = _load_cgm_priors()
        if priors:
            cohort_key = _select_cgm_cohort(self._bb, priors)
            cohort = (priors.get("cohorts") or {}).get(cohort_key) or {}
            metrics = cohort.get("metrics", {})
            if metrics:
                lines.append(
                    f"\n  Empirical priors — Shanghai T1DM cohort "
                    f"'{cohort_key}' (n={cohort.get('n')}):"
                )
                measured = {
                    "tir_pct":    tir,
                    "tbr1_pct":   tbr1,
                    "tbr2_pct":   tbr2,
                    "tar1_pct":   tar1,
                    "tar2_pct":   tar2,
                    "cv_pct":     cv,
                    "gmi_pct":    gmi,
                    "mean_mgdl":  mean_g,
                    "mage_mgdl":  mage_val if np.isfinite(mage_val) else None,
                }
                _LABELS = (
                    ("tir_pct",   "TIR"),
                    ("tbr1_pct",  "TBR<70"),
                    ("tbr2_pct",  "TBR<54"),
                    ("tar1_pct",  "TAR>180"),
                    ("tar2_pct",  "TAR>250"),
                    ("cv_pct",    "CV"),
                    ("gmi_pct",   "GMI"),
                    ("mean_mgdl", "Mean"),
                    ("mage_mgdl", "MAGE"),
                )
                # In-band test uses q25/q75 (typical-day range) for
                # discrimination — wider q5/q95 still printed as context but
                # not used for flagging. Per-day priors have q5-q95 spans
                # ~30 pp on CV which is too lenient for hard deficiency
                # flags; q25-q75 keeps the test closer to the centre of the
                # distribution.
                for key, label in _LABELS:
                    q = metrics.get(key)
                    if not q:
                        continue
                    q25 = q.get("q25", q.get("q5", float("nan")))
                    q75 = q.get("q75", q.get("q95", float("nan")))
                    v = measured.get(key) if key in measured else None
                    # When v is non-numeric (NaN cv on a zero-mean trace, or
                    # MAGE that the algorithm couldn't compute), fall through
                    # to the band-only display rather than crashing the
                    # comparison.
                    if isinstance(v, (int, float)) and np.isfinite(v):
                        in_band = q25 <= v <= q75
                        flag = "in-band" if in_band else "OUT-OF-BAND"
                        lines.append(
                            f"    {label}: measured={v:.1f}  "
                            f"empirical typical [q25={q25:.1f}, q50={q['q50']:.1f}, "
                            f"q75={q75:.1f}]  wider [q5={q['q5']:.1f}, "
                            f"q95={q['q95']:.1f}] (n={q['n']}) → {flag}"
                        )
                    else:
                        lines.append(
                            f"    {label}: empirical typical [q25={q25:.1f}, "
                            f"q50={q['q50']:.1f}, q75={q75:.1f}]  wider "
                            f"[q5={q['q5']:.1f}, q95={q['q95']:.1f}] (n={q['n']})"
                        )

            # Phenotype-conditional priors via k-NN over per-subject records.
            sim = _sim_features_from_bb(self._bb)
            subjects = priors.get("subjects") or []
            if sim and subjects:
                neighbors = _knn_neighbors(sim, subjects, cohort_filter="t1dm", k=5)
                if neighbors:
                    feat_str = ", ".join(
                        f"{k}={v}"
                        for k, v in sim.items()
                        if isinstance(v, (int, float, str))
                    )
                    lines.append(
                        f"\n  Phenotype-matched neighbors (k={len(neighbors)}, "
                        f"sim features: {feat_str}):"
                    )
                    nbrs_str = ", ".join(
                        f"{n['subject']['id']}(d={n['distance']})"
                        for n in neighbors
                    )
                    lines.append(f"    Selected: {nbrs_str}")

                    # Aggregate metrics across neighbors → quantile band
                    def _vals(metric_key: str) -> list[float]:
                        return [
                            n["subject"].get("metrics", {}).get(metric_key)
                            for n in neighbors
                            if isinstance(
                                n["subject"].get("metrics", {}).get(metric_key),
                                (int, float),
                            )
                        ]

                    # Same rule as the cohort band: in-band test uses
                    # q25/q75 (typical neighbour-day range). q5/q95 still
                    # shown for context. Quantiles are over patient means
                    # across the 5 nearest neighbours.
                    for key, label in _LABELS:
                        vals = _vals(key)
                        if len(vals) < 3:
                            continue
                        v_q5, v_q25, v_q50, v_q75, v_q95 = (
                            float(np.quantile(vals, 0.05)),
                            float(np.quantile(vals, 0.25)),
                            float(np.quantile(vals, 0.50)),
                            float(np.quantile(vals, 0.75)),
                            float(np.quantile(vals, 0.95)),
                        )
                        v = measured.get(key) if key in measured else None
                        if isinstance(v, (int, float)) and np.isfinite(v):
                            in_band = v_q25 <= v <= v_q75
                            flag = "in-band" if in_band else "OUT-OF-BAND"
                            lines.append(
                                f"    {label}: measured={v:.1f}  "
                                f"neighbor typical [q25={v_q25:.1f}, "
                                f"q50={v_q50:.1f}, q75={v_q75:.1f}]  "
                                f"wider [q5={v_q5:.1f}, q95={v_q95:.1f}] "
                                f"(n={len(vals)}) → {flag}"
                            )
                        else:
                            lines.append(
                                f"    {label}: neighbor typical [q25={v_q25:.1f}, "
                                f"q50={v_q50:.1f}, q75={v_q75:.1f}]  wider "
                                f"[q5={v_q5:.1f}, q95={v_q95:.1f}] (n={len(vals)})"
                            )

                    # Match-quality warning
                    median_d = float(np.median([n["distance"] for n in neighbors]))
                    if median_d > 1.0:
                        lines.append(
                            f"    Match quality: poor (median distance "
                            f"{median_d:.2f}). Treat neighbor band with caution; "
                            f"prefer pooled cohort band above when in doubt."
                        )

                # Per-neighbor day-band — concise one-liner per neighbor
                # showing within-patient day-to-day variability. We dropped
                # the verbose per-neighbor prose block (meals/boluses/full
                # narrative) since it was costing ~3 KB per neighbor while
                # the diagnostician referenced it in <10% of evidence calls.
                # The single ``realism_signature`` one-liner is kept as a
                # compact qualitative anchor; full prose stays available in
                # cgm_priors.json for any caller that wants it.
                neighbor_profiles: list[tuple[str, dict, dict | None]] = []
                for n in neighbors:
                    subj = n["subject"]
                    dist = _neighbor_day_distribution(subj)
                    if dist["n_days"] == 0:
                        continue
                    sim_meal_pattern = _sim_meal_pattern_from_bb(self._bb)
                    sim_measured = {
                        "cv_pct":    cv,
                        "mage_mgdl": mage_val,
                        "tir_pct":   tir,
                    }
                    chosen = _select_neighbor_day(
                        subj, sim_meal_pattern, sim_measured,
                    )
                    neighbor_profiles.append((subj["id"], dist, chosen))

                if neighbor_profiles:
                    lines.append(
                        "\n  Per-neighbor day-band (within-patient day-to-day "
                        "variability — q25–q75 of CV / MAGE / TIR across that "
                        "neighbor's recorded days):"
                    )

                    def _fmt_band(q: dict | None) -> str:
                        if not q:
                            return "?"
                        if "value" in q:
                            return f"{q['value']:.1f} (n=1)"
                        # q25/q75 emitted by _neighbor_day_distribution since
                        # schema v4.1; fall back to q5/q95 for older priors
                        # files. Display matches the section header's
                        # "q25–q75 typical-day range" claim.
                        q25 = q.get("q25", q.get("q5"))
                        q75 = q.get("q75", q.get("q95"))
                        return (
                            f"{q['q50']:.1f} "
                            f"[{q25:.0f}–{q75:.0f}, n={q['n']}]"
                        )

                    for sid, dist, chosen in neighbor_profiles:
                        cv_q = dist.get("metrics", {}).get("cv_pct")
                        mage_q = dist.get("metrics", {}).get("mage_mgdl")
                        tir_q = dist.get("metrics", {}).get("tir_pct")
                        n_days_d = dist.get("n_days", 0)
                        line = (
                            f"    [{sid}] {n_days_d}d  "
                            f"CV={_fmt_band(cv_q)}  "
                            f"MAGE={_fmt_band(mage_q)}  "
                            f"TIR={_fmt_band(tir_q)}"
                        )
                        # Append a one-line realism-signature exemplar if
                        # available — keeps qualitative grounding without
                        # the 300-word prose dump.
                        if chosen is not None:
                            sig = (chosen.get("summary") or {}).get(
                                "realism_signature"
                            )
                            if sig:
                                exemplar_date = chosen.get("date") or "?"
                                line += (
                                    f"  ex={exemplar_date}: "
                                    f"\"{sig[:140]}\""
                                )
                        lines.append(line)

            # Sensor-level priors (FreeStyle Libre H, pooled n=112)
            sp = priors.get("sensor_priors") or {}
            if sp:
                a = (sp.get("calibration_drift") or {}).get("a_gain", {})
                b = (sp.get("calibration_drift") or {}).get("b_offset_mgdl", {})
                ns = sp.get("noise_sigma_mgdl", {})
                if a and b and ns:
                    def _fmt(q: dict, key: str, fmt: str = ".2f") -> str:
                        v = q.get(key)
                        return format(v, fmt) if isinstance(v, (int, float)) else "?"
                    lines.append(
                        f"\n  Sensor-level priors — {sp.get('device','?')} "
                        f"(pooled n={sp.get('n_subjects_pooled')}, "
                        f"n_pairs={sp.get('n_paired_cgm_cbg_total')}):"
                    )
                    lines.append(
                        f"    Calibration CGM ≈ a·CBG + b:  "
                        f"a={_fmt(a,'q50','.3f')} "
                        f"[{_fmt(a,'q5','.2f')}-{_fmt(a,'q95','.2f')}], "
                        f"b={_fmt(b,'q50','+.1f')} "
                        f"[{_fmt(b,'q5','+.1f')}-{_fmt(b,'q95','+.1f')}] mg/dL"
                    )
                    lines.append(
                        f"    Noise σ (residual vs 1h smooth): "
                        f"q50={_fmt(ns,'q50','.2f')} mg/dL "
                        f"(IQR {_fmt(ns,'q25','.2f')}-{_fmt(ns,'q75','.2f')})"
                    )

        return lines

    @staticmethod
    def _analyze_hr(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        lines.append(f"  Mean HR: {arr.mean():.1f} bpm")
        lines.append(f"  HR std: {arr.std():.2f} bpm")

        # Convert to RR intervals if this looks like beat-by-beat HR
        rr = 60.0 / arr[arr > 0] * 1000  # ms
        if len(rr) > 10:
            sdnn = rr.std()
            diffs = np.diff(rr)
            rmssd = np.sqrt(np.mean(diffs ** 2))
            lines.append(f"  SDNN: {sdnn:.1f} ms (ref: 50+/-16 ms)")
            lines.append(f"  RMSSD: {rmssd:.1f} ms (ref: 42+/-15 ms)")

            # Check if variability is too low (common simulation deficiency)
            if sdnn < 10:
                lines.append("  WARNING: SDNN < 10 ms — unrealistically low HRV. Real resting HR has SDNN 32-93 ms.")
            if rmssd < 5:
                lines.append("  WARNING: RMSSD < 5 ms — unrealistically low short-term variability.")

        return lines

    def _analyze_ecg(self, arr: np.ndarray, fs: float) -> list[str]:
        from agents.post_processor.skills.ecg_realism.metrics import (
            ECG_METRIC_LABELS, compute_ecg_metrics,
        )
        lines: list[str] = []
        finite = arr[np.isfinite(arr)]
        if finite.size == 0:
            lines.append("  Signal is entirely NaN — cannot compute ECG metrics.")
            return lines

        # Basic continuous-signal stats first (always valid)
        amp_range = float(finite.max() - finite.min())
        lines.append(f"  Amplitude range: {amp_range:.4f} mV")
        lines.append(f"  RMS: {float(np.sqrt(np.mean(finite ** 2))):.4f} mV")

        # Compute the canonical metric set via metrics.py (neurokit2-backed).
        # At low fs (Pulse 50 Hz) the QRS/QT/PR/T-amp keys are silently
        # omitted; HR/HRV/baseline-wander/powerline still come through.
        measured = compute_ecg_metrics(arr, fs)
        if measured:
            lines.append("\n  Computed metrics:")
            for key, label in ECG_METRIC_LABELS:
                v = measured.get(key)
                if v is not None and np.isfinite(v):
                    lines.append(f"    {label}: {v:.3f}")

        # Built-in reference ranges, compared against the computed metrics
        # (not against the raw signal mean, which would be meaningless for
        # waveform-derived quantities). Emitted here instead of from the
        # generic _compare_ranges path; see compare_reference for context.
        ref = REFERENCE_RANGES.get("ecg") or {}
        if ref and measured:
            lines.append("\n  Built-in reference ranges (literature):")
            for metric_name, spec in ref.items():
                v = measured.get(metric_name)
                if v is None or not np.isfinite(v):
                    continue
                parts = [f"    {metric_name}:", f"measured={v:.3f}"]
                if "normal" in spec and isinstance(spec["normal"], tuple):
                    lo, hi = spec["normal"]
                    parts.append(f"normal=({lo}, {hi})")
                    parts.append("OK" if lo <= v <= hi else "OUT OF RANGE")
                elif "range" in spec and isinstance(spec["range"], tuple):
                    lo, hi = spec["range"]
                    parts.append(f"range=({lo}, {hi})")
                    parts.append("OK" if lo <= v <= hi else "OUT OF RANGE")
                if "max" in spec:
                    parts.append(f"max_allowed={spec['max']}")
                    if v > spec["max"]:
                        parts.append("EXCEEDS MAX")
                if "source" in spec:
                    parts.append(f"[{spec['source']}]")
                lines.append(" | ".join(parts))

        # Physiological-bound warnings
        warnings = physiological_warnings(arr, "ecg", fs)
        if warnings:
            lines.append("  PHYSIOLOGICAL WARNINGS:")
            for w in warnings:
                lines.append(f"    ⚠ {w}")

        # Empirical priors — quantile bands from the VitalDB cohort. VitalDB
        # records Lead II (SNUADC/ECG_II) which is approximated to Lead III by
        # a 0.5× amplitude calibration applied at build time (see
        # vitals_realism/build_priors.py). All 8 Pulse channels (ECG +
        # 7 vitals) share the same VitalDB cohort priors, so a per-channel
        # flag reads as "this patient-day's ECG looks like / doesn't look
        # like the same patient's vitals" — the coupling that motivated
        # the unified source.
        priors = _load_vitals_priors()
        if priors:
            cohort_key = _select_vitals_cohort(self._bb, priors)
            cohort = (priors.get("cohorts") or {}).get(cohort_key) or {}
            # VitalDB nests ECG metrics under the 'ecg' channel key (vs the
            # flat per-cohort layout PTB-XL used).
            cohort_metrics = (cohort.get("metrics") or {}).get("ecg") or {}
            if cohort_metrics:
                lines.append(
                    f"\n  Empirical priors — VitalDB Lead II×0.5 cohort "
                    f"'{cohort_key}' (n={cohort.get('n')}):"
                )
                for key, label in ECG_METRIC_LABELS:
                    q = cohort_metrics.get(key)
                    if not q:
                        continue
                    v = measured.get(key)
                    if v is not None and np.isfinite(v):
                        in_band = q["q5"] <= v <= q["q95"]
                        flag = "in-band" if in_band else "OUT-OF-BAND"
                        lines.append(
                            f"    {label}: measured={v:.2f}  "
                            f"empirical [q5={q['q5']:.2f}, q50={q['q50']:.2f}, "
                            f"q95={q['q95']:.2f}] (n={q['n']}) → {flag}"
                        )
                    else:
                        lines.append(
                            f"    {label}: empirical [q5={q['q5']:.2f}, "
                            f"q50={q['q50']:.2f}, q95={q['q95']:.2f}] (n={q['n']})"
                        )

            # k-NN over VitalDB subjects (same neighbor pool as the 7 vitals
            # channels, so a Pulse run's ECG and HR / BP / etc. are all
            # compared against the SAME 5 case-id neighbors).
            sim = _vitals_features_from_bb(self._bb)
            subjects = priors.get("subjects") or []
            if sim and subjects:
                neighbors = _knn_neighbors(
                    sim, subjects,
                    cohort_filter=None,
                    k=5,
                    scales=_vitals_feature_scales(),
                    same_class_key="department",  # surgical context (Pulse
                                                  # rarely sets it; falls
                                                  # back to demographic match)
                )
                if neighbors:
                    feat_str = ", ".join(
                        f"{k}={v}"
                        for k, v in sim.items()
                        if isinstance(v, (int, float, str))
                    )
                    lines.append(
                        f"\n  Phenotype-matched neighbors (k={len(neighbors)}, "
                        f"sim features: {feat_str}):"
                    )
                    nbrs_str = ", ".join(
                        f"{n['subject']['id']}(d={n['distance']})"
                        for n in neighbors
                    )
                    lines.append(f"    Selected: {nbrs_str}")

                    def _vals(metric_key: str) -> list[float]:
                        return [
                            n["subject"].get("metrics", {}).get(metric_key)
                            for n in neighbors
                            if isinstance(
                                n["subject"].get("metrics", {}).get(metric_key),
                                (int, float),
                            )
                        ]

                    for key, label in ECG_METRIC_LABELS:
                        vals = _vals(key)
                        if len(vals) < 3:
                            continue
                        v_lo, v_med, v_hi = (
                            float(np.quantile(vals, 0.05)),
                            float(np.quantile(vals, 0.50)),
                            float(np.quantile(vals, 0.95)),
                        )
                        v = measured.get(key)
                        if v is not None and np.isfinite(v):
                            in_band = v_lo <= v <= v_hi
                            flag = "in-band" if in_band else "OUT-OF-BAND"
                            lines.append(
                                f"    {label}: measured={v:.2f}  "
                                f"neighbor [q5={v_lo:.2f}, q50={v_med:.2f}, "
                                f"q95={v_hi:.2f}] (n={len(vals)}) → {flag}"
                            )
                        else:
                            lines.append(
                                f"    {label}: neighbor [q5={v_lo:.2f}, "
                                f"q50={v_med:.2f}, q95={v_hi:.2f}] (n={len(vals)})"
                            )

                    median_d = float(np.median([n["distance"] for n in neighbors]))
                    if median_d > 1.0:
                        lines.append(
                            f"    Match quality: poor (median distance "
                            f"{median_d:.2f}). Treat neighbor band with caution; "
                            f"prefer pooled cohort band above when in doubt."
                        )

        return lines

    @staticmethod
    def _analyze_emg(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        rms = np.sqrt(np.mean(arr ** 2))
        lines.append(f"  RMS amplitude: {rms:.4f}")

        if fs > 100:
            from scipy.signal import welch
            freqs, psd = welch(arr, fs=fs, nperseg=min(len(arr), int(fs * 2)))
            cumulative = np.cumsum(psd)
            total = cumulative[-1]
            if total > 0:
                mdf_idx = np.searchsorted(cumulative, total / 2)
                mdf = freqs[min(mdf_idx, len(freqs) - 1)]
                lines.append(f"  Median frequency (MDF): {mdf:.1f} Hz (forearm ext ref: 70-110 Hz)")

        return lines

    @staticmethod
    def _analyze_bp(arr: np.ndarray) -> list[str]:
        lines = []
        lines.append(f"  Mean: {arr.mean():.1f} mmHg")
        lines.append(f"  Std: {arr.std():.2f} mmHg")
        lines.append(f"  Beat-to-beat variability: {'Present' if arr.std() > 3 else 'LOW — may be unrealistic'}")
        return lines

    @staticmethod
    def _analyze_spo2(arr: np.ndarray) -> list[str]:
        lines = []
        # Auto-detect fraction (0-1) vs percentage (0-100) format
        if arr.max() <= 1.0:
            arr_pct = arr * 100
            lines.append("  Note: SpO2 input in fraction format (0-1), converted to percentage")
        else:
            arr_pct = arr
        lines.append(f"  Mean SpO2: {arr_pct.mean():.2f}%")
        lines.append(f"  Std: {arr_pct.std():.3f}%")
        out_range = np.mean((arr_pct < 70) | (arr_pct > 100)) * 100
        lines.append(f"  Values outside 70-100%: {out_range:.1f}%")
        return lines

    @staticmethod
    def _analyze_resp(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        cv = arr.std() / arr.mean() * 100 if arr.mean() > 0 else 0
        lines.append(f"  CV%: {cv:.1f}% (ref: tidal volume 19-34%, rate 16-22%)")
        if cv < 5:
            lines.append("  WARNING: CV% < 5 — unrealistically regular. Real breathing has substantial variability.")
        return lines

    @staticmethod
    def _analyze_temp(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        temp_range = arr.max() - arr.min()
        lines.append(f"  Temperature range: {temp_range:.3f} degC")
        lines.append(f"  Mean: {arr.mean():.2f} degC")
        if temp_range < 0.1:
            lines.append("  WARNING: Range < 0.1 degC — no circadian variation detected (expected 0.25-0.5 degC)")
        return lines

    @staticmethod
    def _compare_with_reference(arr: np.ndarray, ref_path: str) -> list[str]:
        """Compare distributions using Wasserstein distance etc."""
        from pathlib import Path as P
        lines = []

        rpath = P(ref_path)
        if not rpath.exists():
            return [f"  Error: Reference file not found: {ref_path}"]

        try:
            if rpath.suffix == ".npz":
                ref_data = np.load(str(rpath))
                ref_arr = ref_data[list(ref_data.files)[0]].flatten()
            elif rpath.suffix == ".npy":
                ref_arr = np.load(str(rpath)).flatten()
            else:
                return [f"  Error: Unsupported reference format: {rpath.suffix}"]
        except Exception as e:
            return [f"  Error loading reference: {e}"]

        from scipy.stats import wasserstein_distance, ks_2samp

        w_dist = wasserstein_distance(arr, ref_arr)
        ks_stat, ks_p = ks_2samp(arr, ref_arr)

        lines.append(f"  Wasserstein distance: {w_dist:.6f}")
        lines.append(f"  KS test statistic: {ks_stat:.6f}")
        lines.append(f"  KS p-value: {ks_p:.6f}")
        lines.append(f"  Distributions match (p > 0.05): {'Yes' if ks_p > 0.05 else 'No'}")

        # Basic distribution comparison
        lines.append(f"  Simulated: mean={arr.mean():.4f}, std={arr.std():.4f}")
        lines.append(f"  Reference: mean={ref_arr.mean():.4f}, std={ref_arr.std():.4f}")

        return lines
