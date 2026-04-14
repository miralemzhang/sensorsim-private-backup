---
description: "Signal processing algorithms: noise generation, filtering, quality metrics, distribution comparison"
metadata: '{"nanobot": {"always": false}}'
---

# Signal Processing Skill

## A. Noise Generation Algorithms

**Timmer-Koenig (1995, Astronomy & Astrophysics 300:707):**
- Frequency-domain colored noise (1/f^beta)
- beta=0: white, beta=1: pink, beta=2: brown/red
- Algorithm: randomize amplitude and phase in FFT, scale by 1/f^(beta/2), IFFT
- Python: `colorednoise` package or NeuroKit2 `signal_noise(beta=1)`

**Kasdin (1995):**
- Causal power-law noise with proper Allan variances
- Better for long time series with correct low-frequency behavior

## B. Filtering Standards by Signal Type

| Signal | Mode | Low Cut | High Cut | Standard |
|---|---|---|---|---|
| ECG diagnostic | HP + LP | 0.05 Hz | 150 Hz | IEC 60601-2-25 |
| ECG monitoring | HP + LP | 0.67 Hz | 40 Hz | IEC 60601-2-27 |
| ECG ambulatory | HP + LP | 0.67 Hz | 150 Hz | IEC 60601-2-47 |
| EMG | BP | 10-20 Hz | 400-500 Hz | SENIAM |
| PPG | BP | 0.5 Hz | 5 Hz | Literature |

**Recommended types:**
- 4th-order Butterworth (best attenuation/phase compromise)
- Anti-aliasing: cutoff at 1/4 of sampling rate

## C. Signal Quality Metrics

**ECG SQI (Li et al. 2022, J Royal Soc Interface):**
- SQI_kur (kurtosis): threshold > 5 indicates noise-free
- SQI_skew (skewness): acceptable range -0.8 to 0.8
- SQI_hos (higher-order statistics): abs(skew) * kur / 5
- SQI_p (QRS power ratio): integral(5-15 Hz) / integral(0-45 Hz), range 0.5-0.8 for clean ECG
- SQI_snr: signal variance / noise variance, > 10 dB acceptable

**PPG SQI:**
- SSQI (skewness-based, F1=86%) (Elgendi 2016, BME Online)
- PSQI (perfusion-based)

**Window sizes:**
- Noise detection: 1-2 s
- Baseline wander: 5 s
- Clinical standard: 10 s

## D. Distribution Comparison Metrics

**Wasserstein distance (Earth Mover's Distance):**
- Robust, symmetric, handles non-overlapping support
- Preferred for general distributional comparison (Amari 2018)

**KL divergence:**
- Faster convergence when distributions overlap
- Asymmetric; use symmetric version: (KL(P||Q) + KL(Q||P)) / 2

**FFAD (Frechet Fourier-transform Auto-encoder Distance, 2024):**
- GRU autoencoder + Fourier features + Frechet distance
- Designed specifically for time-series distributional comparison
- Source: arXiv:2403.06576

**EventDTW (Jiang et al. 2020, Sensors 20(9):2700):**
- Slope-based alignment, superior for different sampling rates
- Better than standard DTW for waveform shape comparison

## E. Reproducibility (FAIR Principles, Wilkinson et al. 2016)

**Record for reproducibility:**
- Generator parameters, random seeds, all coefficients
- Filter chain: type, order, cutoffs
- Resampling steps
- Calibration parameters, units
- Software versions (numpy, scipy)

**Standard formats:**
- WFDB header (PhysioNet standard)
- EDF+ (clinical standard)
- BioSignalML (semantic web)
