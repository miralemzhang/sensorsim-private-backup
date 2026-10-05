# wimusim_auto — provenance

`wimusim_auto` is the **automatically reproduced** WIMUSim forward simulator
(Oishi, Birch, Roggen & Lago 2025, *Front. Comput. Sci.* 7:1514933), onboarded
into SensorSim as a `BaseEngine`.  The scientific implementation was produced
by the SensorSim-auto-discovery **workflow 4** (claim-ledger paper
reproduction with executing reviewers) from the paper alone: the agents had no
access to the released WIMUSim source, and the addendum-free arm received no
convention addendum either.  It is kept separate from `engines/wimusim`, which
wraps the authors' released implementation.

## Source run

| field | value |
|---|---|
| campaign root | `/u/siruili3ucla/SensorSim-auto-discovery-outputs/wimusim/workflow4-paid-21799003-paper_only` |
| candidate workspace | `state/runs/discovery_db616f55d85d_cf97abd658e14cbda268b4b0a1654e31/workspace` |
| Slurm job / array | 21799003 (array 21798993, task 0) |
| arm | `paper_only` (addendum = none) |
| paper SHA-256 | `ec04450d6e4ab8448a0dddc2956a5e69f33564bea0eecf4713769dbdf207497c` |
| control-plane commit | `526483fdda11bc6345b64aa014e2c0d20ff550fd` |
| model | claude-opus-4-8, route_policy = force_reproduce, assurance off |
| delivery gate | delivered, isolation clean, conformance pass, claim pass rate 1.00 (40 pass / 0 fail / 0 untested of 46), 2 rounds |
| cost | wall clock 2914 s, 135 provider requests |
| review pack | `reports/review-pack-wimusim-discovery_db616f55d85d_cf97abd658e14cbda268b4b0a1654e31.md` in the campaign root |

## Why this candidate

Six workflow-4 WIMUSim candidates were delivered on 2026-09-04 (three
paper-only repeats, three with the proof-of-concept addendum).  This engine is
the paper-only arm; the addendum arm is onboarded separately as
`engines/wimusim_auto_addendum`.  Among the paper-only repeats, the sweep in
`SensorSim-auto-discovery/vis/v4/wimusim_repeat_sweep.py`
(results in `vis/v4/results-wimusim-repeats/summary.json`; 200 cases, the same
body / motion / placement / zero-noise hardware handed to each candidate and to
the released `engines/wimusim` implementation; medians over 200 cases x 9
channels per sensor) ranks this one first:

| paper-only repeat | acc MAE (m/s²) | acc RMSE | acc corr | gyro MAE (rad/s) | gyro RMSE | gyro corr |
|---|---|---|---|---|---|---|
| **r1 = 21799003 (this engine)** | **0.01323** | **0.2246** | **0.99978** | 0.12230 | 0.15135 | 0.99879 |
| r2 = 21806091 | 0.06387 | 0.2573 | 0.99975 | 0.12230 | 0.15135 | 0.99879 |
| r3 = 21806095 | 0.67674 | 0.9570 | 0.99729 | 0.18536 | 0.22922 | 0.99681 |

The same candidate is the `w4_paper_only` arm of
`vis/v4/wimusim_common_drive_mae.py` (`vis/v4/results-wimusim/`), which
reports identical medians for it.

## What is in this directory

```
engines/wimusim_auto/
  __init__.py          registers WIMUSimAutoEngine
  engine.py            BaseEngine wrapper (no science; see its docstring)
  PARAMETERS.json      = candidate/PARAMETERS.json with ONE edit: "engine": "external.wimusim" -> "wimusim_auto"
  PROVENANCE.md        this file
  candidate/           the delivered candidate, byte-identical to the campaign workspace
    __init__.py
    engine.py          the reproduced simulator: simulate(params) -> response dict
    runner.py          the candidate's own JSON file-RPC entry point (unchanged template)
    PARAMETERS.json    the candidate's schema; engine.py reads its defaults from THIS file
    response.schema.json
    discovery_manifest.json
    DECISIONS.json     conventions chosen for every paper-silent choice, with claim ids
    tests/test_engine.py   the candidate's 30 ledger-derived unit tests
```

Digests of `candidate/` (verified by `test/test_wimusim_auto_engine.py`):

| SHA-256 | file |
|---|---|
| `7ef8d2ab3169312816c4f2c7e87aafe4cc4270e3f6ff4b9bbfeb0822e5038407` | `DECISIONS.json` |
| `b67dfcc62c2aeaa8115babcc9e34187a5c88908c7e9ee3a22798fc748f9677db` | `PARAMETERS.json` |
| `3931e540ea1b9960d5a31243da8ea4edc853e0739fadd35676cd7220cb04abff` | `__init__.py` |
| `2c8a42abd817cbe8fda1038720d3d0f4402a35632d9f3a3fe48eab57c1cbf854` | `discovery_manifest.json` |
| `3fe127f13f86b946af0e6d1f43333a4a3914c455fb6c961a9b441aa5eef73ee7` | `engine.py` |
| `4b94156200b56ce964eb7dcf2e6bbc158226a04b9a8a59bc3efbaad3c444b1b8` | `response.schema.json` |
| `e22cda81121d230e2bdfc7c266f2f55ccf938fb1e97769fd39219809b5919653` | `runner.py` |
| `492a302a9213f2c24a9f734c379cd0aa088435df354c7a7ce24fc78e7676d8f3` | `tests/test_engine.py` |

Note: the SensorSim repository's `.gitignore` excludes every `tests/`
directory, so `candidate/tests/test_engine.py` exists in the local checkout
(and in the campaign workspace) but is not committed to git; in a fresh clone
the digest table above will be missing that one row.

## How the wrapper maps the candidate to the SensorSim contract

* `BaseEngine.run` -> `validate_params` (types, ranges, options, defaults from
  `PARAMETERS.json`) -> `WIMUSimAutoEngine.simulate` -> `candidate.engine.simulate(params)`.
  This is the same function the candidate's `runner.py` calls, so
  `EngineRegistry.run("wimusim_auto", params)` and the file RPC
  `python candidate/runner.py request.json response.json` return identical numbers
  (asserted bitwise by the test).
* Response `signals` -> `SimulationResult.signals` (lists -> float arrays,
  checked finite and 1-D); `time` -> `SimulationResult.time` (length checked);
  `metadata` / `simulation_config` / `patient_config` / `statistics` are passed
  through.  The wrapper adds only `metadata["reproduction"]` (this provenance)
  and `metadata["signal_description"]`.  No derived channels are added.
* The raw response is additionally validated against
  `candidate/response.schema.json` when `jsonschema` is importable.
* SensorSim touchpoints: `engines/__init__.py` imports the package;
  `agents/simulator/engine_resolver.py` routes modality `wearable_imu` (the
  candidate's own modality string) to `wimusim_auto`; the engine is listed in
  `agents/simulator/tools/engine_tools.py::_ENGINE_NAMES` and in the shared
  output-dir map of `agents/simulator/deps.py`.  The existing `imu` ->
  `wimusim` route is untouched.

## Things to know (kept as delivered, not "fixed")

* Signal names are **lower-case IMU names** as the candidate emits them:
  `trs_acc_x`, `rua_gyro_z`, ...  (the released-source engine uses `BACK_acc_x`
  style names and a different, REALDISP, topology).  Default placement is the
  paper's Table 2 (TRS, RUA, RWR) on the Table 1 right-arm chain.
* `metadata.engine` inside the response still reads `external.wimusim` (the
  candidate's frozen engine id); `SimulationResult.engine_name` is `wimusim_auto`.
* `duration_s` carries `ignored_when: {"dynamics": "__set__"}`.  `__set__` is
  the candidate's sentinel, not one of SensorSim's (`not_null` / `null` /
  literal); SensorSim treats it as a literal that never matches, so
  `duration_s` is simply always active.  Harmless today (it has a default), left
  verbatim so the two schemas stay identical.
* `alpha`, `beta`, `temporal_diff_order` are identification-loss settings the
  candidate exposes; they do not influence the forward signals.
* Default `dataset_preset="digit"` adds N(0, 0.05²) noise per channel from
  `seed`; `realdisp` / `realworld` presets start from zero noise.
* Engine-specific sampler hooks in `agents/simulator/pipeline/sample.py`
  (e.g. the `wimusim` placement-perturbation pool) are not replicated for this
  engine; the generic mechanical sampler drives it from `PARAMETERS.json`.

## Verifying

```bash
cd /u/siruili3ucla/SensorSim
uv run python auto_discovery_tmp/onboarding_contract/audit_current_engine.py wimusim_auto
uv run python test/test_wimusim_auto_engine.py
# the candidate's own tests (run from inside candidate/, it imports `engine` by name)
( cd engines/wimusim_auto/candidate && ../../../.venv/bin/python -m pytest -q -p no:cacheprovider tests )
```
