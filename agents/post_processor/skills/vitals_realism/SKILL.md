---
description: "Vitals realism: BP, SpO2, respiration, temperature standards and variability"
metadata: '{"nanobot": {"always": false}}'
---

# Vitals Realism Skill

## A. Blood Pressure

**Standards:**
- ISO 81060-2:2018: Mean diff <= 5 mmHg, SD <= 8 mmHg
- Beat-to-beat variability: individual beats vary -24 to +33 mmHg from behavioral factors

**Variability (Pstras et al. PMC5394576):**
- SBP SD (24h ABPM): 15.2 +/- 3.5 mmHg
- DBP SD (24h ABPM): 13.0 +/- 2.6 mmHg
- Daytime SBP SD: 13.6 mmHg, Nighttime: 11.2 +/- 4.1

**Mayer waves:**
- Frequency: ~0.1 Hz
- Amplitude: < 5 mmHg (rest), up to 20 mmHg (sympathoexcitation)
- Source: Julien 2006

**Baroreflex sensitivity by age:**
- Young (20-28y): 18.1 +/- 8.9 ms/mmHg
- Middle (40-59y): 10.7 +/- 1.2 ms/mmHg
- Elderly (60-77y): 6.0 +/- 0.6 ms/mmHg
- Source: La Rovere et al. PMC6931942

**Baroreflex phase:**
- HF (respiratory): -30 degrees (supine)
- LF (0.1 Hz): -54 degrees
- Parasympathetic latency: 200-600 ms
- Sympathetic latency: 2-3 seconds
- Tilt reduces BRS by 53-63%

## B. SpO2

**Standards:**
- ISO 80601-2-61:2025 FDIS: Arms <= 3.0% over 70-100% SaO2
- Averaging window: 2-16 seconds (most common 3s or 8s)

**Biases:**
- Skin pigmentation: light +/-0.35%, dark +0.6-5.4% (PMC10391744)
- Low perfusion: PI < 2.0 associated with increased bias (PMC11389527)

**Desaturation:**
- ODI normal: < 5 events/hour (PMC8889990)
- Artifact rejection: > 2%/second change threshold (PMC553999)

## C. Respiration

**Impedance pneumography:**
- Signal: deltaR = 0.2-5 Ohm p-p (normal ~1 Ohm)

**Variability:**
- Tidal volume CV%: 19-34% (mean 26.0+/-7.5%) (Loveridge et al. 1984)
- Respiratory rate CV%: 16-22% (PMC8339683)
- Sighs: ~12/hour, amplitude 2-5x tidal volume (Ramirez 2014)
- Emphysema: CV 43.2+/-13.0%
- Restrictive disease: CV 17.5+/-4.6%

**Cheyne-Stokes respiration:**
- Cycle: 45-90 s, crescendo-decrescendo pattern

## D. Temperature

**Circadian rhythm:**
- Model: `T(t) = mesor + amplitude * cos(2*pi*(t - acrophase)/24h)`
- Amplitude: 0.25-0.5 degC (peak-to-mesor) (PMC7678948)
- Nadir: ~04:00
- Peak: ~18:00

**Ultradian rhythms:**
- 1-2 hour stochastic oscillations (PMC5079224)
- Smaller amplitude than circadian

**Standards:**
- ISO 80601-2-56:2017: +/- 0.3 degC (lab accuracy)
- Digital resolution: +/- 0.1 degC

## E. Inter-Signal Coupling

| Coupling | Mechanism | Parameters |
|---|---|---|
| HR-BP (baroreflex) | BRS 13-23 ms/mmHg supine; BP leads HR by ~1.7s at LF | La Rovere, Bari et al. |
| HR-Respiration (RSA) | HR peaks during late inspiration; +/-3-8 bpm | Task Force 1996 |
| SpO2-Respiration | PaO2 oscillates ~10 mmHg at 12 bpm | Standard physiology |
| Heart-to-breath ratio | Typically integer ratios (4:1 or 5:1) | Literature |
| SpO2-HR | Desaturation triggers compensatory tachycardia | Standard physiology |
