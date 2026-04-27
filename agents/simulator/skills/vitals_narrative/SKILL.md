# Vitals / pulse Narrative Reference

Reference ranges for describing ECG / vitals / COPD / arrhythmia scenarios.
Cite only what matches the parameter set; do not introduce facts outside
the provided params.

## Heart Rate (bpm)
| Population        | Normal | Bradycardia | Tachycardia |
|-------------------|--------|-------------|-------------|
| Young adult 18–40 | 60–80  | <60         | >100        |
| Middle 40–65      | 65–85  | <60         | >100        |
| Elderly >65       | 60–90  | <55         | >100        |
| Athletes          | 40–60  | <40         | >100        |

## Blood Pressure (mmHg)
| Category     | Systolic | Diastolic |
|--------------|----------|-----------|
| Normal       | <120     | <80       |
| Elevated     | 120–129  | <80       |
| Stage 1 HTN  | 130–139  | 80–89     |
| Stage 2 HTN  | ≥140     | ≥90       |
| Hypotension  | <90      | <60       |

## SpO2 (%)
- Normal 95–100; mild hypoxemia 90–94; moderate 85–89; severe <85.
- COPD baseline often 88–92.

## Respiration (breaths/min)
- Adult normal 12–20; athlete at rest 8–14; tachypnea 20–30+.

## COPD Exacerbation
- Baseline SpO2 88–92; during exacerbation drops to 82–88.
- RR rises to 24–32, HR to 90–120.
- Map `bronchitis_severity` ≈ 0.3–0.7 for moderate episodes.

## Hemorrhage Classes
- Class I (<750 mL): HR slight ↑, BP maintained.
- Class II (750–1500 mL): HR 100–120, BP mildly ↓.
- Class III (1500–2000 mL): HR >120, significant ↓BP, SpO2 may ↓.
- Class IV (>2000 mL): HR >140, severe hypotension.

## Duration Guidelines
- Short episode (arrhythmia onset, drug bolus): 30–60 s.
- Exercise test (6-min walk): ~360 s.
- Ward monitoring: 600–3600 s.
- Full resuscitation scenario: 120–300 s.
