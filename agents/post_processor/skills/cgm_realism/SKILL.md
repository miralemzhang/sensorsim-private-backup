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
