# SensorSim

LLM-driven sensor-data simulation framework. Two collaborative agents generate and refine realistic signals across biomedical modalities — CGM (continuous glucose monitoring), EMG (electromyography), multi-channel vital signs, wearable IMU — and an ambient-sensing modality (household activity / smart-home sensor traces).

## Architecture

```
SensorSim/
├── config.yaml                     # Unified configuration (model, providers, per-agent overrides)
├── demo_cgm_pipeline.py            # End-to-end CGM demo: simulator -> post-processor -> viz
├── demo_household_pipeline.py      # End-to-end household-activity demo: narrative -> script -> sensors
├── engines/                        # Simulation engines
│   ├── mgipsim/                    #   CGM — T1DM glucose-insulin metabolism (py-mgipsim)
│   ├── neuromotion/                #   EMG — HD-sEMG from musculoskeletal model + BioMime GAN
│   ├── pulse/                      #   Vitals — Pulse Physiology Engine (8-channel cardiovascular)
│   ├── wimusim/                    #   IMU — wearable accel/gyro via WIMUSim B/D/P/H/E pipeline
│   └── virtualhome/                #   Household activity — VirtualHome evolving_graph + ambient-sensor layer
├── agents/
│   ├── simulator/                  # Agent 1: narrative + parameter generation + engine invocation
│   └── post_processor/             # Agent 2: realism enhancement (noise, drift, artifacts, dynamics)
└── outputs/                        # Demo output directory
```

## Engines

Each engine lives under `engines/` with a `PARAMETERS.json` schema and a unified `EngineRegistry` API.

| Engine | Modality | Signals | Source |
|--------|----------|---------|--------|
| **mgipsim** | CGM | `blood_glucose` + insulin/meal/exercise states | py-mgipsim (Extended Hovorka T1DM model) |
| **neuromotion** | EMG | `emg_rms`, `emg_center`, per-row SD signals (10x32 grid) | MSK model + motoneuron pool + BioMime GAN |
| **pulse** | Vital signs | `ecg_lead3`, `heart_rate`, `systolic_bp`, `diastolic_bp`, `spo2`, `respiration_rate`, `tidal_volume`, `core_temperature` | Pulse Physiology Engine (C++) |
| **wimusim** | IMU | per-IMU 3-axis `acc` / `gyro` (REALDISP topology) | WIMUSim B/D/P/H/E parameterization |
| **virtualhome** | Household activity | Binary smart-home sensors: PIR motion (`M_<room>`), door/contact (`D_<obj>_<room>`), appliance on/off (`A_<obj>_<room>`) | VirtualHome `evolving_graph` symbolic simulator + sensorization layer |

All engines are invoked uniformly via:

```python
from engines import EngineRegistry

result = EngineRegistry.run("pulse", {"duration_s": 60, "channels": ["ecg_lead3", "heart_rate"]})
result.save("output.json", format="json")
```

## Agents

### Simulator Agent (`agents/simulator/`)

Generates realistic simulation scenarios end-to-end:

1. Reads the target engine's `PARAMETERS.json` to understand available parameters
2. Searches medical literature (web) for physiologically grounded reference ranges
3. Composes a detailed subject narrative (demographics, conditions, activities)
4. Derives an engine-compatible parameter set with clinical rationale
5. Self-reflects on parameter realism via a structured checklist (must pass before engine runs)
6. Invokes the engine and saves the output
7. Persists the parameter record for future deduplication

```bash
python -m agents.simulator generate \
    --modality cgm \
    --query "Type 1 diabetic college student, 3-day monitoring with variable meal schedule"
```

### Post-Processor Agent (`agents/post_processor/`)

Enhances raw engine output to match real-world sensor characteristics:

- **Sensor noise**: validated AR(2) / pink / quantization / powerline models
- **Baseline drift**: linear, exponential, polynomial
- **Motion artifacts**: impulse-like transients at realistic rates
- **Physiological dynamics**: HRV (Task Force 1996), blood pressure variability, circadian patterns
- **Validation**: compares against built-in reference ranges and published clinical standards

```bash
python -m agents.post_processor process \
    --input simulated_result/pulse_20260414.json \
    --narrative "65yo male, resting cardiac monitoring" \
    --output processed/result.json
```

### Pipeline

Chain both agents in a single command:

```bash
python -m agents.simulator pipeline \
    --modality ecg_vitals \
    --query "28yo male athlete, HIIT training session" \
    --output-dir processed/
```

## Configuration

`config.yaml` at the project root provides unified configuration for both agents. Shared defaults are defined once; per-agent overrides only specify what differs.

```yaml
agents:
  defaults:
    model: anthropic/claude-sonnet-4-20250514
    provider: auto
    max_tokens: 4096
    context_window_tokens: 65536

  simulator:
    workspace: agents/simulator/workspace
    temperature: 0.4
    max_tool_iterations: 30

  post_processor:
    workspace: agents/post_processor/workspace
    temperature: 0.3
    max_tool_iterations: 40
    reasoning_effort: medium

providers:
  anthropic: {}          # reads ANTHROPIC_API_KEY from .env
  bedrock:
    aws_region_name: us-west-2
  vertex_ai:
    vertex_location: us-east5

tools:
  exec:
    timeout: 300
  web:
    search:
      provider: duckduckgo
```

LLM API keys are loaded from `.env` (see `.env.example` for the full list).

## Quick Start

### 1. Environment setup

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
# Clone and enter the project
cd SensorSim

# Install all dependencies (engines, agents, torch, etc.) in one step
uv sync

# Copy the env template and fill in your API key
cp .env.example .env
# Edit .env — at minimum set ANTHROPIC_API_KEY
```

### 2. Run the demo

`demo_cgm_pipeline.py` runs the full simulator -> post-processor pipeline for a 24-hour CGM trace and generates comparison plots:

```bash
uv run python demo_cgm_pipeline.py
```

This will:
- **Simulator agent** generates a realistic T1DM patient narrative, derives MGIPSim parameters with medical rationale, self-reflects, and runs a 24h simulation
- **Post-processor agent** loads the raw output, assesses realism gaps against clinical CGM references, applies sensor noise / drift / motion artifacts / physiological dynamics, and saves the enhanced result
- **Visualisation** produces three PNG files comparing raw vs. processed traces

Output is saved to `outputs/`:

```
outputs/
├── cgm_raw/
│   └── mgipsim_*.json              # Raw engine output
├── cgm_processed/
│   ├── cgm_24h_processed.json      # Realism-enhanced output
│   └── cgm_realism_assessment_report.md
├── cgm_raw_trace.png               # Raw CGM plot
├── cgm_processed_trace.png         # Enhanced CGM plot
└── cgm_comparison.png              # 3-panel comparison (raw / processed / overlay)
```

### 3. Use individual agents

```bash
# Simulator only
uv run python -m agents.simulator generate \
    --modality ecg_vitals \
    --channels ecg_lead3 heart_rate spo2 \
    --query "Elderly patient with COPD, hospital monitoring"

# Post-processor only
uv run python -m agents.post_processor process \
    --input outputs/cgm_raw/mgipsim_*.json \
    --narrative "28yo T1DM patient, 24h monitoring"

# Full pipeline
uv run python -m agents.simulator pipeline \
    --modality cgm \
    --query "Generate a realistic 24h CGM data for me"
```
