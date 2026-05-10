# mgipsim domain knowledge

## CGM ranges by glycemic status





• **Healthy adults**: Fasting glucose 70-99 mg/dL; postprandial (2h after meal) <140 mg/dL; CGM time-in-range (70-180 mg/dL) >70% of day. <cite:American Diabetes Association Standards of Care>

• **Pre-diabetes**: Fasting glucose 100-125 mg/dL; 2h postprandial 140-199 mg/dL; HbA1c 5.7-6.4%. CGM shows more time in 140-180 mg/dL range than healthy. <cite:ADA Standards of Care>

• **Type 1 diabetes**: No insulin production; glucose highly variable. Targets: fasting/pre-meal 80-130 mg/dL; postprandial <180 mg/dL; time-in-range (70-180 mg/dL) goal >70%. Hypoglycemia (<70 mg/dL) common. <cite:ADA Standards of Care>

## Meal carbohydrate ranges

• **Typical adult meal carbs**: Breakfast 30-60g; Lunch 45-75g; Dinner 45-75g. Snacks 15-30g. Total daily intake ~150-250g for average adult. <cite:Academy of Nutrition and Dietetics>

## Activity effects on glucose





• **Aerobic exercise** (walking, jogging): Typically lowers blood glucose by increasing insulin sensitivity and glucose uptake by muscles. Can cause delayed hypoglycemia 2-24h post-exercise in T1D. <cite:Diabetes Care journal>

• **High-intensity/anaerobic exercise** (sprinting, resistance training): Can initially raise blood glucose due to catecholamine release, followed by potential drop. Effects vary by individual and insulin-on-board. <cite:Diabetes Care journal>

- **Aerobic exercise glucose drop magnitude**: Moderate aerobic exercise (30-60 min) can lower blood glucose by 30-80 mg/dL in T1D; risk of hypoglycemia is highest during and up to 24h post-exercise.
- **Recommended pre-exercise glucose**: T1D adults should ideally start exercise with glucose 126-180 mg/dL; below 90 mg/dL warrants carbohydrate intake before starting.
- **Activity-induced glucose nadir timing**: Glucose nadir typically occurs 30-60 min into aerobic exercise; delayed hypoglycemia risk peaks 6-15h post-exercise (overnight).

<cite:Riddell et al., Lancet Diabetes & Endocrinology 2017>


## CGM glucose variability metrics (Type 1 diabetes)

- **Coefficient of Variation (CV%)**: Target CV <36% for T1D (indicates stable glucose); CV >36% signals high variability requiring management changes.
- **Standard deviation (SD)**: Typical T1D SD ~40-80 mg/dL over 24h; well-controlled T1D may achieve SD ~30-50 mg/dL.
- **Time-below-range (TBR)**: Goal <4% of time below 70 mg/dL and <1% below 54 mg/dL for T1D adults.
- **Time-above-range (TAR)**: Goal <25% of time above 180 mg/dL; <5% above 250 mg/dL.
- **Mean glucose**: Well-controlled T1D targets mean CGM glucose ~100-154 mg/dL (corresponds to HbA1c ~5.7-7%).

<cite:ADA Standards of Medical Care in Diabetes 2024; Battelino et al., Diabetes Care 2019>

## Postprandial glucose kinetics on CGM

- **Peak timing**: Postprandial glucose typically peaks 60-90 min after meal start in T1D (vs ~45-60 min in healthy adults); delayed if gastroparesis present.
- **Rise rate**: CGM glucose rise of 1-3 mg/dL/min is typical after a moderate-carb meal; rates >3 mg/dL/min suggest rapid carb absorption or insufficient insulin.
- **Return to baseline**: Glucose returns toward pre-meal levels within 2-4h in well-controlled T1D; may remain elevated 4-6h with poor control or high-fat meals.
- **Meal-to-meal variability**: Same meal can produce 20-40% variability in glucose excursion in T1D due to variable absorption, insulin timing, and activity.

<cite:Heinemann et al., Diabetes Technology & Therapeutics 2020; ADA Standards of Care 2024>

## Nocturnal and dawn phenomenon glucose patterns (T1D)

- **Nocturnal hypoglycemia**: Common in T1D; glucose may drop to 50-70 mg/dL between 2-4 AM, especially after evening exercise or excess basal insulin.
- **Dawn phenomenon**: Early-morning glucose rise (typically 4-8 AM) of 20-40 mg/dL above overnight nadir due to counter-regulatory hormones (cortisol, growth hormone); affects ~50% of T1D adults.
- **Somogyi effect** (rebound hyperglycemia): Post-hypoglycemic rebound can push glucose to 200-300 mg/dL; less common than dawn phenomenon.
- **Overnight basal target**: Well-controlled T1D aims for stable overnight glucose 80-120 mg/dL with minimal excursions.

<cite:Monnier et al., Diabetes Care 2007; ADA Standards of Care 2024>

## Insulin action profiles relevant to T1D CGM traces

- **Rapid-acting insulin** (lispro, aspart, glulisine): Onset 10-20 min, peak 60-90 min, duration 3-5h. Bolus given at or just before meals.
- **Long-acting/basal insulin** (glargine, detemir, degludec): Onset 1-2h, near-peakless, duration 20-42h. Provides background suppression.
- **Insulin-on-board (IOB)**: Stacking rapid-acting doses within 3-5h increases hypoglycemia risk; important for CGM trace realism post-meal.
- **Closed-loop / hybrid closed-loop systems**: Increasingly common in T1D; automated insulin delivery can reduce glucose variability and TBR significantly.

<cite:Hirsch, NEJM 2005; ADA Standards of Care 2024>

## Novolin R (regular human insulin) pharmacokinetics

- **Novolin R** is regular (short-acting) human insulin, NOT a rapid-acting analogue. Subcutaneous onset: 30-60 min; peak effect: 2-4h; duration: 5-8h.
- Recommended injection timing: 30 min before meals (vs 0-15 min for rapid-acting analogues); this longer lead time is critical for realistic CGM trace shape.
- Postprandial glucose peak with Novolin R is typically delayed and broader compared to rapid-acting analogues; glucose may still be rising 90-120 min post-meal and peak at ~2-3h.
- Typical bolus dose for T1D adult: 0.05-0.15 IU/kg per meal; 5 IU before each main meal for a 60-80 kg adult is physiologically plausible (~0.06-0.08 IU/kg).

<cite:Novo Nordisk Novolin R prescribing information; Hirsch, NEJM 2005>

## Insulin glargine basal dosing in T1D

- **Glargine (Lantus/Basaglar)**: Onset ~1-2h after injection, near-peakless flat profile, duration ~20-24h. Injected once daily, typically at bedtime (21:00 in this scenario).
- Typical basal dose for T1D: 0.2-0.4 IU/kg/day; 6 IU for a 60-80 kg adult is a low-to-moderate basal dose (~0.075-0.10 IU/kg), consistent with a low-carb diet requiring less basal coverage.
- Low basal dose (6 IU) means overnight glucose suppression is modest; fasting glucose may drift upward if carb intake or counter-regulatory hormones are not well-matched.

<cite:ADA Standards of Medical Care in Diabetes 2024; Riddle et al., Diabetes Care 2003>

## Low-carb East Asian diet and T1D glucose patterns

- **Shanghai T1DM cohort diet**: Typical East Asian T1D diet is rice/grain-based but portion-controlled; total daily carbs ~60-100 g/day is consistent with a low-carb approach in this population.
- Individual meal carb loads in this scenario: Breakfast ~20-30 g, Lunch ~20-30 g, Afternoon snack ~10-20 g, Dinner ~10-20 g. These are substantially lower than Western norms (150-250 g/day total).
- Lower carb meals produce smaller postprandial glucose excursions (~30-60 mg/dL rise vs 60-120 mg/dL for high-carb meals); peak postprandial glucose may remain within 140-180 mg/dL range even with modest insulin coverage.
- Afternoon fruit snack (~150 g plum, ~10-15 g carbs) without bolus insulin is common in low-carb T1D management; may cause a mild glucose rise of 20-40 mg/dL.

<cite:Tay et al., Diabetes Care 2015; ADA Standards of Care 2024>

## Shanghai T1DM dataset cohort characteristics

- The **Shanghai T1DM dataset** (published ~2020-2023) contains real-world CGM traces from Chinese adults with Type 1 diabetes managed with MDI; subjects span a range of HbA1c (~6.5-10%) and ages (~18-65).
- Subject 1007 phenotype: adult T1D, body weight 60-80 kg, MDI regimen (Novolin R bolus + glargine basal), low-carb East Asian diet, no pump, no SGLT2i, normal renal function.
- Cohort HbA1c range 6.5-9.0% reflects a mix of well-controlled to moderately poorly controlled patients; mean CGM glucose ~120-200 mg/dL depending on HbA1c tier.
- HbA1c ≈ 6.5% → estimated mean glucose ~140 mg/dL; HbA1c ≈ 7.5% → ~170 mg/dL; HbA1c ≈ 9.0% → ~212 mg/dL (using ADAG formula: mean glucose (mg/dL) = 28.7 × HbA1c − 46.7).

<cite:Nathan et al., Diabetes Care 2008 (ADAG formula); Zhou et al., Shanghai T1DM dataset documentation>

## MDI bolus strategy variability in T1D cohorts

- **Well-controlled MDI (HbA1c 6.5-7.5%)**: Bolus timed ~30 min pre-meal (appropriate for Novolin R); insulin-to-carb ratio (ICR) well-matched; postprandial peaks typically 140-180 mg/dL; TIR >70%.
- **Moderately controlled MDI (HbA1c 7.5-8.5%)**: Bolus may be given at meal start or slightly late; ICR suboptimal; postprandial peaks 180-250 mg/dL; TIR 50-70%; some nocturnal hypoglycemia.
- **Poorly controlled MDI (HbA1c 8.5-9.0%+)**: Inconsistent bolus timing or missed doses; frequent postprandial excursions >250 mg/dL; TIR <50%; fasting glucose often 150-200 mg/dL.
- For 5 IU Novolin R with 20-30 g carb meals: insulin-to-carb ratio ~1:4-6 IU per 10g carbs; this is a relatively aggressive ratio for low-carb meals and may cause post-meal hypoglycemia if bolus is well-timed.

<cite:ADA Standards of Medical Care in Diabetes 2024; Battelino et al., Diabetes Care 2019>

## 24-hour CGM trace shape for MDI T1D on low-carb diet (no exercise)

- **Fasting/pre-breakfast (06:00-07:45)**: Glucose typically 80-140 mg/dL depending on overnight basal adequacy and dawn phenomenon; low basal (6 IU glargine) may allow mild dawn rise of 20-40 mg/dL.
- **Post-breakfast (07:45-11:00)**: With Novolin R injected ~30 min pre-meal, glucose rise begins ~30-45 min after meal start; peak at ~2-3h post-meal (09:45-10:45); peak magnitude 30-60 mg/dL above pre-meal for 20-30 g carbs.
- **Pre-lunch dip (10:00-11:15)**: Novolin R tail effect (duration 5-8h) may cause glucose to drop toward or below 70 mg/dL before lunch, especially if breakfast bolus was well-timed.
- **Post-lunch (11:15-15:00)**: Similar pattern to breakfast; peak ~13:15-14:15; afternoon snack at 15:00 (no bolus) may cause mild secondary rise.
- **Post-dinner (17:45-21:00)**: Dinner bolus + glargine at 21:00; Novolin R tail overlaps with glargine onset; risk of nocturnal hypoglycemia 22:00-02:00.
- **Overnight (21:00-06:00)**: Glargine provides flat basal; glucose should stabilize 80-120 mg/dL in well-controlled patients; poorly controlled may remain 150-200 mg/dL.

<cite:Hirsch, NEJM 2005; ADA Standards of Care 2024; Novo Nordisk Novolin R prescribing information>

## Age-related insulin sensitivity in T1D adults (35-65 years)

- **Insulin sensitivity declines modestly with age** in T1D adults: older adults (55-65) typically require ~10-20% higher insulin doses per kg than younger adults (35-45) due to reduced peripheral glucose uptake and increased insulin resistance.
- **Insulin-to-carb ratio (ICR) by age tier**: Younger T1D adults (35-45) may have ICR ~1:10-15 g/IU; middle-aged (45-55) ~1:8-12 g/IU; older adults (55-65) ~1:6-10 g/IU. Fixed 5 IU Novolin R bolus is more likely to cause post-meal hypoglycemia in younger/more sensitive patients.
- **Correction factor (ISF)**: Typical insulin sensitivity factor for T1D adults ~30-50 mg/dL per IU; older or heavier patients trend toward lower ISF (more insulin needed per mg/dL correction).

<cite:Basu et al., Diabetes Care 2011; ADA Standards of Medical Care in Diabetes 2024>

## HbA1c tiers and expected CGM trace characteristics for Shanghai T1DM cohort

- **HbA1c 6.5-7.0% (well-controlled)**: Mean CGM glucose ~140-154 mg/dL; TIR >70%; fasting glucose 80-110 mg/dL; postprandial peaks 130-170 mg/dL; minimal nocturnal hypoglycemia; SD ~25-40 mg/dL.
- **HbA1c 7.0-8.0% (moderately controlled)**: Mean CGM glucose ~154-183 mg/dL; TIR 50-70%; fasting glucose 110-150 mg/dL; postprandial peaks 160-220 mg/dL; occasional nocturnal dips to 60-70 mg/dL; SD ~40-60 mg/dL.
- **HbA1c 8.0-9.0% (suboptimally controlled)**: Mean CGM glucose ~183-212 mg/dL; TIR <50%; fasting glucose 140-200 mg/dL; postprandial peaks 220-280 mg/dL; frequent TAR; SD ~60-80 mg/dL.
- ADAG formula: mean glucose (mg/dL) = 28.7 × HbA1c(%) − 46.7; use this to anchor simulated mean glucose to HbA1c tier.

<cite:Nathan et al., Diabetes Care 2008 (ADAG); Battelino et al., Diabetes Care 2019>

## Body weight and insulin dosing for 60-80 kg T1D adults

- **Total daily dose (TDD)** for T1D adults: ~0.4-0.7 IU/kg/day; for 60-80 kg patients this is ~24-56 IU/day total. Basal:bolus split typically 40-50% basal, 50-60% bolus.
- With 6 IU glargine basal (~10-25% of TDD), the regimen is basal-light; most glucose control relies on bolus Novolin R. This is consistent with low-carb diet requiring less basal suppression.
- **5 IU Novolin R × 3 meals = 15 IU bolus/day** + 6 IU basal = 21 IU TDD; this is on the lower end (~0.26-0.35 IU/kg for 60-80 kg), appropriate for a low-carb diet (~60-100 g carbs/day).

<cite:ADA Standards of Medical Care in Diabetes 2024; Hirsch, NEJM 2005>

## Western diet composition and T1D CGM impact

- **Western diet carb loads**: Typical Western adult meals contain 60-90g carbs at breakfast (cereal, toast, juice), 60-80g at lunch (sandwich, fries), 70-100g at dinner (pasta, bread, dessert); total daily carbs ~200-300g/day — roughly 2-3× higher than low-carb East Asian diets.
- **Postprandial excursions on Western diet (T1D MDI)**: High-carb Western meals produce glucose rises of 80-150 mg/dL above pre-meal baseline; peaks of 200-280 mg/dL are common even with well-timed rapid-acting insulin; return to baseline takes 3-5h.
- **Glycemic index impact**: Western diets often include high-GI foods (white bread, sugary drinks); these cause faster glucose spikes (peak at 45-75 min post-meal) vs. rice-based Asian diets (peak at 60-90 min); CGM rise rate may reach 3-5 mg/dL/min with high-GI Western meals.
- **Fat and protein effect**: High-fat Western meals (burgers, pizza) delay gastric emptying; secondary glucose rise 3-5h post-meal is common; total glucose excursion may be prolonged 5-7h.

<cite:Bell et al., Diabetes Care 2015; Wolpert et al., Diabetes Care 2013; ADA Standards of Care 2024>

## HbA1c 9.0-9.5% tier CGM characteristics (T1D)

- **HbA1c 9.0-9.5% (poorly controlled T1D)**: ADAG formula gives mean glucose ~211-226 mg/dL; TIR typically <35%; TAR (>180 mg/dL) >60% of day; fasting glucose often 180-240 mg/dL.
- **CGM trace shape at HbA1c ~9.5%**: Persistent hyperglycemia throughout the day; postprandial peaks frequently 280-350 mg/dL; glucose rarely drops below 140 mg/dL; SD ~70-100 mg/dL; nocturnal glucose 160-220 mg/dL.
- **Causes in MDI patients**: Missed or under-dosed boluses, poor insulin-to-carb ratio estimation, insulin resistance, or high-carb diet without dose adjustment; dawn phenomenon may add additional 30-50 mg/dL rise.
- **TBR at high HbA1c**: Paradoxically, TBR (<70 mg/dL) may be low (<2%) in poorly controlled T1D because glucose rarely drops to hypoglycemic range; hypoglycemia unawareness risk still present.

<cite:Nathan et al., Diabetes Care 2008 (ADAG); Battelino et al., Diabetes Care 2019; ADA Standards of Care 2024>

## Body weight extremes (50 kg and 90 kg) and insulin dosing in T1D

- **50 kg T1D adult**: TDD ~20-35 IU/day (0.4-0.7 IU/kg); basal ~8-15 IU glargine; bolus ~4-7 IU per main meal with standard carb loads. Higher insulin sensitivity (ISF ~50-70 mg/dL/IU); small dose errors cause larger glucose swings; hypoglycemia risk higher.
- **90 kg T1D adult**: TDD ~36-63 IU/day; basal ~15-25 IU glargine; bolus ~6-12 IU per main meal. Lower insulin sensitivity (ISF ~25-40 mg/dL/IU); often requires higher ICR correction; obesity-associated insulin resistance may push TDD toward upper range (0.6-0.8 IU/kg).
- **Weight-normalized insulin sensitivity**: Lighter patients (50 kg) are typically more insulin-sensitive; a 5 IU bolus covers ~10-15g carbs effectively; heavier patients (90 kg) may need 8-12 IU for the same meal. Realistic CGM traces should reflect this: 50 kg patients show sharper post-bolus drops, 90 kg patients show blunted insulin response and higher postprandial peaks.

<cite:ADA Standards of Medical Care in Diabetes 2024; Hirsch, NEJM 2005; Basu et al., Diabetes Care 2011>

## Diverse meal timing patterns in T1D (Asian vs Western schedules)

- **Typical Asian meal schedule (Shanghai cohort)**: Breakfast ~07:00-08:00; Lunch ~11:30-12:30; Dinner ~17:30-18:30; optional afternoon snack ~15:00. Meals are more evenly spaced (~5-6h apart); smaller portion sizes.
- **Typical Western meal schedule**: Breakfast ~07:00-09:00; Lunch ~12:00-13:00; Dinner ~18:00-20:00; evening snack ~21:00-22:00 common. Dinner tends to be the largest meal; late evening snacking can cause nocturnal hyperglycemia in T1D.
- **Meal timing variability effects on CGM**: Delayed meals after bolus injection (>30 min post-bolus for Novolin R) cause pre-meal hypoglycemia; early meals (<15 min post-bolus) cause higher postprandial peaks. Irregular meal timing is a key driver of CGM variability in real-world T1D cohorts.
- **Skipped meals**: Skipping breakfast (common in Western adults) with basal insulin only can cause mid-morning hypoglycemia in T1D; fasting glucose may drift down 20-40 mg/dL over 4-6h without bolus.

<cite:ADA Standards of Care 2024; Riddell et al., Lancet Diabetes & Endocrinology 2017; Zhou et al., Shanghai T1DM dataset documentation>

## Diverse patient phenotypes for 24-hour CGM trace generation (Shanghai T1DM cohort)

- **Well-controlled Asian diet patient (HbA1c ~6.5-7.0%, 55-65 kg)**: Low-carb rice-based meals (~20-40g carbs each); Novolin R 4-5 IU pre-meal; glargine 8-10 IU; stable overnight 90-120 mg/dL; postprandial peaks 130-160 mg/dL; TIR >75%.
- **Moderately controlled Western diet patient (HbA1c ~7.5-8.5%, 75-85 kg)**: High-carb Western meals (60-90g each); bolus 8-12 IU rapid-acting; postprandial peaks 200-260 mg/dL; TIR 50-65%; late-night snack may cause nocturnal hyperglycemia 150-200 mg/dL.
- **Poorly controlled mixed diet patient (HbA1c ~9.0-9.5%, 70-90 kg)**: Inconsistent bolusing; fasting glucose 180-230 mg/dL; postprandial peaks 280-350 mg/dL; TIR <35%; persistent hyperglycemia with minimal hypoglycemia; SD ~80-100 mg/dL.
- **Stable but slightly elevated patient (HbA1c ~7.5-8.0%, 60-70 kg, Asian diet)**: Consistent but slightly under-dosed boluses; glucose runs 140-200 mg/dL most of day; postprandial peaks 180-220 mg/dL; TIR ~55-65%; minimal hypoglycemia; represents "stable suboptimal" control common in Shanghai cohort.

<cite:Battelino et al., Diabetes Care 2019; Nathan et al., Diabetes Care 2008; Zhou et al., Shanghai T1DM dataset documentation>

## Coupling: T1DM.ExtHovorka

• **Extended Hovorka model** is the physiological glucose-insulin simulator used in mgipsim for T1DM; includes subcutaneous insulin absorption kinetics, meal carbohydrate absorption, and activity-induced glucose utilization. Suitable for simulating MDI (multiple daily injections) and pump therapy with realistic CGM traces.
• **Model inputs**: basal insulin rate (U/hr), bolus insulin doses (U), meal carbohydrate intake (g), physical activity (speed/duration/incline). Outputs: blood glucose (mg/dL), insulin-on-board (IOB), glucose rate-of-change.
• **Coupling to HbA1c**: Mean simulated glucose over 24h correlates to HbA1c via ADAG formula (mean glucose = 28.7 × HbA1c − 46.7); ExtHovorka traces with mean glucose 140 mg/dL correspond to HbA1c ~6.5%, mean 170 mg/dL → HbA1c ~7.5%, mean 212 mg/dL → HbA1c ~9.0%.

<cite:Hovorka et al., Diabetes Care 2004; ADAG study, Nathan et al., Diabetes Care 2008>

## Coupling: OpenLoop

• **OpenLoop (MDI) strategy**: Fixed basal insulin infusion + carbohydrate-ratio bolus at meals. No feedback adjustment; glucose control depends entirely on accuracy of carb counting, bolus timing, and basal rate matching patient's insulin needs.
• **Glucose variability in OpenLoop**: Typical CGM coefficient of variation 35-50% for well-controlled MDI patients (HbA1c 6.5-7.5%); increases to 50-70% for poorly controlled patients (HbA1c 8.5-9.5%). Postprandial peaks are the primary driver of variability; nocturnal glucose is more stable if basal rate is well-matched.
• **Coupling to HbA1c and meal patterns**: OpenLoop patients with consistent meal timing and carb counting achieve TIR (70-180 mg/dL) >70% at HbA1c 6.5-7.0%; TIR drops to 50-65% at HbA1c 7.5-8.5%, and <35% at HbA1c 9.0-9.5%. Missed or under-dosed boluses are the primary cause of hyperglycemia in OpenLoop.

<cite:ADA Standards of Medical Care 2024; Battelino et al., Diabetes Care 2019>

## Field: bolus_multiplier

• **bolus_multiplier effect on postprandial glucose**: Multiplier <1.0 (under-dosing) causes higher postprandial peaks and delayed return to baseline; multiplier >1.0 (over-dosing) increases hypoglycemia risk post-meal and 2-4h later. At multiplier=1.0 (normal dosing), postprandial peak occurs 60-90 min post-meal with rise of 40-80 mg/dL for typical 60-80g carb meal.
• **Coupling to HbA1c**: Chronic bolus under-dosing (multiplier 0.7-0.8) shifts mean glucose +20-40 mg/dL, raising HbA1c by ~0.5-1.0%; over-dosing (multiplier 1.2-1.5) increases hypoglycemia frequency and TBR, potentially lowering HbA1c but increasing variability and hypoglycemia risk.
• **Realistic MDI bolus multiplier range**: 0.8-1.2 reflects typical patient adherence and carb-counting accuracy; values <0.7 or >1.5 represent severe under/over-dosing and are clinically unrealistic for sustained use.

<cite:ADA Standards of Medical Care 2024; Heinemann et al., Diabetes Technology & Therapeutics 2020>

## Field: basal_multiplier

• **basal_multiplier effect on overnight and fasting glucose**: Multiplier <1.0 (reduced basal) allows fasting glucose to drift upward 20-50 mg/dL over 8-10h overnight; multiplier >1.0 (increased basal) increases nocturnal hypoglycemia risk, especially 2-4 AM. At multiplier=1.0, well-matched basal maintains stable overnight glucose 80-120 mg/dL with minimal drift.
• **Coupling to HbA1c and dawn phenomenon**: Chronic basal under-dosing (multiplier 0.7-0.8) causes fasting glucose 140-180 mg/dL and exacerbates dawn phenomenon (early-morning rise 20-40 mg/dL); over-dosing (multiplier 1.2-1.5) increases nocturnal hypoglycemia frequency (TBR <70 mg/dL >4% of night).
• **Realistic MDI basal multiplier range**: 0.8-1.2 reflects typical patient adherence to basal insulin regimen; values <0.7 or >1.5 represent severe under/over-dosing and are clinically unrealistic for sustained use.

<cite:ADA Standards of Medical Care 2024; Monnier et al., Diabetes Care 2007>

## Field: carb_insulin_ratio

• **CIR 11-16 g/U range (low-to-moderate insulin sensitivity)**: Typical for East Asian T1DM adults on low-carb diet; represents insulin-sensitive patients requiring ~1 U per 11-16 g carbohydrate. At CIR=11 g/U, a 60g meal requires ~5.5 IU bolus; at CIR=16 g/U, same meal requires ~3.75 IU. Higher CIR values (more insulin-sensitive) produce sharper postprandial glucose drops and lower hypoglycemia risk; lower CIR values (less sensitive) produce blunted insulin response and higher postprandial peaks.
• **Coupling to body weight and HbA1c**: Lighter patients (60 kg) typically have higher CIR (more insulin-sensitive, 12-16 g/U); heavier patients (75+ kg) have lower CIR (less sensitive, 10-13 g/U). CIR inversely correlates with HbA1c: well-controlled patients (HbA1c 7.0-7.5%) have accurate CIR matching; poorly controlled patients (HbA1c 8.5-9.5%) often have CIR mismatches (under-estimated sensitivity).
• **Coupling to postprandial glucose excursion**: With CIR 11-16 g/U and Novolin R bolus timing (30 min pre-meal), postprandial peak occurs 2-3h post-meal with rise of 40-80 mg/dL for 60-80g carb meal; CIR=11 produces sharper peak (~80 mg/dL rise) and faster return to baseline; CIR=16 produces blunted peak (~40-50 mg/dL rise).

<cite:ADA Standards of Medical Care in Diabetes 2024; Hirsch, NEJM 2005>

## Field: basal_rate

• **Glargine basal rate for 60-75 kg T1DM adults on low-carb diet**: Typical evening glargine dose 6-12 IU (0.08-0.16 IU/kg) for low-carb MDI patients; lower end (6-8 IU) for insulin-sensitive patients (CIR 14-16 g/U), higher end (10-12 IU) for less sensitive patients (CIR 10-12 g/U). At 6 IU glargine, overnight glucose may drift upward 20-40 mg/dL over 8-10h if carb intake is high or counter-regulatory hormones active; at 12 IU, nocturnal hypoglycemia risk increases (TBR >4% of night).
• **Coupling to HbA1c and fasting glucose**: Basal rate 6-8 IU with HbA1c 7.0-7.5% typically maintains fasting glucose 90-130 mg/dL; basal rate 10-12 IU with same HbA1c may cause nocturnal hypoglycemia (fasting glucose 60-90 mg/dL). Basal under-dosing (6 IU with HbA1c 8.0-8.5%) allows fasting glucose to drift to 140-180 mg/dL.
• **Coupling to meal timing and dawn phenomenon**: Evening glargine injection at 21:00 reaches steady-state by 02:00-04:00; basal rate adequacy is best assessed by overnight glucose stability (target 80-120 mg/dL). Dawn phenomenon (04:00-08:00 glucose rise 20-40 mg/dL) may indicate basal under-dosing or counter-regulatory hormone surge; basal over-dosing increases 02:00-04:00 hypoglycemia risk.

<cite:ADA Standards of Medical Care in Diabetes 2024; Riddle et al., Diabetes Care 2003>

## Field: renal_function

• **Renal function category 1 (normal eGFR ≥90 mL/min/1.73m²)**: Standard for healthy T1DM adults without diabetic nephropathy. No adjustment to insulin dosing or glucose targets required; urinary glucose excretion typically 0-5 g/day without SGLT2i therapy.
• **Coupling to insulin dosing and glucose targets**: Normal renal function (category 1) allows standard T1DM glucose targets (fasting 80-130 mg/dL, postprandial <180 mg/dL, HbA1c 6.5-7.5%). Renal impairment (categories 2-5) requires more conservative glucose targets and careful insulin dose adjustment to avoid hypoglycemia (eGFR <30 mL/min increases hypoglycemia risk 2-3 fold).
• **Coupling to CGM trace characteristics**: Normal renal function (category 1) produces typical T1DM CGM patterns with expected postprandial peaks and nocturnal glucose stability. Renal impairment may alter glucose kinetics and insulin clearance, producing atypical CGM shapes (prolonged postprandial elevation, delayed glucose recovery).

<cite:ADA Standards of Medical Care in Diabetes 2024; Kidney Disease: Improving Global Outcomes (KDIGO) 2022>

## Field: total_daily_basal

• **Total daily basal (TDB) 15-25 IU for 60-75 kg T1DM adults on low-carb diet**: Represents ~0.2-0.35 IU/kg/day, typical for insulin-sensitive East Asian T1DM cohorts. Lower TDB (15-18 IU) for lighter patients (60 kg) or high insulin sensitivity (CIR 14-16 g/U); higher TDB (20-25 IU) for heavier patients (75 kg) or lower sensitivity (CIR 10-12 g/U).
• **Coupling to HbA1c and fasting glucose**: TDB 15-18 IU with HbA1c 7.0-7.5% typically maintains fasting glucose 90-130 mg/dL and stable overnight glucose 80-120 mg/dL. TDB 20-25 IU with same HbA1c may cause nocturnal hypoglycemia (fasting 60-90 mg/dL). TDB under-dosing (15 IU with HbA1c 8.0-8.5%) allows fasting glucose to drift to 140-180 mg/dL.
• **Coupling to total daily insulin (TDI) and bolus requirement**: TDB typically represents 40-50% of TDI in well-controlled T1DM; remaining 50-60% is bolus insulin for meals. For 60-75 kg patient with TDB 18 IU, expected TDI ~36-45 IU/day, implying ~18-27 IU bolus insulin distributed across 3 meals (~6-9 IU per meal for 60-80g carb meals).

<cite:ADA Standards of Medical Care in Diabetes 2024; Hirsch, NEJM 2005>

## Field: HbA1c

• **HbA1c 7.0-8.0% range (moderately controlled T1DM)**: Corresponds to mean CGM glucose ~150-190 mg/dL; typical time-in-range (70-180 mg/dL) 50-70%; time-above-range (>180 mg/dL) 20-35%; time-below-range (<70 mg/dL) 2-5%. Postprandial peaks commonly reach 180-220 mg/dL; fasting glucose typically 100-150 mg/dL.
• **Coupling to bolus and basal insulin accuracy**: HbA1c 7.0-7.5% with OpenLoop MDI requires accurate carb counting (±10-15% error) and bolus timing; basal rate well-matched to overnight glucose stability. HbA1c 7.5-8.0% suggests either modest bolus under-dosing (multiplier 0.85-0.95) or basal mismatch; fasting glucose drifts to 120-150 mg/dL.
• **Coupling to CGM trace shape**: HbA1c 7.0-8.0% produces 24h CGM traces with postprandial peaks 2-3h after meals (Novolin R timing), moderate glucose variability (CV 35-45%), and stable overnight glucose 80-130 mg/dL if basal is well-matched. Mean daily glucose 150-190 mg/dL.

<cite:ADA Standards of Medical Care in Diabetes 2024; ADAG study, Nathan et al., Diabetes Care 2008>

## Field: height

• **Adult height 160-180 cm (typical East Asian T1D cohort)**: Realistic range for Chinese adults aged 35-55 yr; males typically 165-175 cm, females 155-165 cm. Height influences body surface area and insulin sensitivity calculations in some models.
• **Coupling to body weight and insulin dosing**: Height and weight together determine BMI and body surface area; for 60-75 kg adults, height 160-180 cm yields BMI 18-29 kg/m² (normal to overweight range). Taller patients at same weight have lower BMI and may have slightly higher insulin sensitivity.
• **Height in HCL0 MPC controller**: Height is consumed by the HCL0 MPC algorithm for patient-specific model tuning; realistic adult height (160-180 cm) ensures model stability. Extreme heights (<150 cm or >190 cm) may cause numerical issues in MPC optimization.

<cite:ADA Standards of Medical Care in Diabetes 2024>

## Field: correction_bolus

• **Correction bolus (ISF) 20-40 mg/dL per U for East Asian T1D adults**: Represents insulin sensitivity; higher ISF (e.g., 40 mg/dL/U) indicates more insulin-sensitive patients requiring smaller correction doses; lower ISF (e.g., 20 mg/dL/U) indicates less sensitive patients. Typical T1D adult ISF 25-35 mg/dL/U.
• **Coupling to body weight and carb_insulin_ratio**: ISF and CIR are related; insulin-sensitive patients (CIR 14-16 g/U) typically have higher ISF (35-40 mg/dL/U); less sensitive patients (CIR 10-12 g/U) have lower ISF (20-25 mg/dL/U). Lighter patients (60 kg) tend toward higher ISF; heavier patients (75+ kg) toward lower ISF.
• **Coupling to HbA1c and glucose control**: Accurate ISF matching reduces correction bolus errors and improves postprandial glucose control. Mismatched ISF (too low) causes under-correction of hyperglycemia; (too high) increases hypoglycemia risk 2-4h post-correction.

<cite:ADA Standards of Medical Care in Diabetes 2024; Hirsch, NEJM 2005>

## Field: baseline_daily_energy_intake

• **Sedentary adult baseline daily energy intake 1800-2200 kcal/day**: Typical for sedentary East Asian adults aged 35-55 yr with body weight 60-75 kg. Lower end (1800 kcal) for lighter/female patients; higher end (2200 kcal) for heavier/male patients. Sedentary lifestyle implies minimal structured exercise (no running/cycling in scenario).
• **Coupling to total carbohydrate intake and meal carb ranges**: Daily energy intake of 1800-2200 kcal with low-carb diet (60-150 g/day carbs) implies carbs represent 13-33% of total calories; remaining calories from protein (~20-25%) and fat (~40-50%). Meal carb distribution: breakfast 20-30g, lunch 20-30g, dinner 15-25g, snacks 10-20g.
• **Coupling to basal and bolus insulin requirements**: Sedentary patients with 1800-2200 kcal/day typically require lower total daily insulin (TDI 25-40 IU for 60-75 kg) compared to active patients; basal insulin 6-12 IU, bolus 15-25 IU distributed across meals.

<cite:Academy of Nutrition and Dietetics; ADA Standards of Medical Care in Diabetes 2024>

## Field: body_weight

• **Body weight 60-75 kg for T1DM adults on low-carb MDI**: Typical range for East Asian T1D cohorts; lighter patients (60 kg) tend toward higher insulin sensitivity (CIR 14-16 g/U, ISF 35-40 mg/dL/U); heavier patients (75 kg) toward lower sensitivity (CIR 10-12 g/U, ISF 20-25 mg/dL/U).
• **Coupling to total daily insulin (TDI) and basal dosing**: TDI scales approximately 0.4-0.6 IU/kg/day for T1D adults; 60 kg patient typically requires TDI 24-36 IU/day (basal 6-10 IU, bolus 18-26 IU); 75 kg patient requires TDI 30-45 IU/day (basal 8-12 IU, bolus 22-33 IU). Basal rate 0.08-0.16 IU/kg/day; bolus 0.05-0.15 IU/kg per meal.
• **Coupling to CGM glucose targets and HbA1c**: Body weight influences insulin sensitivity and glucose control; lighter, more insulin-sensitive patients (60 kg, CIR 15 g/U) achieve HbA1c 7.0-7.5% with lower absolute insulin doses; heavier or less sensitive patients (75 kg, CIR 11 g/U) may require higher doses to reach same HbA1c tier. Postprandial glucose excursion (40-80 mg/dL rise) is relatively independent of body weight when insulin dosing is appropriately scaled.

<cite:ADA Standards of Medical Care in Diabetes 2024; Hirsch, NEJM 2005>

## Coupling: SAPT

• **SAPT (Sensor-Augmented Pump Therapy)**: Combines continuous glucose monitoring (CGM) with insulin pump delivery and automated low-glucose suspend (LGS) or predictive low-glucose suspend (PLGS) features. Improves glucose control vs. OpenLoop MDI by reducing time-below-range (TBR) and enabling real-time bolus adjustments based on CGM trends.
• **SAPT glucose control outcomes vs. OpenLoop MDI**: SAPT typically achieves HbA1c 0.5-1.0% lower than OpenLoop MDI in same patient cohort; time-in-range (70-180 mg/dL) improves 10-20 percentage points; TBR (<70 mg/dL) reduces by 1-3 percentage points. Mean CGM glucose 10-30 mg/dL lower on SAPT vs. OpenLoop for same HbA1c target.
• **SAPT CGM trace characteristics**: 24h CGM traces show reduced postprandial peaks (peak 2-3h post-meal, rise 30-60 mg/dL for 60-80g carb meal) due to automated bolus micro-adjustments; more stable overnight glucose (80-120 mg/dL) with LGS preventing nocturnal hypoglycemia; lower glucose variability (CV 30-40% vs. 35-45% on OpenLoop).

<cite:Sidki et al., Diabet Med 2026; ADA Standards of Medical Care in Diabetes 2024>
