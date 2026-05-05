---
description: "ECG realism: noise models, IEC/AHA standards, HRV Task Force, MIT-BIH benchmarks"
metadata: '{"nanobot": {"always": false}}'
---

# ECG Realism Skill

## A. Noise Characteristics (Quantitative)

| Noise Type | Frequency | Amplitude | Model | Source |
|---|---|---|---|---|
| Baseline wander (mild) | 0.15-0.3 Hz | 0.05-0.15 mV | Sinusoid at resp. freq | Chatterjee 2020 |
| Baseline wander (severe) | 0.05-0.6 Hz | 0.5-2.0 mV | LP-filtered noise | ScienceDirect |
| Powerline | 50/60 Hz + harmonics | 0.05-1.5 mV p-p | Sin + 3rd harm. at 20% | Levkov et al. 2005 |
| EMG artifact (mild) | 20-300 Hz | 0.01-0.05 mV RMS | BP-filtered Gaussian | JBER review |
| EMG artifact (severe) | 5-500 Hz | up to 0.5 mV | Broadband Gaussian | MIT-BIH NSTDB |
| Electrode motion | 1-10 Hz, 100-500 ms | 0.5-5 mV | Damped sinusoidal burst | ScienceDirect |
| System thermal | Broadband | 0.01-0.03 mV RMS (clinical) | Additive Gaussian | IEC 60601-2-25 |

## B. IEC/AHA Standards

- **IEC 60601-2-25**: bandwidth 0.05-150 Hz, noise <= 30 uV p-p, <= 15 uV RMS
- **IEC 60601-2-47** (ambulatory): HP cutoff 0.67 Hz permitted
- **AHA/ACC/HRS 2007**: 0.05-150 Hz min (adult), 0.05-250 Hz (pediatric)

## C. HRV Task Force Standards (ESC/NASPE 1996)

**Frequency bands:**
- VLF: 0.0033-0.04 Hz (thermoregulation, hormonal)
- LF: 0.04-0.15 Hz (sympathetic + parasympathetic)
- HF: 0.15-0.4 Hz (parasympathetic, respiratory)

**Normal ranges (5-min, healthy adult, Nunan et al. 2010, n=21,438):**

| Metric | Mean | SD | Range |
|---|---|---|---|
| SDNN | 50 ms | 16 ms | 32-93 ms |
| RMSSD | 42 ms | 15 ms | 19-75 ms |
| LF power | 519 ms^2 | 291 ms^2 | — |
| HF power | 657 ms^2 | 777 ms^2 | — |
| LF/HF ratio | 2.8 | 2.6 | 1.1-11.6 |

**Age scaling (Umetani et al. JACC 1998):**
- 20s: RMSSD 55-100 ms
- 40s: ~43 ms
- 60+: ~25-31 ms
- RMSSD declines to 47% of baseline by 6th decade

**RSA parameters:**
- Amplitude: +/- 3-8 bpm at 72 bpm baseline
- Corner frequency: 7.2 +/- 1.5 breaths/min (~0.12 Hz)
- Volume dependence: 5.55 bpm/L at 0.2 Hz
- Age decline: < 20% of young-adult magnitude by age > 60

## D. MIT-BIH Noise Stress Test Database (NSTDB)

SNR levels: 24, 18, 12, 6, 0, -6 dB
Noise recordings: bw (baseline wander), em (electrode motion), ma (muscle artifact)
Protocol: 2-min noisy / 2-min clean alternating

ECG benchmarks by SNR:
- 24 dB: mild noise, minimal distortion
- 12 dB: moderate, some waveform distortion
- 6 dB: challenging, significant distortion
- 0 dB: extreme, barely interpretable

## E. ECGSYN Reference Model (McSharry et al. 2003)

3-ODE model parameters for PQRST morphology:
- Default: HR 60 bpm
- P(1.2, -70deg), Q(-5.0, -15deg), R(30.0, 0deg), S(-7.5, 15deg), T(0.75, 100deg)

## F. Empirical priors — PTB-XL dataset

Numeric reference *distributions* (per-cohort quantile bands) are
loaded at runtime from `ecg_priors.json` (computed by `build_priors.py`
from Wagner et al. 2020, *Sci. Data* 7:154, doi:10.13026/x4td-x982,
CC-BY 4.0). The §A–D tables list device standards and noise model
references — aspirational floors, not population norms. Use the
empirical priors as the **primary** realism reference and §A–D as the
**secondary** standards reference.

**Cohorts emitted** (consumed by `CompareReferenceTool`):

| Cohort key | Selection rule (engine condition / arrhythmia) |
|---|---|
| `adult_norm` | rhythm `NORMAL_SINUS` and no cardiac condition |
| `adult_sttc` | rhythm ∈ {SINUS_TACHY, SINUS_BRADY, VFIB, VTACH, ASYSTOLE, PEA} (ST/T changes proxy) |
| `adult_cd` | conduction disturbance — rhythms that imply block; cardiac dysfunction patient |
| `adult_hyp` | hypertrophy — `ChronicVentricularSystolicDysfunction` patient with cardiomegaly cues |
| `adult_mi` | myocardial infarction — present in narrative |
| `adult_pooled` | always available — fallback when sub-cohort n<20 |

**How to interpret the new lines emitted by `compare_reference`**:

```
HR (bpm): measured=78.2  empirical [q5=52.1, q50=72.8, q95=98.4] (n=12345) → in-band
QRS (ms): measured=145   empirical [q5=80.3, q50=96.1, q95=128.7] (n=12345) → OUT-OF-BAND
```

Flag a deficiency only when measured falls **outside [q5, q95]** of the
matching cohort. Do NOT flag a "QRS > 120 ms" deviation when the metric
sits inside the empirical band — that's a real population value for
this cohort, not a simulator bug.

**Scope**:
- Empirical priors cover **per-strip morphology metrics**: HR, SDNN,
  RMSSD, RR-CV, QRS, QT, QTc, PR, R-amp, T-amp, baseline-wander,
  powerline RMS, SNR.
- The IEC 60601-2-25 hardware bandwidth and noise floors in §B remain
  authoritative for *device-class* realism — the PTB-XL pooled bands
  reflect *clinical-recording* realism (patient-induced noise included).

**Caveats**:
- PTB-XL skews older (median age ~62 yr) and disease-enriched; the
  pooled cohort QRS / QT / R-amp ranges are wider than a young-adult
  reference. **Use the phenotype-matched neighbor band (§G) instead
  whenever the simulated subject diverges from the cohort centroid**.

## G. Phenotype-matched neighbors (k-NN over PTB-XL strips)

When the simulator passes patient features (`age`, `sex`, `BMI`, baseline
HR, rhythm/condition) on `bb.request.parameters`, the comparator
additionally surfaces a **neighbor band** computed over the k=5 PTB-XL
records nearest in feature space (standardized Euclidean over `age_yr`,
`sex` one-hot, `bmi` when available, `baseline_hr_bpm`; same-superclass
records get distance halved).

Lines look like:

```
Phenotype-matched neighbors (k=5, sim features: age=30, sex=M, baseline_hr=72, class=NORM):
  Selected: 00123(d=0.12), 04412(d=0.27), 11283(d=0.34), 19920(d=0.42), 21133(d=0.49)
  HR (bpm):    measured=78.2  neighbor [q5=58.0, q50=70.1, q95=87.4] (n=5) → in-band
  QRS (ms):    measured=145   neighbor [q5=82.0, q50=92.0, q95=110.0] (n=5) → OUT-OF-BAND
  ...
```

**Authority order** when the diagnostician judges realism:

1. **Neighbor band** (§G) — most specific; trust this when it's
   available *and* match quality is reasonable (median distance ≤ 1.0).
2. **Pooled cohort band** (§F) — fall back when no neighbor data, or
   when the comparator emits a "Match quality: poor" warning.
3. **Device standards** (§B) — IEC/AAMI/AHA noise floors; cite only
   when arguing about *hardware-class* realism, never to flag a
   morphology deficiency.

Flag a deficiency **only when measured falls outside the neighbor
band** (or pooled band when neighbors aren't available). A young
healthy simulated subject can legitimately have `OUT-OF-BAND vs
adult_pooled` (pooled cohort is older/sicker) while sitting `in-band
vs neighbors` — that's the neighbor band correctly distinguishing
"atypical for this dataset's average patient" from "atypical for
*this kind* of patient."

## H. Sensor-level priors (PTB-XL, pooled across superclasses)

Baseline wander, powerline RMS, and SNR are **device + recording
environment** properties, not disease properties — so the comparator
pools across all superclasses. Each prior corresponds to one or two
modifier tools.

| Prior | Maps to tool | Empirical median (PTB-XL) | Replaces literature value |
|---|---|---|---|
| R amplitude (mV) — global | `add_signal_drift(drift_type="gain_offset", parameters={"gain": k})` | Lead III R amp q50 ≈ 0.15 mV (low!) | n/a |
| T amplitude / T:R ratio | `modify_signal_dynamics(modification="rescale_t_wave", parameters={"t_gain": k})` | Lead III T amp q50 ≈ 0.02 mV (often inverted) | n/a |
| Baseline wander pp (excessive) | `add_signal_drift(drift_type="highpass_filter", parameters={"cutoff_hz": 0.05})` to remove pre-existing drift | – | n/a |
| Baseline wander pp (insufficient) | `add_signal_drift(drift_type="baseline_wander", parameters={"amplitude": A, "resp_freq": 0.2})` to inject realistic wander | varies; 0.05–0.5 mV typical | §A "mild" 0.15 mV |
| Powerline 50/60 Hz RMS | `add_sensor_noise(noise_type="powerline_50hz")` or `"powerline_60hz"` | varies; 0.01–0.1 mV typical | §A 0.05–1.5 mV pp |
| Pink (1/f) noise / SNR floor | `add_sensor_noise(noise_type="pink", parameters={"snr_db": 15})` | corresponds to PTB-XL pooled SNR q50 ≈ 10 dB | – |
| Muscle / EMG contamination | `add_motion_artifact(artifact_type="muscle_artifact", severity=0.2)` | mild–moderate typical | §A 0.01–0.5 mV |
| Electrode-pop / motion spike | `add_motion_artifact(artifact_type="electrode_shift", severity=0.3)` | sporadic; 0–2 events per 10s | §A 0.5–5 mV bursts |
| Respiratory R-amp modulation | `add_motion_artifact(artifact_type="respiration_modulation", severity=0.2)` | 5–15% R-amp variation | – |
| SNR (heuristic, dB) | quality *target* for the validator; achieved by adding the noise types above | ~5–15 dB typical | – |

## I. Recommended modification sequence (Lead III)

When the synthetic ECG (e.g. Pulse output) needs realism work, apply tools
in this order so each step has a stable baseline to operate on:

1. **`highpass_filter` at 0.05 Hz** (AHA diagnostic) — strips electrode
   drift but PRESERVES respiratory wander (0.15–0.5 Hz). Use 0.5 Hz
   *only* if you intend to remove all wander then re-inject in step 3.
2. **`gain_offset`** with the right gain to land R-amp inside the
   neighbor band — single call, do not chain two.
3. **`rescale_t_wave`** with `t_gain` chosen to bring T-amp inside its
   own neighbor band. Lead III T amp q50 ≈ 0.02 mV with q5 < 0 (often
   inverted), so a `t_gain` between −0.5 and +0.5 is typical.
4. **`baseline_wander`** at the empirical q50 amplitude (~0.15 mV pp,
   resp_freq 0.2 Hz) *only if* you stripped wander in step 1 and the
   measured BW is now below the band.
5. **`add_sensor_noise(noise_type="pink", snr_db=15)`** to lower SNR to
   the empirical band (PTB-XL pooled q50 ≈ 10 dB).
6. **`add_motion_artifact(muscle_artifact, severity=0.15)`** plus
   sporadic **`electrode_shift`** (severity ≈ 0.2, 0–2 events) — these
   inject the realistic high-frequency residual that pushes SNR into
   q5–q95 without destroying QRS.
7. Optional: **`respiration_modulation`** for the Brody-effect R-amp
   variation real strips show.

**Avoid stacking on the same tool.** Two `gain_offset` calls multiply
(0.15 × 1.5 → 0.225 net); two `highpass_filter` calls compound the
attenuation. The Modifier dispatches once per Diagnostician deficiency
— pick the parameters once, not twice.

**Critical: linear filtering does not fix everything.** A pipeline of
HP + gain is two parameters (cutoff, gain) and can only adjust DC and
amplitude. T:R ratio, beat-to-beat variability, P-wave morphology,
respiratory R-modulation, and additive noise character are NOT
addressable by HP+gain alone. Use the morphology- and additive-tools
above for those gaps.

**Important — Lead III amplitudes are *low*.** PTB-XL Lead III R-amp
q5/q50/q95 ≈ −0.04 / 0.15 / 0.71 mV (negative q5 reflects normal lead-III
inversion in some healthy subjects). A synthetic ECG simulator that
emits R = 1 mV in Lead III is **5–10× too tall**. Use `gain_offset`
with `gain ≈ 0.10–0.25` to bring it into the empirical band — *do not*
use `calibration_drift_cgm` (it is CGM-specific and ignores the
`gain`/`offset` keys).

**Modifier-additivity caveat.** `baseline_wander` is **additive** —
it injects new wander on top of whatever is already there. If the
measured wander is already *above* the empirical band, calling
`baseline_wander` will make it worse, not better. The correct
sequence is: `highpass_filter` (cutoff 0.5 Hz) to strip pre-existing
wander, *then* `baseline_wander` at the empirical q50 amplitude to
add a controlled, realistic component. Only call `baseline_wander`
when the measured baseline_wander_pp is *below* neighbor q50.

**Tool-stacking caveat.** Two sequential `gain_offset` calls
multiply (gain 0.15 then gain 1.5 → net 0.225), and chaining them
across separate Modifier dispatches is the same. Pick the gain in a
single call and do not "correct" it with a second call — the
Validator sees only the final signal and will FAIL if cumulative
gain has destroyed QRS morphology (R amp dropping below ~0.05 mV
makes QRS undetectable).

**Hard rule for the Diagnostician**: One Deficiency = one Modifier tool
invocation. Aggregate same-tool concerns into one Deficiency with
multiple `recommended_params`. Compound prescriptions cause
NaN-propagation pipeline bugs.

The pooled bands are **wider than the IEC device floors** because
they include real patient/electrode-environment noise. Use as a
soft target, not a hard cap — a synthetic ECG that looks cleaner
than the median PTB-XL strip is *unrealistic*, even if it meets
IEC.
