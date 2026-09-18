# mgipsim domain knowledge

## Constraint: ISF vs ICR ratio (correction_bolus to carb_insulin_ratio)

- [SOFT] Insulin sensitivity factor (correction_bolus, mg/dL per U) and insulin-to-carb ratio (carb_insulin_ratio, g/U) are coupled: empirically ISF scales with ICR at a coefficient of 5.14, so a physiologically consistent pairing should keep correction_bolus/carb_insulin_ratio within a band around this empirical value (with the legacy 1800/500-rule ratio of 3.6 also inside the band).
  constraint: 2.0 <= correction_bolus/carb_insulin_ratio <= 6.5
  derivation: correction_bolus is ISF in mg/dL per U; carb_insulin_ratio is ICR in g/U. Empirical regression: ISF (mg/dL) = 5.14 x ICR (g/U), 95% CI 5.10-5.19, R2=0.95. The legacy 1800-rule/500-rule ratio (1800/500=3.6) is also widely used clinically. Bounds of 2.0 and 6.5 give generous slack (~35% below 3.6 and ~25% above 5.14) around the two anchor ratios.

<cite:PMC8957904 | evidence: "Linear regression analysis revealed that the ISF (in mg/dL) for any time of the day could be estimated as 5.14 × ICR for the same time of the day (coefficient = 5.14, 95% confidence interval: 5.10–5.19, R2 = 0.95, p ‹ 0.001).">

## Constraint: basal rate vs total daily basal (percent basal insulin)

- [SOFT] The basal insulin delivered per day (basal_rate*24) should represent roughly 0.3 to 0.5 (30-50%) of total_daily_basal, consistent with clinical percent-basal-insulin guidance for adults with T1DM on CSII.
  constraint: 0.3*total_daily_basal <= basal_rate*24 <= 0.5*total_daily_basal
  derivation: basal_rate is U/hr; multiplying by 24 gives U/day (daily basal insulin delivered). total_daily_basal (TDB, U/day) is the aggregate daily insulin dose, i.e. %BI = basal_rate*24/total_daily_basal. The cited guideline states the recommended %BI is 30-50% (0.3-0.5 fraction) of total daily insulin dose for all ages with T1DM; no additional slack applied since the 0.3-0.5 band itself is the recommended clinical range.

<cite:PMC6008663 | evidence: "The total BI dose is recommended to constitute 30–50% of the total daily insulin dose (DID) in all age groups of individuals with T1DM">
