# Simulator Architecture Index

This file is **no longer the single prompt** used by the simulator. Since
rev 2 of the multi-agent refactor, each sub-agent carries its own
`_SYSTEM_PROMPT` constant in Python so the prompts stay colocated with the
code that consumes them.

Authoritative role prompts live in:

- Scout — `agents/simulator/agent/sub_agents/scout.py`
- Researcher — `agents/simulator/agent/sub_agents/researcher.py`
- Narrator — `agents/simulator/agent/sub_agents/narrator.py`
- Parameterizer — `agents/simulator/agent/sub_agents/parameterizer.py`
- Critic — `agents/simulator/agent/sub_agents/critic.py`
- Executor — `agents/simulator/agent/sub_agents/executor.py`

High-level design, phase contracts, revision-loop rules, tool budgets, and
the Blackboard slot schemas are specified in:

- `plans/simulator_multi_agent_refactor_plan.md`

## Engine routing (deterministic, run before any LLM call)

- CGM / glucose / diabetes / insulin → mgipsim
- EMG / electromyography / muscle / forearm / grip → neuromotion
- ECG / vitals / heart rate / blood pressure / SpO2 / respiratory / temperature → pulse
- IMU / accelerometer / gyroscope / wearable / gait / HAR → wimusim
- household_activity / smart_home / ambient / ADL / PIR → virtualhome

Channel-to-engine mapping:

- `ecg_lead3`, `heart_rate`, `systolic_bp`, `diastolic_bp`, `spo2`,
  `respiration_rate`, `tidal_volume`, `core_temperature` → pulse
- `blood_glucose`, `state_*`, `input_*` → mgipsim
- `emg_rms`, `emg_center`, `emg_center_sd`, `emg_sd_row*_rms` → neuromotion
- `acc_*`, `gyro_*`, `imu_*` → wimusim
- `M_<room>`, `D_<obj>_<room>`, `A_<obj>_<room>` → virtualhome

When the incoming request already specifies `Engine: <name>`, the pre-LLM
resolver in `agent/engine_resolver.py` honours it verbatim — sub-agents
never override this decision.

## Where long-term memory lives

- `workspace/memory/MEMORY.md` — cross-run structured facts
- `workspace/memory/HISTORY.md` — cross-run grep-searchable log
- `workspace/param_history/{engine}/*.json` — dedup records
- `workspace/runs/{run_id}/blackboard.json` — per-run Blackboard snapshot
