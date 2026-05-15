---
description: "CGM sensor realism: noise models, calibration drift, transport lag, artifacts, glycemic metrics"
metadata: '{"nanobot": {"always": false}}'
---

# CGM Realism Skill

## A. Sensor Hardware Characteristics

| Device | MARD | Warm-up | Lifetime | Sampling | Source |
|---|---|---|---|---|---|
| Dexcom G7 | 8.2% (arm) | 30 min | 10 days | 5 min | Shah et al. 2022, PMC9208857 |
| FreeStyle Libre 3 | 7.8% | 60 min | 14 days | 1 min | Alva et al. 2023, PMC10064376 |
| Medtronic Guardian 4 | 10.6% | ~2 hours | 7 days | 5 min | PMC5567873 |

## B. Validated Sensor Error Model (Vettoretti et al. 2019, Sensors 19(23):5320)

Complete equation: `CGM(t) = IGs(t) + v(t)`

**Calibration component:**
```
IGs(t) = (a0 + a1*t + a2*t^2) * [BG(t) convolved with (1/tau)*exp(-t/tau)] + b0
```

Parameters (median [IQR] from 79 Dexcom G6 traces):
- a0 (gain): 0.95 [0.86-1.03]
- a1 (linear drift): 0.004 day^-1 [-0.035 to 0.031]
- a2 (quadratic drift): 0.000 day^-2 [-0.003 to 0.003]
- b0 (offset): 6.35 mg/dL [2.37-10.51]

**Noise component (AR(2)):**
```
v(t) = 1.30*v(t-T) - 0.42*v(t-2T) + w(t), sigma_w = 3.19 mg/dL
```
- alpha1 = 1.30 (IQR: 1.15-1.37)
- alpha2 = -0.42 (IQR: -0.53 to -0.30)
- sigma_w = 3.19 mg/dL (IQR: 2.47-3.85)
- Model RMSE: 3.23 mg/dL (range 1.40-6.56)

Alternative: Breton-Kovatchev AR(1) (2008, JDST):
`e_n = 0.7 * e_{n-1} + v_n` with Johnson SU distribution (lambda=15.96, xi=-5.471, delta=1.6898, gamma=-0.5444)

## C. ISF Transport Lag

- Physiological mean: 5.4 +/- 0.6 min (Basu et al. 2013, PMC3837059, tracer study)
- Dexcom G7: ~2 min optimal lag (ADA 2022)
- Dexcom G6: tau = 3.78 min (IQR: 2.39-5.96) (Vettoretti et al. 2019)
- Older sensors: tau = 8-20 min (Facchinetti et al. 2010, PMC2825619)

First-order model: `dIG/dt = -(1/tau) * IG(t) + (1/tau) * BG(t)`

## D. FDA iCGM Special Controls (21 CFR 862.1355)

Accuracy requirements by glucose range:
- < 70 mg/dL: within +/- 15 mg/dL of reference >= 85% of time
- 70-180 mg/dL: within +/- 15% of reference >= 70% of time
- > 180 mg/dL: within +/- 15% of reference >= 80% of time
- Safety: zero allowed for CGM<70 & Ref>180 or vice versa

## E. Known Artifacts

**Compression lows** (Helton et al. 2013, PMC3879750):
- Magnitude: 25-60 mg/dL below true glucose
- Duration: 30-90 min per episode
- Recovery: 15-30 min
- Prevalence: 21% nighttime; 32.4% lying on sensor vs 13.4% off (p<0.001)
- Timing: concentrated 23:00-05:00

**Acetaminophen interference:**
- +61 mg/dL mean at 120 min post 1000 mg (Basu et al. 2016, PMC4876736)
- Mitigated in Dexcom G6/G7

**Temperature effects:** operating range 10-45 degC

## F. Glucose Variability Metrics (International Consensus 2019)

| Metric | Target | Source |
|---|---|---|
| TIR (70-180 mg/dL) | > 70% | Battelino et al. 2019 |
| TBR Level 1 (< 70) | < 4% | Battelino et al. 2019 |
| TBR Level 2 (< 54) | < 1% | Battelino et al. 2019 |
| TAR Level 1 (> 180) | < 25% | Battelino et al. 2019 |
| TAR Level 2 (> 250) | < 5% | Battelino et al. 2019 |
| CV% | <= 36% (< 33% preferred) | International Consensus 2019 |
| MAGE (normal) | ~30-40 mg/dL | Yu et al. 2018 |
| MAGE (T1D) | 80-150 mg/dL | Yu et al. 2018 |

GMI formula: `GMI(%) = 3.31 + 0.02392 * Mean_Glucose(mg/dL)`

GRI (Glycemia Risk Index): 0 (ideal) to 100 (worst); r=0.95 vs clinician ranking (Klonoff et al. 2022, PMC10563532)

## G. Empirical priors — Shanghai T1DM/T2DM dataset

Numeric reference *distributions* (per-cohort quantile bands) are loaded at runtime from `cgm_priors.json` (computed by `build_priors.py` from Zhao et al. 2023, *Sci. Data* 10:35, doi:10.1038/s41597-023-01940-7, CC-BY 4.0). The §F table lists ADA *targets* — aspirational goals, not population norms. Use the empirical priors as the primary realism reference and §F as the secondary aspirational reference.

**Granularity (schema v3): patient-day.** Each row contributing to the cohort quantile band is one (patient, 24h-window) — not one patient. A typical Shanghai patient produces ~12 day-rows from their ~12-day Libre H wear period, so the band reflects how a *single day* of real CGM data is distributed across patients × days. This is intentional: the simulator runs 1 day with a fixed meal schedule, so comparing the sim's 1-day metrics against a 1-day band is apples-to-apples on duration. The legacy patient-mean approach used a multi-day average that the 1-day sim could not match, biasing CV/MAGE downward by structural construction. Each cohort entry exposes both `n` (distinct patients) and `n_patient_days` (rows feeding the quantile estimate); the q5/q95 estimates are stable because n_patient_days is ~12× larger than n.

**Cohorts emitted** (consumed by `CompareReferenceTool`):

| Cohort key | n_patients | typical n_patient_days | Selection rule (engine `controller_name`) |
|---|---|---|---|
| `t1dm_adult_mdi` | 3 | ~36 | `OpenLoop` / `MDI` — used only when ≥3 patients; otherwise falls back to pooled |
| `t1dm_adult_csii` | 9 | ~108 | `HCL`, `closed_loop`, `CSII`, pump variants |
| `t1dm_adult` | 12 | ~144 | Pooled — fallback when sub-cohort absent |
| `t2dm_adult` | 100 | ~1200 | Future use only — no T2DM engine exists yet |

**How to interpret the new lines emitted by `compare_reference`**:

```
TIR: measured=65.8  empirical typical [q25=43.0, q50=55.4, q75=68.0]  wider [q5=38.0, q95=78.1] (n=144) → in-band
```

The `n` here is `n_patient_days` (the number of (patient, day) rows that fed the quantile estimate), not the number of distinct patients — that's why it is much larger than the patient counts in the cohort table above.

**Two ranges are emitted:**
- `typical [q25, q50, q75]` — the middle 50% of patient-days; this is what the **in-band/OUT-OF-BAND flag** is computed against. A typical patient-day for this cohort lands in this range.
- `wider [q5, q95]` — the 5th–95th percentile envelope; "extreme but possible" reference. A measurement inside `wider` but outside `typical` is unusual but still observed in real patients.

**Flag a deficiency** only when `measured` falls **outside [q25, q75]** of the matching cohort. Use the wider [q5, q95] range to gauge how far OOB the value is — values outside even q5/q95 are clearly unrealistic; values between q5/q25 or q75/q95 are mildly atypical and may not need correction. Do NOT flag a `TIR<70%` or `CV>36%` deviation when the metric is inside the typical band — that's a real population-typical patient-day value for this cohort, not a simulator bug.

**Scope**:
- Empirical priors cover **summary metrics only**: TIR, TBR1/TBR2, TAR1/TAR2, CV, GMI, mean, MAGE, hour-of-day diurnal mean.
- AR(2) noise / calibration drift / compression-low parameters in §B–E remain **unchanged** literature values (Vettoretti 2019, Helton 2013) — the Shanghai dataset's 15-min sampling is too coarse to refit those.

**Important caveats**:
- The Shanghai T1DM cohort skews older (mean age 57.8 ± 11.1 yr) and less-well-controlled (median HbA1c 71 mmol/mol ≈ 8.6 % NGSP). Pooled-cohort quantile bands are wider and shifted higher than ADA-target T1DM. **Use the phenotype-matched neighbor band (§H) instead whenever the simulated subject has features that diverge from the cohort centroid.**
- `t1dm_adult_mdi` has n=3 in the source data; the comparator's selection rule falls back to the pooled `t1dm_adult` band when n<5 to keep quantiles meaningful.

## H. Phenotype-matched neighbors (k-NN over Shanghai T1DM patients)

When the simulator passes patient features (`HbA1c`, `body_weight`, `height`, `controller_name`) on `bb.request.parameters`, the comparator additionally surfaces a **neighbor band** computed over the k=5 Shanghai T1DM patients nearest to the simulated subject in feature space (standardized Euclidean over `hba1c_pct_ngsp`, `bmi`, `weight_kg`; same-regimen patients get distance halved).

Lines look like:

```
Phenotype-matched neighbors (k=5, sim features: hba1c_pct_ngsp=7.2, bmi=24.8, regimen=mdi):
  Selected: 1008(d=0.14), 1007(d=0.30), 1002(d=0.41), 1012(d=0.48), 1006(d=0.51)
  TIR: measured=65.8  neighbor [q5=43.3, q50=49.3, q95=73.6] (n=5) → in-band
  CV:  measured=24.5  neighbor [q5=37.2, q50=39.8, q95=41.2] (n=5) → OUT-OF-BAND
  ...
```

**Authority order** when the diagnostician judges realism:

1. **Neighbor band** (§H) — most specific; trust this when it's available *and* match quality is reasonable (median distance ≤ 1.0).
2. **Pooled cohort band** (§G) — fall back when no neighbor data, or when the comparator emits a "Match quality: poor" warning (median distance > 1.0).
3. **ADA targets** (§F) — aspirational; cite only when arguing about clinical optimality, never to flag realism deficiencies.

Flag a deficiency **only when measured falls outside the neighbor band** (or pooled band when neighbors aren't available). A young well-controlled simulated subject can legitimately have `OUT-OF-BAND vs cohort` while sitting `in-band vs neighbors` — that's the neighbor band correctly distinguishing "atypical for this dataset's mean patient" from "atypical for *this kind* of patient."

## I. Sensor-level priors (FreeStyle Libre H, pooled n=112)

Sensor noise and calibration drift are **device properties**, not disease properties — so the comparator pools T1DM + T2DM Shanghai subjects (n=112). Each prior corresponds to **exactly one** modifier tool. Treat each as an independent realism check. **Dropout is intentionally NOT modeled**: the legacy `add_signal_dropout` tool was removed because injecting NaNs into the trace propagated through downstream sensor-noise/calibration transforms and degraded the simulated signal more than it added realism for ML training data. Real-CGM missingness statistics are reported for informational visibility only — do not flag low/zero missing-data as a deficiency.

| Prior | Maps to tool | Empirical median (Libre H) | Replaces literature value |
|---|---|---|---|
| Calibration drift | `add_signal_drift` | a≈0.85, b≈+9 mg/dL | Vettoretti a₀=0.95, b₀=+6.35 (Dexcom G6) |
| Sensor noise σ | `add_sensor_noise` | σ ≈ 5.8 mg/dL | Vettoretti σ_w=3.19 mg/dL (Dexcom G6) |
| AR(2) coefficients α₁, α₂ | `add_sensor_noise` | not refitted (Shanghai 15-min too coarse) | Vettoretti α₁=1.30, α₂=−0.42 (use these from §B) |

**Hard rule for the Diagnostician**: Each numeric prior is its **own** Deficiency with **one** `recommended_modification` referring to one tool. Do **not** compose multiple priors into one "atomic pipeline rebuild" deficiency — the orchestrator runs the modifier once per dispatch and does not chain operations atomically. Compound prescriptions cause NaN-propagation pipeline bugs.

Wide IQRs (especially on `b_offset`) reflect real per-patient sensor variation. CBG fingerstick is itself ~10% MARD, so the `b` band absorbs both calibration bias and reference noise. Use as a soft prior, not a hard target.
