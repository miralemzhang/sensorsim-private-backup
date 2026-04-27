---
description: Vital signs narrative generation guidance — WHO/AHA norms by age/sex, clinical scenarios, drug effects
nanobot:
  always: false
---

# Vital Signs Narrative Generation Skill

## Normal Vital Sign Ranges by Age (Adult)

### Heart Rate (bpm)
| Population | Normal Range | Bradycardia | Tachycardia |
|-----------|-------------|-------------|-------------|
| Young adult (18–40) | 60–80 | <60 | >100 |
| Middle-aged (40–65) | 65–85 | <60 | >100 |
| Elderly (>65) | 60–90 | <55 | >100 |
| Athletes | 40–60 | <40 | >100 |

### Blood Pressure (mmHg)
| Category | Systolic | Diastolic |
|----------|----------|-----------|
| Normal | <120 | <80 |
| Elevated | 120–129 | <80 |
| Stage 1 HTN | 130–139 | 80–89 |
| Stage 2 HTN | ≥140 | ≥90 |
| Hypotension | <90 | <60 |
| Athletes | 100–120 | 60–75 |

### SpO2 (%)
- Normal: 95–100%
- Mild hypoxemia: 90–94%
- Moderate hypoxemia: 85–89%
- Severe hypoxemia: <85%
- COPD patients may baseline at 88–92%

### Respiration Rate (breaths/min)
- Normal adult: 12–20
- Athletes at rest: 8–14
- Mild tachypnea: 20–25
- Moderate tachypnea: 25–30

### Core Temperature (°C)
- Normal: 36.1–37.2
- Low-grade fever: 37.3–38.0
- Fever: 38.1–39.0
- High fever: >39.0
- Hypothermia: <35.0

## Pulse Engine State File Selection Guide
- StandardMale@0s.json / StandardFemale@0s.json: healthy baseline
- Bradycardic@0s.json: baseline HR ~50 bpm
- ExtremeMale@0s.json / ExtremeFemale@0s.json: edge-of-normal physiology
- Named patients (Carol, Cynthia, Gus, etc.): pre-configured clinical profiles

## Common Clinical Scenarios

### Exercise Response
- HR increase: proportional to intensity (0.0–1.0 maps to resting→max)
- Max HR estimate: 220 – age (rough guideline)
- BP: systolic rises 20–50 mmHg during moderate exercise
- SpO2: usually maintained >95% in healthy individuals
- RR: increases from 12–20 to 25–45 during vigorous exercise
- Temp: rises 0.5–1.5°C during sustained exercise

### Hemorrhage
- Mild (Class I, <750 mL): HR slightly elevated, BP maintained
- Moderate (Class II, 750–1500 mL): HR 100–120, BP drops slightly
- Severe (Class III, 1500–2000 mL): HR >120, BP drops significantly, SpO2 may drop
- Life-threatening (Class IV, >2000 mL): HR >140, severe hypotension

### COPD Exacerbation
- Baseline SpO2: 88–92%
- During exacerbation: SpO2 drops to 82–88%
- RR increases to 24–32
- HR increases to 90–120
- Use bronchitis_severity: 0.3–0.7 in Pulse conditions

### Arrhythmias (Pulse Engine)
Available rhythms: NormalSinus, SinusBradycardia, SinusTachycardia,
AtrialFibrillation, AtrialFlutter, StableVentricularTachycardia,
UnstableVentricularTachycardia, CoarseVentricularFibrillation,
FineVentricularFibrillation, Asystole, PulselessElectricalActivity

### Drug Effects on Vitals
- Beta-blockers: ↓HR, ↓BP
- Epinephrine: ↑HR, ↑BP, ↑RR
- Morphine: ↓RR, ↓BP, ↓HR slightly
- Albuterol: ↑HR slightly, bronchodilation

## Duration Guidelines
- Short episode (arrhythmia onset, drug bolus): 30–60 s
- Exercise test (6-min walk): 360 s
- Monitoring scenario (ward observation): 600–3600 s
- Full resuscitation scenario: 120–300 s
