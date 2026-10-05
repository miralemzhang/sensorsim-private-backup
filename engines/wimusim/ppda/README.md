# WIMUSim PPDA-D generation

Generate IMU data by using **PPDA's fitted Dynamics (D)** as the motion source
and letting *our* pipeline sample the remaining WIMUSim parameters
(**B**ody / **P**lacement / **H**ardware / **E**nvironment). This replaces the
registered `wimusim` engine's REALDISP clip library as the D source, while
keeping that engine completely untouched.

One real motion clip (D) + many random B/P/H/E draws → many synthetic IMU
streams (domain randomization).

## Layout

| File | Stage | Role |
|------|-------|------|
| `loader.py` | S1 | Load PPDA `wimusim_params/*.pkl` (dict layout for realdisp/realworld, `Optimizer.env` layout for mmfit). Installs the pybullet stub + CPU tensor map so the pickles load on any node. |
| `index.py` | S2 | Segment recordings into labelled, **native-rate** clips. realdisp & mmfit are split by their per-frame activity label (33 realdisp activities; 10 mmfit exercises via `mmfit_labels`); realworld is one clip per file. No resampling / length unification (deferred to preprocessing). |
| `clips.py` | S2 | **Single source of truth for the fixed representative clip per dataset** (`representative(ds)`), plus `motion_context_text()` — the authoritative MOTION CONTEXT block (real activity / native rate / full duration) that is injected into the agent so its validators + narrator judge/describe the actual motion. Both `run_agent` and `gen_from_params`/`viz` resolve their clip here, so the motion the agent reviewed == the motion generated. |
| `sampler.py` | S3 | Built-in scalar sampler (body scale, placement perturbation, acc/gyro noise & bias, gravity tilt) inside `PARAMETERS.json` ranges. Reproducible per seed. Used when no external (LLM) params are supplied. |
| `generator.py` | S4 | `WIMUSimPPDAEngine`: build B/P/H/E + PPDA-D → `WIMUSim.simulate()` → `SimulationResult`. `generate(..., params=...)` accepts externally-supplied (e.g. LLM) B/P/H/E. |
| `viz_ppda_d.py` | S5 | Conference-style figures (built-in sampler) under `figures/`. |
| `run_agent.py` | S6 | Drive the **real SensorSim simulator agent** (Stages 1-7) **once per dataset**, injecting that dataset's fixed-clip MOTION CONTEXT into `user_query` (so filter/critic/narrator see the real motion) and pinning the motion placeholder fields to the clip's real values. Dumps per-dataset `latest_<ds>.json` + `blackboard_<ds>_*.json` + a per-agent `trace_<ds>_*.json` (every LLM/tool call, tagged by agent). Reports per-stage timing + yield. |
| `adapter.py` | S6 | Map agent `final_params` (REALDISP schema keys) → `WIMUSimPPDAEngine` params, gating REALDISP-only `custom_B_overrides` / `loose_strap` per dataset. |
| `gen_from_params.py` | S8 | Stage-8 execute: load each `latest_<ds>.json`, apply every finalized param set to that dataset's fixed clip via `WIMUSimPPDAEngine`, write `generated/<ds>/cand*.npz`. Reports execute yield + throughput; purges stale npz so the output matches the current param set exactly. |
| `viz_ppda_llm.py` | S7 | Figure set where each draw uses a distinct **LLM candidate** from `latest_<ds>.json` on the shared fixed clip. Output under `figures_llm/`. |
| `full-batch-imu.slurm` | — | End-to-end SLURM job (repo root): run_agent (Stages 1-7) → gen_from_params (Stage 8) for all datasets, node-local scratch + auto-persist to the project tree. |

## One unified 12-link skeleton (all datasets)

Every dataset is rendered on the SAME skeleton + placement: realdisp's
`B_DEFAULT` (12-joint topology / segment lengths) + `P_DEFAULT` (12 sensors:
BACK,RUA,RLA,LUA,LLA,RT,RC,LT,LC + ROOT,RCL,LCL). PPDA contributes ONLY the
motion **D** — its fitted B/P are not used for realworld/mmfit.

| Dataset | D joints (fit) | 12-link render | B / P source | D → skeleton |
|---------|----------|-----------|--------------|--------------|
| realdisp | 12 | **12** | `realdisp.B_DEFAULT`/`P_DEFAULT` | exact (D is 12-link) |
| realworld | 20 | **12** | `realdisp.B_DEFAULT`/`P_DEFAULT` | direct map |
| mmfit | 20 | **12** | `realdisp.B_DEFAULT`/`P_DEFAULT` | direct map |

realworld/mmfit D carries all 12 link joints (incl. the right side PPDA infers
even from left/2-sensor rigs). Legs/pelvis share the exact parent topology so the
direct map is exact; the extra trunk `BELLY` node those datasets carry
(`CLAVICLE←BELLY` vs `CLAVICLE←PELVIS` here) is folded out — a small
near-constant arm-frame offset (~15–22°) that the per-joint SO(3) rotation aug
washes out at pretraining (advisor: "one set is enough, no retarget").

All datasets run with `dataset_name=None` (generic path): sampling rate is read
from D (25 Hz realdisp, 30 Hz realworld/mmfit) and P joints are validated
against the H3.6M joint→link dict, a superset covering all three.

## Usage

```bash
# self-checks (each stage is runnable standalone)
PYTHONPATH=SensorSim python -m engines.wimusim.ppda.loader
PYTHONPATH=SensorSim python -m engines.wimusim.ppda.index
PYTHONPATH=SensorSim python -m engines.wimusim.ppda.sampler
PYTHONPATH=SensorSim python -m engines.wimusim.ppda.generator

# generate all figures (built-in scalar sampler)
PYTHONPATH=SensorSim python -m engines.wimusim.ppda.viz_ppda_d
```

### LLM-sampled parameters (full agent)

The B/P/H/E parameters are sampled by the **real SensorSim simulator agent** —
the same 8-stage batch sampler CGM uses (LLM `bank_synth` pools → mechanical
sampling → LLM realism filter → LLM critic/reviser/narrator). We run Stages 1-7
to obtain the parameters, then Stage 8 is our `WIMUSimPPDAEngine` driven by
PPDA-D instead of the registered REALDISP engine.

**Fixed clip fed to the validator + narrator.** The agent runs **once per
dataset**. Before Stages 1-7 start, `run_agent` resolves that dataset's fixed
representative clip via `clips.representative(ds)` and appends its real
`MOTION CONTEXT` (activity / native rate / full duration) to `user_query`, so
filter, critic and narrator all reason about — and describe — the **actual**
motion the sample will be simulated on (not a random schema placeholder). The
schema-required motion fields are pinned to the clip's real values where
representable (realdisp `motion_activity_id`+`duration_s`; `sample_rate` is
schema-locked to 50 Hz so the true 25/30 Hz is conveyed via the context). Stage 8
(`gen_from_params`) then loads the **same** clip through the shared selector, so
the reviewed motion and the generated motion are guaranteed identical.

```bash
# requires: ANTHROPIC_API_KEY in SensorSim/.env; `pip install --user litellm`.
# NOTE: launch from engines/wimusim so `ppda` is importable, and set PYTHONPATH
# to the repo root so `config.yaml` (per-stage models) is loaded.
cd engines/wimusim

# Stages 1-7, per dataset → agent_runs/latest_<ds>.json (+ blackboard + trace).
PYTHONPATH=<repo_root> N_CANDIDATES=100 PPDA_DATASETS=realdisp,realworld,mmfit \
    python -m ppda.run_agent

# Stage 8: apply finalized params to each dataset's fixed clip → generated/<ds>/*.npz
PYTHONPATH=<repo_root> GEN_DATASETS=realdisp,realworld,mmfit \
    python -m ppda.gen_from_params

# Reproduce the 6 figures using the LLM params → figures_llm/.
PYTHONPATH=<repo_root> python -m ppda.viz_ppda_llm

# …or the whole thing as one SLURM job (from the repo root):
sbatch full-batch-imu.slurm
```

Per-agent logs: set `PPDA_TRACE=1` (default) to dump `agent_runs/trace_<ds>_*.json`
recording every LLM call's prompt + response and every tool call, tagged by
sub-agent (primer / bank_synth / filter / critic / reviser / narrator).

Diversity source (matches the CGM approach — the LLM only banks the *complex*
parameters, the mechanical sampler fills the rest):

- **realdisp**: `custom_B_overrides` phenotype pool (child → tall → broad, 11
  L/R-symmetric segments) + placement perturbation + `loose_strap`.
- **realworld / mmfit**: `custom_B_overrides` / `loose_strap` are REALDISP-only
  (their keys reference the REALDISP skeleton / RUA sensor) so they are dropped;
  per-draw diversity there comes from the placement perturbation magnitude.
- `acc/gyro` noise+bias and `gravity` are `set_if_mentioned`/`advanced` priority,
  so the agent leaves them at schema defaults unless the query calls for them —
  identical behaviour to CGM only setting scenario-relevant params.

```python
from engines.wimusim.ppda.loader import list_members, load
from engines.wimusim.ppda.index import build_segments
from engines.wimusim.ppda.generator import WIMUSimPPDAEngine

eng = WIMUSimPPDAEngine(device="cpu")
pp = load(list_members("realworld")[0])
seg = build_segments(pp)[0]
results = eng.generate_draws(seg, n_draws=5, base_seed=0, pp=pp)  # 5 DR variants
# results[i].signals -> {"WST_acc_x": np.ndarray, ...}; .time -> seconds
```

## Quality notes

- **Physics sanity**: at low motion, per-IMU acceleration magnitude sits near
  the 9.8 m/s² gravity vector (e.g. realdisp trunk `BACK` ≈ 9.7 m/s²); dynamic
  activities deviate as expected. Gyroscope traces show the correct periodic
  structure (e.g. realdisp `RT` thigh during walking, mmfit wrist during reps).
  All signals are finite.
- **Domain randomization** (`fig_domainrand_*`): the three draws share the same
  motion/gravity backbone but differ in offset and noise from the sampled
  body scale / placement / hardware — exactly the augmentation behaviour we want.
- **Native rate & length are preserved**; unification is intentionally left to
  a later preprocessing step.
- **Known minor artifact**: a fitted-D glitch can produce a 1–2 frame spike at
  isolated indices (visible at the tail of the realworld window). It is inherent
  to PPDA's optimized D, not introduced here.

## Relation to the wider pipeline

This is the D-replacement piece of the plan to pretrain the 12-link UniMTS:
PPDA-D supplies realistic motion, our sampler supplies the diversity, and the
generated 6-axis per-IMU streams are what downstream preprocessing maps onto the
12-link skeleton. The registered `wimusim` engine (REALDISP clips) is unchanged.
