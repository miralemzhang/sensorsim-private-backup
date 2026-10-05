# wimusim_auto_addendum — provenance

`wimusim_auto_addendum` is the **automatically reproduced** WIMUSim forward
simulator (Oishi, Birch, Roggen & Lago 2025, *Front. Comput. Sci.* 7:1514933),
**with-addendum arm**, onboarded into SensorSim as a `BaseEngine`.  The
scientific implementation was produced by the SensorSim-auto-discovery
**workflow 4** (claim-ledger paper reproduction with executing reviewers) from
the paper plus the frozen proof-of-concept convention addendum
`wimusim_addendum_poc_v2.json` (items AD-WIM-01..07: scalar-first Hamilton
quaternions, XYZ-Euler radians placement orientation, gravity (0,0,-9.8),
double first-difference acceleration, centred relative-Euler angular velocity,
dt = 1/sampling_rate_hz, I/O units and ordering).  The agents had no access to
the released WIMUSim source.  Siblings: `engines/wimusim` wraps the authors'
released code; `engines/wimusim_auto` is the paper-only reproduction.

## Source run

| field | value |
|---|---|
| campaign root | `/u/siruili3ucla/SensorSim-auto-discovery-outputs/wimusim/workflow4-paid-21806077-addendum_v2` |
| candidate workspace | `state/runs/discovery_db616f55d85d_bfc5d15ce2e9409ca0f16e1cd183611e/workspace` |
| Slurm job / array | 21806077 (array 21806077, task 1) |
| arm | `addendum_v2` |
| addendum | `/u/siruili3ucla/SensorSim-auto-discovery-outputs/attendum_test/wimusim_addendum_poc_v2.json`, SHA-256 `f879b492fbf05593a90cba07d725e9733fbd1d8b74bfe7b1e8fd153eee26f194` |
| paper SHA-256 | `ec04450d6e4ab8448a0dddc2956a5e69f33564bea0eecf4713769dbdf207497c` |
| control-plane commit | `7e4646c5286b3869af651ec9d34bde9fbcca38de` |
| model | claude-opus-4-8, route_policy = force_reproduce, assurance off |
| delivery gate | delivered, isolation clean, conformance pass, claim pass rate 1.00 (36 pass / 0 fail / 0 untested of 44), 2 rounds |
| cost | wall clock 2995 s, 150 provider requests |
| review pack | `reports/review-pack-wimusim-discovery_db616f55d85d_bfc5d15ce2e9409ca0f16e1cd183611e.md` in the campaign root |

## Why this candidate

Three addendum-arm repeats were delivered on 2026-09-04.  The sweep in
`SensorSim-auto-discovery/vis/v4/wimusim_repeat_sweep.py`
(results in `vis/v4/results-wimusim-repeats/summary.json`; 200 cases, the same
body / motion / placement / zero-noise hardware handed to each candidate and to
the released `engines/wimusim` implementation; medians over 200 cases x 9
channels per sensor) finds all three within floating-point noise of each
other and of the released code:

| addendum repeat | acc MAE (m/s²) | acc RMSE | gyro MAE (rad/s) | gyro RMSE | corr (acc / gyro) |
|---|---|---|---|---|---|
| r1 = 21798993 | 2.3633378111832e-4 | 3.0203023160567e-4 | 2.9420495293267e-6 | 3.9385075012608e-6 | 0.99999999961 / 0.99999999999901 |
| r2 = 21806073 | 2.3633378111832e-4 | 3.0203023160567e-4 | 2.9420495293056e-6 | 3.9385075012256e-6 | same |
| **r3 = 21806077 (this engine)** | 2.3633378111830e-4 | 3.0203023160570e-4 | 2.9420495293088e-6 | **3.9385075012229e-6** | same |

r3 was chosen as the tie-break: numerically the lowest acc/gyro RMSE, exactly
18 IMU channels in its default output (r2 emits 74 extra diagnostic channels
by default), a `duration_s` + `sampling_rate_hz` + `seed` parameter surface
like the other SensorSim engines, and every parameter type inside the SensorSim
sampler vocabulary.  The request encoding the sweep used for it is `0-0-2-1`
(body edges with `rp`; dynamics `{base_translation, base_orientation,
joint_orientations}`; placement `{"imus": [{name, parent, rp, ro}]}`; hardware
`{IMU: {b_acc, b_gyro, sigma_acc, sigma_gyro}}`).

## What is in this directory

```
engines/wimusim_auto_addendum/
  __init__.py          registers WIMUSimAutoAddendumEngine
  engine.py            BaseEngine wrapper (no science; see its docstring)
  PARAMETERS.json      = candidate/PARAMETERS.json with TWO edits:
                           "engine":   "external.wimusim" -> "wimusim_auto_addendum"
                           "modality": "wearable_imu"     -> "wearable_imu_addendum"
  PROVENANCE.md        this file
  candidate/           the delivered candidate, byte-identical to the campaign workspace
    __init__.py
    engine.py          the reproduced simulator: simulate(params) -> response dict
    runner.py          the candidate's own JSON file-RPC entry point (unchanged template)
    PARAMETERS.json    the candidate's schema (unedited)
    response.schema.json
    discovery_manifest.json
    DECISIONS.json     conventions chosen for every paper-silent choice, with claim ids
    tests/test_engine.py   the candidate's 19 ledger-derived unit tests
```

The `modality` edit is needed because SensorSim's `engine_resolver` maps one
modality string to exactly one engine and `wearable_imu` already routes to
`wimusim_auto`; without it the onboarding audit's `modality_route` check
fails.  The `parameters` block is identical in both files.

Digests of `candidate/` (verified by `test/test_wimusim_auto_addendum_engine.py`):

| SHA-256 | file |
|---|---|
| `11e0f6e6d623b5691689acd9b805ae7579740a3e6202d60f354a6fc9415f2d07` | `DECISIONS.json` |
| `1abd9dc75c0dc01b08c045f2dd0ccdd2900713a815b48cc3de36e67940eba1e2` | `PARAMETERS.json` |
| `3931e540ea1b9960d5a31243da8ea4edc853e0739fadd35676cd7220cb04abff` | `__init__.py` |
| `b085c07364a08d64fb61f9121cea5c6aedfaf59356f6f0b46f7f8cfe510507fe` | `discovery_manifest.json` |
| `16cac2b553b949678ea6e2119407d83bc3e89905cf43094d766309ebf19217c6` | `engine.py` |
| `4b94156200b56ce964eb7dcf2e6bbc158226a04b9a8a59bc3efbaad3c444b1b8` | `response.schema.json` |
| `e22cda81121d230e2bdfc7c266f2f55ccf938fb1e97769fd39219809b5919653` | `runner.py` |
| `0b29fd218316b1626f71f7b670cf004bc1c8d0d389a4951920db7291949d4338` | `tests/test_engine.py` |

Note: the SensorSim repository's `.gitignore` excludes every `tests/`
directory, so `candidate/tests/test_engine.py` exists in the local checkout
(and in the campaign workspace) but is not committed to git; in a fresh clone
the digest table above will be missing that one row.

## How the wrapper maps the candidate to the SensorSim contract

* `BaseEngine.run` -> `validate_params` (types, ranges, options, defaults from
  `PARAMETERS.json`) -> `WIMUSimAutoAddendumEngine.simulate` ->
  `candidate.engine.simulate(params)`.  This is the same function the
  candidate's `runner.py` calls, so `EngineRegistry.run("wimusim_auto_addendum", params)`
  and the file RPC `python candidate/runner.py request.json response.json`
  return identical numbers (asserted bitwise by the test).
* Response `signals` -> `SimulationResult.signals` (lists -> float arrays,
  checked finite and 1-D); `time` -> `SimulationResult.time` (length checked);
  `metadata` / `simulation_config` / `patient_config` / `statistics` are passed
  through.  The wrapper adds only `metadata["reproduction"]` (this provenance)
  and `metadata["signal_description"]`.  No derived channels are added.
* The raw response is additionally validated against
  `candidate/response.schema.json` when `jsonschema` is importable.
* SensorSim touchpoints: `engines/__init__.py` imports the package;
  `agents/simulator/engine_resolver.py` routes modality `wearable_imu_addendum`
  to this engine; the engine is listed in
  `agents/simulator/tools/engine_tools.py::_ENGINE_NAMES` and in the shared
  output-dir map of `agents/simulator/deps.py`.  Existing routes are untouched.

## Things to know (kept as delivered, not "fixed")

* Signal names use the candidate's **upper-case IMU names**: `TRS_acc_x`,
  `RUA_gyro_z`, ...; default placement is the paper's Table 2 (TRS, RUA, RWR)
  on the Table 1 right-arm chain; default motion is a 1 s, 100 Hz elbow
  0 -> 90° flexion.
* `metadata.engine` inside the response still reads `external.wimusim` (the
  candidate's frozen engine id); `SimulationResult.engine_name` is
  `wimusim_auto_addendum`.
* Default hardware is bias 0 and noise std 0.05 per axis (paper Sec. 6.1.2),
  drawn i.i.d. Gaussian from per-IMU / per-sensor generators seeded from
  `seed`; set `noise_sampling="none"` or zero sigmas for deterministic output.
* `seed` has no `range` in the schema (the candidate accepts any int).
* `include_kinematics=true` puts per-joint / per-IMU pose time series into
  `statistics.kinematics` (nested lists, not signals).
* Engine-specific sampler hooks in `agents/simulator/pipeline/sample.py` are
  not replicated for this engine; the generic mechanical sampler drives it
  from `PARAMETERS.json`.

## Verifying

```bash
cd /u/siruili3ucla/SensorSim
uv run python auto_discovery_tmp/onboarding_contract/audit_current_engine.py wimusim_auto_addendum
uv run python test/test_wimusim_auto_addendum_engine.py
( cd engines/wimusim_auto_addendum/candidate && ../../../.venv/bin/python -m pytest -q -p no:cacheprovider tests )
```
