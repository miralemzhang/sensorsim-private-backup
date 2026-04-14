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
