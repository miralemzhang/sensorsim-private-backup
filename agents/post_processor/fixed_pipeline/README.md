# Fixed Pipeline — deterministic simulator post-processing

The `fixed_pipeline` package is the **LLM-free counterpart** to the
`post_processor` agent. Instead of an LLM orchestrator deciding which
realism modifications to apply, each *virtual engine* has a hand-authored,
**deterministic** recipe of the same literature-grounded transforms.

Same input + same `master_seed` + same recipe ⇒ **bit-identical** output
signals.

## Why this exists

The agent (`agents/post_processor`) profiles each trace, compares it to
real-world cohort priors, and lets an LLM choose modifications one at a time.
That is great for exploration but is non-deterministic and costs API calls.
For reproducible dataset generation (e.g. building a sim→real training
corpus) you want a fixed, auditable transform chain. That is this package.

It does **not** re-implement any signal math — it reuses the exact functions
in `agent/tools/signal_modifier.py` (Vettoretti AR(2) CGM noise, FreeStyle
Libre-H calibration drift, interstitial sensor lag, dawn phenomenon, OU
baseline drift, …) so both paths stay on one citable source of truth.

## Layout

```
fixed_pipeline/
  __init__.py          process_file(), get_pipeline(), registry re-exports
  cli.py / __main__.py command-line interface (run | batch | list)
  registry.py          engine name -> pipeline; detect_engine()
  core/                engine-agnostic framework
    base.py            Step, FixedPipeline (the run loop), PipelineResult
    transforms.py      thin adapters over signal_modifier (single source of truth)
    io.py              deterministic load/save (NO auto noise injection)
    metrics.py         before/after metric summaries (CGM: TIR/CV/MAGE/…)
    seeding.py         derive_seed(master, step, channel)
  engines/
    mgipsim/cgm.py     MgipsimCGMPipeline — the CGM recipe (implemented)
    _template/         copy-me starting point for a new engine (not registered)
```

## Usage

CLI (run from the SensorSim repo root):

```bash
# list engines, or show one engine's full recipe
uv run python -m agents.post_processor.fixed_pipeline list
uv run python -m agents.post_processor.fixed_pipeline list --engine mgipsim

# process one file (engine auto-detected from metadata if --engine omitted)
uv run python -m agents.post_processor.fixed_pipeline run \
    -i test/e2e_output/mgipsim/engine_output.json \
    -o processed/mgipsim_cgm.npz --seed 42 --format both

# process a directory tree
uv run python -m agents.post_processor.fixed_pipeline batch \
    --input-dir simulated_result/ --output-dir processed/ --seed 42
```

Programmatic:

```python
from agents.post_processor.fixed_pipeline import process_file
result = process_file("…/engine_output.json", output_path="out.npz",
                      engine="mgipsim", master_seed=42)
print(result.text_report())          # before/after TIR, CV, MAGE, warnings
```

## The mgipsim CGM recipe

py-mgipsim emits a clean `blood_glucose` trace (mg/dL, 5-min grid) plus
internal `state_*` channels (left untouched). The recipe applies, in
physical-acquisition order (true glucose → what the sensor reports):

| # | step | on by default | what it adds |
|---|------|:---:|---|
| 1 | `add_baseline_drift`    | ❌ | OU slow baseline wander (off: a single OU path shifts the level, not just the shape) |
| 2 | `add_dawn_phenomenon`   | ✅ | pre-waking cortisol/GH rise (`prevalence=1.0`) |
| 3 | `add_circadian`         | ✅ | smooth 24-h cosinor (~10 mg/dL) |
| 4 | `sensor_lag`            | ✅ | interstitial diffusion delay (τ=3.78 min) |
| 5 | `calibration_drift_cgm` | ✅ | Libre-H gain/offset bias |
| 6 | `ar_cgm`                | ✅ | Vettoretti AR(2) sensor noise |
| 7 | `quantization`          | ✅ | 1 mg/dL ADC step |
| 8–11 | `gaussian`, `sensitivity_drift`, `gain_offset`, `adjust_response_time` | ❌ | available but disabled (overlap a more specific step; e.g. enable `sensitivity_drift` for multi-day traces) |

Every CGM-applicable method from the agent is present in the catalog; the
default `enabled` flags pick the non-redundant, best-grounded subset. Edit
`engines/mgipsim/cgm.py` to change params or toggle steps.

### Notes / tunables
- **Hard floor.** Every step ends with the agent's physiological clamp
  (CGM floor 35 mg/dL, no upper cap), so stacking can't produce impossible
  values.
- **Baseline-drift is off by default.** A single OU realization has a
  nonzero sample mean, so `add_baseline_drift` shifts the *level*
  (~10 mg/dL), not just the shape. It is disabled in the default recipe;
  re-enable it in `engines/mgipsim/cgm.py` (and lower `amplitude_mgdl`) if
  you want it back.
- **Determinism.** Deterministic steps (circadian, sensor_lag,
  quantization) log `seed=None`; stochastic steps log a stable per-step
  seed derived from `(master_seed, step, channel)`. Reordering/adding a step
  does not perturb the others' noise.
- **No load-time noise.** Unlike the agent's `LoadSimulationTool`, this
  loader does **not** auto-inject AR(2) noise — `ar_cgm` is an explicit,
  seeded step instead.

## Adding a new virtual engine

1. `cp -r engines/_template engines/<name>`
2. In `engines/<name>/pipeline.py`: rename the class, set `engine`,
   `description`, `target_signal_types`, and fill `build_steps()` with
   `Step(...)` entries referencing transforms from `core.transforms`.
3. Register it in `registry.py` (`ENGINE_PIPELINES["<name>"] = <Class>`),
   and optionally extend `detect_engine()` for auto-routing.
4. If the engine needs a transform not yet adapted, add a wrapper in
   `core/transforms.py` over the upstream `signal_modifier` method (do not
   re-implement the math).
```
