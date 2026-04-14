---
description: CGM/T1DM narrative generation guidance — ADA dietary guidelines, insulin regimens, exercise-glucose interaction
nanobot:
  always: false
---

# CGM Narrative Generation Skill

## Dietary Guidelines (ADA Standards of Care 2024)
- Total daily carbohydrate intake for adults with T1DM: typically 130–300 g/day
- Recommended meal distribution: ~45-65% of total calories from carbohydrates
- Typical meal carb ranges:
  - Breakfast: 30–75 g (lighter) to 60–120 g (heavier)
  - Lunch: 45–90 g
  - Dinner: 60–120 g
  - Snacks: 10–30 g each

## Meal Timing Norms
- Breakfast: 06:00–09:00 (360–540 min from midnight)
- Lunch: 11:30–14:00 (690–840 min)
- Dinner: 17:30–20:00 (1050–1200 min)
- AM snack: 09:30–11:00 (570–660 min)
- PM snack: 14:30–17:00 (870–1020 min)
- Meal duration: 15–45 min typical, up to 60 min for social dining

## Insulin Regimen Types
- **Open-loop MDI**: Manual bolus + basal injections; most variable glycemia
- **Open-loop pump (CSII)**: Continuous subcutaneous insulin infusion
- **Sensor-augmented pump (SAPT)**: Pump + CGM with low-glucose suspend
- **Hybrid closed-loop (HCL)**: Automated basal adjustment, manual bolus
  - In mgipsim: controller_name="HCL0"

## Exercise-Glucose Interaction
- Aerobic exercise generally lowers blood glucose
- Post-exercise hypoglycemia risk: 4–15 hours after moderate exercise
- Running speed norms: walking 2–3 mph, jogging 4–5 mph, running 6–8 mph
- Exercise timing relative to meals matters: exercise 2+ hours after bolus is safer
- Cycling power norms: recreational 50–150 W, trained 150–300 W

## Glycemic Control Targets (ADA/ISPAD)
- Time in Range (TIR, 70–180 mg/dL): >70% for well-controlled T1DM
- Time Below Range (TBR, <70 mg/dL): <4%
- Time Above Range (TAR, >180 mg/dL): <25%
- Mean glucose: 154 mg/dL corresponds to ~7% HbA1c

## Body Weight Norms
- Adult males: 60–100 kg typical (BMI-dependent)
- Adult females: 50–85 kg typical
- Children/adolescents: use age-appropriate growth charts
- Elderly (>65): often 55–90 kg with reduced muscle mass

## Renal Function Scale (mgipsim)
- 1 = normal GFR (≥90 mL/min/1.73m²)
- 2 = mild (60–89)
- 3 = moderate (30–59)
- 4 = severe (15–29)
- 5 = failure (<15 or dialysis)
