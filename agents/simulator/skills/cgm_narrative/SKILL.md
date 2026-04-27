# CGM / mgipsim Narrative Reference

Reference data for writing one-paragraph academic descriptions of T1DM / CGM
scenarios. Quote only the numbers that match the parameter set; do not
invent scenario details not present in the params.

## Body Weight Norms
- Adult males: 60–100 kg typical (BMI-dependent)
- Adult females: 50–85 kg typical
- Children/adolescents: use age-appropriate growth charts
- Elderly (>65): often 55–90 kg with reduced muscle mass

## Glycemic Control Targets (ADA / ISPAD)
- Time in Range (TIR, 70–180 mg/dL): >70% for well-controlled T1DM
- Time Below Range (TBR, <70 mg/dL): <4%
- Mean glucose: ~154 mg/dL ≈ 7% HbA1c

## Insulin Regimen Types
- MDI (open-loop basal+bolus)
- CSII (pump)
- SAPT (pump + CGM with low-glucose suspend)
- HCL / Hybrid closed-loop (e.g. mgipsim `controller_name=HCL0`)

## Exercise Interaction
- Aerobic exercise generally lowers blood glucose.
- Post-exercise hypoglycemia risk window: 4–15 hours after moderate exercise.
- Walking 2–3 mph, jogging 4–5 mph, running 6–8 mph.

## Renal Function Scale (mgipsim)
- 1 = normal GFR (≥90), 2 = mild (60–89), 3 = moderate (30–59),
  4 = severe (15–29), 5 = failure (<15 or dialysis).
