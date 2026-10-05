# SensorSim

LLM-driven sensor-data simulation framework. Two collaborative agents generate and refine realistic signals across biomedical modalities — CGM (continuous glucose monitoring), EMG (electromyography), multi-channel vital signs, synthetic ECG + PPG waveforms, wearable IMU — and an ambient-sensing modality (household activity / smart-home sensor traces).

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
│   ├── utu_biosignal/              #   ECG + PPG — vendored UTU synthetic biosignal framework (MIT) + NSTDB artifacts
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
| **utu_biosignal** | ECG + PPG (`ecg_ppg`; also routes `ecg`, `ppg`) | `ecg`, `ppg` (normalized a.u., shared beat intervals), `*_wave_label`, `*_noise_amplitude_trace`, `*_artifact_amplitude_trace` | UTU framework_for_synthetic_biosignals (Karhinoja et al., arXiv:2408.16291) + MIT-BIH NSTDB artifacts; see `engines/utu_biosignal/PROVENANCE.md` |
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

### Batch generation workflow (simulator only)

The simulator runs LLM work at two granularities:

```bash
# 1. Once per job / per query: planner + primer + verification + consolidation.
#    The planner reads the query and the full schema (units, descriptions,
#    hints, dependencies) and lists the CROSS-PARAMETER constraints worth
#    researching (single-parameter ranges are the schema's job). The primer
#    researches each planned constraint and writes it with `append_constraint`:
#    an executable predicate over schema parameter names in schema units
#    (e.g. `basal_rate * 24 <= 1.2 * total_daily_basal`), a derivation (unit
#    conversions, slack) and a verbatim evidence quote. The tool rejects
#    predicates that are always true / always false inside the schema box,
#    unknown parameter names, and numbers that neither the quote nor the
#    derivation states. Python evaluates HARD predicates on every candidate
#    at Stage 5 (`constraint_rejected`) and after every reviser patch; SOFT
#    predicates (sourced norms) are advisory: Stage 5 counts their violations
#    and finalize hands each violating candidate to the reviser first, with
#    the predicate's evaluated operands, for up to two rounds before the
#    critic runs. The LLM filter / critic may not reject on an enforced or
#    advisory rule (downgraded).
#    SCENARIO constraints: a requirement the query itself states ("one
#    running or cycling session", "healthy adults at rest") needs no
#    literature: the planner lists it with `source: query`, the primer writes
#    it with citation "query" and the phrase copied verbatim from the query
#    as evidence (it may narrow a single parameter). Such constraints live in
#    memory/<engine>/query_constraints/<query fingerprint>.md, are verified
#    against the query text (no fetch; the verifier judges whether the
#    predicate encodes exactly what the query demands) into
#    <fingerprint>.verified.md, and are enforced / shown to the LLM stages
#    ONLY for batches with that same query, never for other scenarios on
#    the engine.
#    bank_synth (Stage 3) is shown the batch's constraints too: pools must
#    satisfy single-parameter HARD rules, and parameters tied by a rule are
#    emitted as ONE joint pool ("p1+p2": [{p1, p2}, ...]) that the sampler
#    draws as a unit; Python drops pool entries a HARD rule can judge on
#    their own before sampling (stats: bank_dropped_by_constraint).
#    For plain-text rules the primer researches the physiology behind each schema item
#    (literature_search: Europe PMC / PubMed / OpenAlex / arXiv abstracts;
#    fetch_source: PMC full text, open-access / arXiv PDFs (pypdf), publisher
#    HTML, with keyword focus and an Anthropic server-side web_fetch fallback;
#    web_research: server-side web search + web_fetch that opens the pages /
#    PDFs it finds and returns verbatim cited sentences; web_search with
#    Wikipedia fallback). It may only append [HARD] numeric rules whose
#    citation names a source retrieved in this run AND whose `evidence` quote
#    occurs verbatim in that source's retrieved text and states every number
#    of the rule (one quote backs at most 2 sections); the engine's own
#    paper/repo is blocked as a source. Budgets
#    (primer_search_budget / primer_fetch_budget) are enforced by the tools.
#    The verifier then re-checks every bullet against its cited source and may
#    open the source itself (server web_fetch, PDFs included) before judging;
#    for constraints it also judges the derivation (units, mapping) and drops
#    the constraint when it does not follow from the source:
#    supported -> kept, partial -> [SOFT], else dropped: dropped bullets are
#    moved from MEMORY.md to MEMORY.rejected.md with the reason
#    (MEMORY.verified.md is the surviving view).
#    Consolidation rewrites the verified view -> MEMORY.compiled.md with
#    [HARD]/[SOFT] tags. Optional: `unpaywall_email` enables open-access PDF
#    lookup for DOIs without a PMC version.
uv run python -m agents.simulator prime --modality ecg_ppg --query "$QUERY" --config config_utu.yaml

# 2. Per batch: no primer LLM call. Refuses to start unless `prime` was run
#    for this exact query (memory/<engine>/primed/<fingerprint>.json);
#    --allow-unprimed overrides.
uv run python -m agents.simulator generate --modality ecg_ppg --n 100 --query "$QUERY" \
    --config config_utu.yaml --skip-primer --format npz_json [--narrator]
```

Per batch, filter / critic / reviser are single LLM calls: the engine schema and
the relevant memory sections (selected in Python from the candidates' present
schema items, plus every human-curated section from
`agents/simulator/memory/constraints/<engine>.md`) are injected as cached
system-prompt blocks, and the commit tool is forced. Only `[HARD]` rules and
curated constraints may cause REJECT / REVISE / FAIL. The reviser returns a
patch, execution starts per candidate as soon as it is finalized, narration
(Stage 7b) is optional and batched, and params_history dedup uses an
incremental `_index.json`. `full-batch-utu.slurm` / `full-batch-fixpost.slurm`
run `prime` once and then `N_WORKERS` parallel `generate --skip-primer` loops.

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
    model: anthropic/claude-sonnet-5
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
