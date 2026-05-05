---
description: "Vital-sign realism: HR/BP/SpO2/Resp/TV/Temp variability + drift, surgical-cohort priors from VitalDB"
metadata: '{"nanobot": {"always": false}}'
---

# Vital-sign Realism Skill (HR / BP / SpO2 / RR / TV / Temp)

## A. Source dataset — VitalDB

Empirical priors come from a stratified sample of **102 intraoperative
cases** from VitalDB (Lee et al. 2022, *Sci. Data* 9:279,
doi:10.13026/x4td-x982 / 10.1038/s41597-022-01411-5, CC-BY 4.0). Each
case is an anesthetized surgical patient on a ventilator; HRV / BPV /
SpO2 distributions reflect that population — **not** awake-resting
healthy subjects. See §G for the population caveat.

Tracks pulled per case (1-Hz numerics):

```
heart_rate     ← Solar8000/HR
sbp            ← Solar8000/ART_SBP   (arterial line)
dbp            ← Solar8000/ART_DBP
spo2           ← Solar8000/PLETH_SPO2
respiration    ← Solar8000/VENT_RR
tidal_volume   ← Solar8000/VENT_TV
temperature    ← Solar8000/BT
```

## B. Per-channel metrics encoded in the priors

| Channel | Metrics |
|---|---|
| `heart_rate` | mean / median / SD / CV % / RMSSD / pNN5 % / minute-mean drift SD |
| `sbp`, `dbp` | mean / median / SD / RMSSD / Mayer-band power (0.05-0.15 Hz) |
| `spo2` | mean / median / SD / % time below 94 / % below 88 / ODI per hour |
| `respiration` | mean / median / SD / CV % |
| `tidal_volume` | mean / SD / CV % / sigh rate per hour |
| `temperature` | mean / SD / 30-min drift range |

## C. Cohorts

Stratified by sex × age bucket:

| Cohort key | n | Selection rule |
|---|---|---|
| `adult_pooled` | 102 | always available |
| `adult_male` | 51 | sex = M |
| `adult_female` | 51 | sex = F |
| `young` | 35 | 18 ≤ age ≤ 45 |
| `middle` | 33 | 45 < age ≤ 65 |
| `elderly` | 34 | age > 65 |

The cohort selector picks the most specific cohort (sex or age) with
n ≥ 20; falls back to `adult_pooled` otherwise.

## D. k-NN neighbor matching

Standardized Euclidean distance over `(age_yr, sex, bmi, baseline_hr_bpm)`.
Same-department surgical cases get distance halved.

Authority order when judging realism:
1. **Neighbor band** (5 phenotype-matched cases) — most specific
2. **Pooled / age-sex cohort band** — fallback
3. Literature `REFERENCE_RANGES` — coarse sanity floor (already in
   `signal_analysis.py`; pre-existing; standards from Pstras 2024,
   La Rovere 2019, Loveridge 1984, ISO 80601-2-56:2017, etc.)

## E. Modifier tools that map to this skill's deficiencies

These are gated by `_DYNAMICS_ALLOWED_TYPES` in `signal_modifier.py`:

| Deficiency category | Recommended tool |
|---|---|
| HR variability too low | `modify_signal_dynamics(modification="add_hrv")` |
| HR-respiration coupling absent (RSA) | `modify_signal_dynamics(modification="add_rsa")` |
| HR-BP coupling (baroreflex) | `modify_signal_dynamics(modification="add_baroreflex_coupling")` |
| Beat-to-beat BP variability too low | `modify_signal_dynamics(modification="add_bpv")` |
| SpO2 too smooth (no jitter) | `add_sensor_noise(noise_type="gaussian", snr_db=...)` |
| SpO2 missing dropout events | `modify_signal_dynamics(modification="add_signal_dropout")` |
| RR too regular | `modify_signal_dynamics(modification="add_brv")` |
| Temperature drift absent | `add_signal_drift(drift_type="baseline_wander")` |

**Hard rule for the Diagnostician**: One Deficiency = one Modifier tool.
Aggregate same-channel-same-tool concerns into one Deficiency.

## F. Cross-channel coupling caveat

The post-processor's modifier loop processes channels **one at a time**.
It can add HRV to HR and BPV to BP separately, but it cannot synthesize
multi-channel coordinated event responses (e.g. drug bolus → simultaneous
HR↑ + BP↑ + RR↑). Coordinated multi-channel events must come from Pulse
C++ via `timed_actions`. The post-processor adds *single-channel
texture*, not joint dynamics.

Exception: `add_baroreflex_coupling` operates on HR using BP as a
reference, so the HR↔BP relationship can be added post-hoc.

## G. Population caveat — surgical, not resting

VitalDB cases are anesthetized surgical patients. Compared to awake
resting reference (e.g. Nunan et al. 2010 for HR/HRV in literature
`REFERENCE_RANGES`), VitalDB shows:

- **Tighter HR variability** under anesthesia (SDNN often 5-15 ms vs
  awake 32-93 ms)
- **Higher BP volatility** during surgical events (Mayer waves +
  drug-induced spikes)
- **Brief desat events** during airway manipulation (ODI > 0)
- **Hypothermia** at start of case (~33-35 °C) warming over the case

If the simulated narrative implies an *awake resting* subject, the
matcher will still pull surgical-cohort neighbors. Use the literature
`REFERENCE_RANGES` (already shown to the Diagnostician above the
empirical-priors block) as the secondary authority for awake-context
candidates.

## H. Inter-signal coupling reference (literature, kept from prior version)

| Coupling | Mechanism | Parameters |
|---|---|---|
| HR-BP (baroreflex) | BRS 13-23 ms/mmHg supine; BP leads HR by ~1.7 s at LF | La Rovere, Bari et al. |
| HR-Respiration (RSA) | HR peaks during late inspiration; ±3-8 bpm | Task Force 1996 |
| SpO2-Respiration | PaO2 oscillates ~10 mmHg at 12 bpm | Standard physiology |
| Heart-to-breath ratio | Typically integer ratios (4:1 or 5:1) | Literature |
| SpO2-HR | Desaturation triggers compensatory tachycardia | Standard physiology |
