# Long-term Memory

## Simulation Records

### [2026-04-25 20:07] mgipsim — Shanghai T1DM Subject 1007 (Patient A), Run 2
- **Modality:** CGM
- **Engine:** mgipsim v1.0.0
- **Subject:** 42yo female, T1DM, MDI therapy
  - Weight: 65.0 kg (scalar), Height: 162 cm, BMI: 24.8 kg/m²
  - HbA1c: 7.2%, Renal function: normal (category 1)
  - Activity: sedentary (running_duration=[0,0])
  - No SGLT2i
  - Diet: low-carb East Asian (~60-100 g/day total carbs)
- **Insulin regimen:** Novolin R 5 IU pre-meal x3 + glargine 6 IU at 21:00 (MDI, no pump)
- **Key parameters:**
  - model_name: T1DM.ExtHovorka
  - controller_name: OpenLoop
  - days: 1, sampling_time: 1.0 min, random_seed: 1007
  - carb_insulin_ratio: 14.0 g/U
  - correction_bolus (ISF): 45.0 mg/dL/U
  - bolus_multiplier: 1.0, basal_multiplier: 1.0
  - resting_heart_rate: 68 bpm
  - sglt2i_dose_magnitude: 0
  - Meal windows: breakfast [465,540], lunch [675,780], pm_snack [870,930], dinner [1065,1260] min from midnight
  - meal_duration: [30,60], snack_duration: [5,10]
  - solver_name: RK4
- **Simulation results:**
  - blood_glucose: min=77.8, max=202.4, mean=122.6, std=28.0 mg/dL
  - 1440 samples (1-min resolution, 24h)
  - No hypoglycemia; mild postprandial peaks; ~85-90% estimated TIR
- **Output file:** /Users/a1234567/Sensor/SensorSim/outputs/cgm_raw/mgipsim_20260425_160653.json
- **Param record:** agents/simulator/workspace/param_history/mgipsim/20260425_200711_bf9dfc.json
- **Reflection:** PASSED (5/5 checks)
- **Realism concern:** Default main-meal carb ranges (80-120 g) exceed patient's stated 20-30 g per meal; engine does not expose per-meal carb range overrides for breakfast/lunch/dinner in validated params
- **Differentiation from prior run (seed 402, age 38):** seed=1007, scalar weight=65 kg, age=42, CIR=14, ISF=45, tightened meal windows

### [2026-04-25 03:00] mgipsim — Shanghai T1DM Subject 1007 (Patient A), Run 1
- **Subject:** 38yo female, T1DM, MDI (Novolin R 5 IU pre-meal + glargine 6 IU at 21:00)
- **Key params:** days=1, controller_name=OpenLoop, model_name=T1DM.ExtHovorka, age=38, sex=female, conditions=['Type 1 Diabetes Mellitus', 'Normal renal function'], activity_level=sedentary, random_seed=402 (default)
- **Reflection:** PASSED

## Engine Knowledge

### mgipsim v1.0.0
- **Modality:** CGM (T1DM glucose-insulin metabolism simulator)
- **Models:** T1DM.ExtHovorka (full-featured, default), T1DM.IVP (intravenous glucose test)
- **Controllers:** OpenLoop (MDI), SAPT (sensor-augmented pump), HCL0 (MPC closed-loop, ExtHovorka only), StochasticOpenLoop (ExtHovorka only)
- **Key parameter groups:** simulation, cohort, demographic_override, meals, meals_multiscale (multi_scale=true only), insulin, activity, drug, controller
- **Notable constraints:**
  - patient_names overrides all demographic_override params (loads from Patient_*.json)
  - body_weight scalar overrides body_weight_range
  - Default main-meal carb ranges (80-120 g) cannot be overridden per-meal in standard validated params
  - sglt2i not wired into main pipeline (non-zero values stored but don't affect glucose)
  - running_duration=[0,0] disables exercise
  - Required reflection checks: meal_timing, carb_amounts, insulin_regimen, weight_age_consistency, simulation_duration
- **Output signals:** blood_glucose, state_s1/s2, state_i, state_x1/x2/x3, state_q1/q2, state_ig, state_d1/d2 slow/fast, state_ee (fast/highintensity/longeffect)
- **Output directory pattern:** /Users/a1234567/Sensor/SensorSim/outputs/cgm_raw/
- **Output format:** JSON
