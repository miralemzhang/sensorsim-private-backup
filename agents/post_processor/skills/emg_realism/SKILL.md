---
description: "EMG realism: SENIAM/ISEK standards, cross-talk, fatigue, force-EMG relationship"
metadata: '{"nanobot": {"always": false}}'
---

# EMG Realism Skill

## A. SENIAM Recommendations

- Electrode: circular <= 10 mm diameter, IED 20 mm (bipolar)
- Skin prep: target impedance < 30 kOhm (< 55 kOhm for unaffected spectrum)
- Amplifier: input impedance >= 300 MOhm, CMRR > 100 dB, internal noise < 1 uV RMS
- Bandpass: 10-500 Hz (SENIAM) or 20-500 Hz (clinical practice)
- Sampling: >= 2000 Hz recommended

## B. ISEK Standards

- MVC normalization protocol: 1-3 contractions, 3-5 seconds each
- Reporting: electrode type, IED, skin prep, filter settings, sampling rate

## C. Cross-talk Quantification (Oliveira & Negro 2021, J Appl Physiol)

- Monopolar: 80% of MUs generate detectable cross-talk
- By electrode spacing: 1cm ~49%, 2cm ~13%, 3cm ~4%, 5cm 4-7%
- Practical bipolar: 5-16% of adjacent muscle amplitude
- NOT reducible by temporal filtering; requires spatial filtering

## D. Fatigue Indicators

| Metric | Non-fatigued | Fatigued | Source |
|---|---|---|---|
| MDF | 65-110 Hz (muscle-dependent) | 10-30% decrease | Phinyomark et al. 2012 |
| MFCV | 3.7-4.3 m/s | ~20% decrease | Merletti et al. 2020 |
| RMS amplitude | baseline | 50-100%+ increase | Motor unit recruitment |
| MDF decrease rate | — | ~0.5-2 Hz/min | Bigland-Ritchie et al. 1981 |

Biceps example: initial MDF 65.1+/-1.1 Hz -> final 57.9+/-0.9 Hz (~11%)

## E. GRABMyo Database Comparison Parameters

- Sampling: 2048 Hz, monopolar Ag/AgCl, gain 500
- 16 forearm channels (2 rings of 8, 2 cm spacing)
- Gestures: 16 hand/finger, 5 seconds each

## F. Force-EMG Relationship

- Small muscles (FDI): approximately linear
- Large muscles (biceps): non-linear, `EMG = k * Force^n`, n = 1.0-3.0
- Forearm muscles: n ~ 1.0-1.5

## G. Typical EMG Noise Characteristics

| Source | Amplitude | Frequency | Notes |
|---|---|---|---|
| Baseline (good prep) | 1-5 uV RMS | broadband | SENIAM target |
| Baseline (poor prep) | 5-20 uV RMS | broadband | impedance > 55k |
| Powerline | 0.05-0.5 mV | 50/60 Hz | scales with impedance |
| Motion artifact | up to hundreds uV | 0-20 Hz | De Luca et al. 2010 |
| Signal-dependent | scales with contraction | broadband | Shin et al. 2017 |
