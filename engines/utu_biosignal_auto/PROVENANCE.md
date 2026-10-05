# utu_biosignal_auto — provenance

`utu_biosignal_auto` is the **automatically reproduced** UTU synthetic ECG/PPG
generator (Karhinoja et al., *Flexible framework for generating synthetic
electrocardiograms and photoplethysmograms*, arXiv:2408.16291v1), onboarded
into SensorSim as a `BaseEngine` and driven with **calibrated wave
parameters**.  Two provenance chains meet here and are kept apart on purpose:

1. **The simulator code** was produced by the SensorSim-auto-discovery
   **workflow 4 v2** (claim-ledger paper reproduction with an executing
   reviewer) from the paper alone.  The agents had no access to the released
   UTU source (`UTU-Health-Research/framework_for_synthetic_biosignals`); the
   released implementation is onboarded separately as `engines/utu_biosignal`.
2. **The wave parameters** (P, Q, R, S, T for ECG; Sys, Dias for PPG) are NOT
   the candidate's own defaults.  They come from a later **reference-assisted
   calibration** of the frozen candidate against the released implementation's
   waveforms.  That calibration is *not* a blind paper-only reproduction and
   must not be presented as one.

## 1. Source run (the code)

| field | value |
|---|---|
| campaign root | `/u/siruili3ucla/SensorSim-auto-discovery-outputs/utu-biosignals/workflow4-v2-21886080-open_resources` (symlink target `/projects/bfwz/siruili3ucla/SensorSim-auto-discovery-outputs/...`) |
| candidate workspace | `state/runs/discovery_98e41793dd65_6850dfdc25cf437d9d09e86864cb2f06/workspace` |
| Slurm job | 21886080, started 2026-09-08T15:55:57-05:00 |
| qualification | `utu_biosignals_workflow4_v2_open_resources_paper_reproduction` |
| arm | `open_resources` (addendum = none; autonomous resources on, none admitted) |
| paper source | `/u/siruili3ucla/physiology-paid-qualification-inputs/utu-paired-ecg-ppg-020298e/paper-2408.16291v1.pdf` |
| control-plane commit | `215f015105e61225440dcaebf08dd532d4c646d9` |
| model | claude-opus-4-8, route_policy = force_reproduce, assurance off |
| candidate digest | `03635983fa76ab4c52da706dceec33fb0445c1588183ad704dd2067961214f11` |
| delivery gate | delivered, isolation clean, protocol passed, scientific status `accepted`, reviewer verdict `approve`, stop reason `accepted` |
| cost | wall clock 1932 s, 84 provider requests |
| reports | `reports/workflow4-utu_biosignals_open_resources-discovery_98e41793dd65_....json`, `reports/review-pack-...md` in the campaign root |

Reviewer approval scope (verbatim from the report): *"Accepted as the default
in-paper reproduction. Not a claim of bit/behavioral equality with the
unretrieved target implementation."*

The candidate resolves several paper ambiguities by documented CHOICE (sampling
rate, Eq. 6 normalization, IFFT grid, baseline handling, Pareto convention,
wave-sign correction); all are described in `candidate/README.md` and
`candidate/PARAMETERS.json` and are left exactly as delivered.

## 2. Calibration (the wave parameters)

| field | value |
|---|---|
| results dir | `/u/siruili3ucla/SensorSim-auto-discovery/vis/v4/w4_v2/resources/results-utu-w4-v2-calibration-20260908T224623Z-balanced` |
| revision | `utu-parameter-calibration-balanced-v1`, locked 2026-09-08T23:04:57Z |
| identity (manifest) | "reference-assisted calibration, NOT paper-only blind reproduction" |
| script | `/u/siruili3ucla/SensorSim-auto-discovery/postfreeze_evaluation/utu_parameter_calibration_v1.py` (method: `.../postfreeze_evaluation/UTU_PARAMETER_CALIBRATION_V1.md`) |
| reference waveforms | `/u/siruili3ucla/sensorsim-control-plane/w4-v2-pilot-20260908T205240Z/comparison-compat-v1/utu/case-NNN/` (released-implementation ECG/PPG on 200 common beat-interval drives) |
| engine calibrated | the frozen candidate `engine.py` above (sha256 `d81c55b1…`), unchanged; only `build_waveform` inputs varied |
| degrees of freedom | per wave: d, a, w (m held at default; positive m and w are redundant); ECG and PPG each one set shared across all cases |
| search bounds | d ∈ [-2, 2], a ∈ [-8, 8], effective width ∈ [0.005, 8] |
| split | 84 train / 28 holdout cases (of 112 scorable out of 200); the 10 notebook cases are all holdout |
| ECG selection | lowest train RMSE (kept from the earlier `-expanded` round) |
| PPG selection | lowest train RMSE among configurations that improve train MAE / RMSE / relative L2 / absolute lag / Pearson and raise train NCC by ≥ 0.005 (objective `mean RMSE + λ·mean(1−Pearson)`, λ ∈ {0.1, 0.3, 1.0}, 3 starts each; selected λ = 1.0, start 8) |
| summary doc | `/u/siruili3ucla/SensorSim-auto-discovery/vis/v4/UTU_W4_V2_CALIBRATION_RESULTS.md`; notebook `vis/v4/w4_v2/utu_w4_v2_balanced_tuned_waveforms_10cases.ipynb` |

Holdout (28 cases) mean raw metrics on the full window, no alignment,
rescaling or normalization (from `UTU_W4_V2_CALIBRATION_RESULTS.md`):

| channel / configuration | MAE | RMSE | rel. L2 | Pearson | peak NCC | mean abs lag (ms) |
|---|---:|---:|---:|---:|---:|---:|
| ECG candidate default | 0.104551 | 0.140352 | 0.739683 | 0.697384 | 0.732175 | 3.14235 |
| **ECG calibrated (this engine)** | 0.056958 | 0.068015 | 0.359876 | 0.959951 | 0.976073 | 2.20135 |
| PPG candidate default | 0.347162 | 0.388467 | 0.829992 | 0.768962 | 0.929866 | 61.7863 |
| **PPG calibrated, balanced (this engine)** | 0.276736 | 0.298666 | 0.639600 | 0.945200 | 0.945653 | 1.17677 |

Caveats carried over from the calibration record:

* The parameters are effective fitting values, not identified physiological
  parameters: the search did not constrain wave polarity or order, so e.g. the
  ECG "Q" and "S" waves now have positive amplitude and act as extra basis
  functions.  Wave names no longer guarantee their usual meaning.
* Only clean ECG/PPG on shared beat intervals was calibrated; the beat-interval
  generator, noise model and labels were not touched or evaluated.
* The holdout cases had been looked at in earlier rounds; the numbers above are
  not an independent confirmatory test on never-seen data.
* The candidate forces a zero-median baseline, which leaves a mechanistic
  residual (RMSE lower bounds ≈ 0.036 ECG / 0.162 PPG on the holdout set).
* Finite search; no claim of global optimality.

The pure-RMSE-optimal alternative (`…-expanded`) is *not* onboarded; it lowers
PPG RMSE further but degrades PPG peak NCC on 28/28 holdout cases.

## 3. What is in this directory

```
engines/utu_biosignal_auto/
  __init__.py            registers UTUBiosignalAutoEngine
  engine.py              BaseEngine wrapper (no science; see its docstring)
  shared_drive.py        "common drive" path: candidate build_waveform + noise on externally
                         supplied beat intervals (section 8), plus the batch CLI
  PARAMETERS.json        SensorSim schema written for this engine (the candidate's own
                         PARAMETERS.json is a nested documentation file, not a SensorSim schema);
                         the 28 wave parameters default to the calibrated values and are pinned
  PROVENANCE.md          this file
  candidate/             the delivered candidate, byte-identical to the campaign workspace
    __init__.py          ADDED here (one docstring line) so the tree imports as a package
    engine.py            the reproduced simulator: generate(request) -> response dict
    runner.py            the candidate's own JSON file-RPC entry point (unchanged)
    PARAMETERS.json      the candidate's parameter documentation (nested, with paper citations)
    DEFAULT_REQUEST.json the candidate's documented default request (ECG, 250 Hz, 10 s)
    README.md            the candidate's own write-up (equations, ambiguity resolutions)
    validate.py          the candidate's self-diagnostics (run from inside candidate/)
  calibration/
    best_parameters.json copy of the balanced calibration's locked parameters
    manifest.json        copy of the balanced calibration's manifest (inputs, split, bounds, hashes)
```

Digests (verified by `test/test_utu_biosignal_auto_engine.py`; every file
except `candidate/__init__.py` equals the campaign-workspace / calibration
original):

| SHA-256 | file |
|---|---|
| `88d75315f479964ed17286fa18b162632af86cbe303ec2072fb17a02b5474d48` | `candidate/DEFAULT_REQUEST.json` |
| `862f11f8aa49b1439fdf679b2bf1710c7f24b66c13142e1dbcbbc940a10970cc` | `candidate/PARAMETERS.json` |
| `3d08f26c0fb76daccff95d39b0182bc5ce8da2e3a23a494e9b4b7261830bc620` | `candidate/README.md` |
| `dbdc6c8381ccd5cd868552394eb848078f38eaeebc7b9325a2057bcd8f357c11` | `candidate/__init__.py` |
| `d81c55b178525a2a734a440edf5bc81ddb4f029a066ff5c024f8d1eed91e3462` | `candidate/engine.py` |
| `d7e0ec8c27999471cdcc48b7428ecd0611f313dde820c516de4a0f0fc15c57a0` | `candidate/runner.py` |
| `b284e386feba0652379727dbf3996bf3130aa52ba97e6f0034b733d8e5fac431` | `candidate/validate.py` |
| `75d525a12aba54ad7679cb3cbc883e9bc717808f04da84330a7e8f63a7428729` | `calibration/best_parameters.json` |
| `0749fc51ab1762173de3cb952990392b76896bb11ffe5bd376786ae8e7b29dd4` | `calibration/manifest.json` |

## 4. How the wrapper maps the candidate to the SensorSim contract

* `BaseEngine.run` -> `validate_params` (types, ranges, options, defaults from
  `PARAMETERS.json`) -> `UTUBiosignalAutoEngine.simulate` ->
  `build_request(params, modality)` -> `candidate.engine.generate(request)`,
  once for `modality="ecg"` and once for `modality="ppg"` with the **same
  seed**.  `generate` is the function the candidate's `runner.py` calls, so the
  wrapper output equals the file RPC `python candidate/runner.py request.json
  response.json` bitwise (asserted by the test for both modalities).
* Flat -> nested mapping: `sampling_rate_hz`->`fs`, `random_seed`->`seed`,
  `min_interval_s`->`min_interval`, `beat_*`->`beat.*`, `gamma_*`->`gamma.*`,
  `hr_step_*`->`hr_step.*`, `noise_*`->`noise.*`, `noise_mains_*`->`noise.mains.*`,
  `{ecg,ppg}_wave_{name}_{d,a,w,m}`->`waves` (list of `{name,d,a,w,m}`).
  `artifact` and `af_intervals` (gated stubs that only raise
  `NotImplementedError`) are always sent disabled and are not exposed;
  `noise.amplitude_abs` is always `None` (only `amplitude_rel` is exposed);
  `return_arrays` is always `{clean, noise}`.
* Response -> `SimulationResult.signals`: `signal`->`<m>`, `clean_signal`->`<m>_clean`,
  `noise`->`<m>_noise` for `m` in ecg, ppg (checked finite, 1-D, length
  `round(duration_s*fs)`); `time = arange(N)/fs`.  Beat intervals, wave-peak
  sample-index labels, noise levels and the candidate's own `meta` block go to
  `metadata` (per modality), together with `reproduction` and `calibration`.
  No derived channels are added.
* SensorSim touchpoints: `engines/__init__.py` imports the package;
  `agents/simulator/engine_resolver.py` routes `ecg_ppg_auto` and `utu_auto`
  here (the existing `ecg` / `ppg` / `ecg_ppg` / `utu` routes to
  `utu_biosignal` are untouched); the engine is listed in
  `agents/simulator/tools/engine_tools.py::_ENGINE_NAMES` and in the
  output-dir map of `agents/simulator/deps.py` (`UTU_biosignal_auto`).

## 5. Decisions taken at onboarding (2026-09-15, user-confirmed)

* **Calibrated values live in the wrapper schema, not in the candidate** (A):
  `candidate/` stays byte-identical; the wrapper passes the wave list through
  the request.  Reproduction of the calibration is asserted by the test:
  feeding the frozen beat intervals of the 10 notebook cases to
  `candidate.build_waveform` with the schema defaults reproduces the balanced
  `tuned.npz` **bitwise** for ECG and PPG (checked on numpy 1.26.4 / scipy 1.14.1
  in the SensorSim venv; the calibration itself ran on the campaign runtime).
* **One run yields both channels** (ii).  Consequence: since the candidate
  draws beat-interval innovations first and the noise spectrum second from one
  `default_rng(seed)`, ECG and PPG share the beat intervals *and* the normalized
  noise shape (each channel scales it by `noise_amplitude_rel * its clean std`).
  Recorded in `metadata.beat_sharing`.  Independent noise would require the
  wrapper to compose candidate internals, which was not done.
* **Balanced** calibration revision (not the pure-RMSE `-expanded` one).
* **Wave parameters pinned** (range == default, priority `advanced`) because
  the seven waves were fitted jointly; the mechanical sampler therefore never
  perturbs them.
* **200 Hz / 30 s pinned** to match `engines/utu_biosignal` (the candidate's own
  defaults are 250 Hz / 10 s).
* **`wave_sign` pinned to `physiological`**: the calibration was done under it;
  the candidate's `literal_appendix` mirror image is not offered.
* Exposed with candidate defaults: `beat_mu` (Table II range), `gamma_a`
  ([1.02, 1.2]: the paper default and the Table II entry), `gamma_sigma`
  (Table II), `hr_step_*` (Table II), `noise_alpha` / `noise_c` / `noise_sigma2`
  (Table II sampling ranges), `noise_amplitude_rel`, `noise_mains_*`.
  Pinned paper constants: `beat_beta`, `beat_f_b`, `gamma_b`, `gamma_scale`,
  `gamma_pareto_scale`, `min_interval_s`.
* Wrapper CHOICES with no candidate counterpart (flagged in the descriptions):
  the ranges of `noise_amplitude_rel` ([0, 0.5]) and `noise_mains_power`
  ([0, 10]), and the concrete `noise_mains_freq_hz` default of 50 Hz (the
  candidate's `null` means "random in (0, Nyquist)", which would make the output
  depend on an unlisted draw).

## 6. Things to know (kept as delivered, not "fixed")

* Output units are the candidate's native units (R peak ≈ 1, zero-median
  baseline after a linear detrend), *not* the [0, 1] min-max normalization of
  `engines/utu_biosignal`.  Values can be negative.
* Labels are per-wave **peak sample indices** (ECG: `P`, `QRS`, `T`, `Q`, `S`;
  PPG: `Sys`, `Dias`) in `metadata.labels`, not per-sample label channels.
* `metadata.candidate_meta.<m>.paper` still reads `arXiv:2408.16291v1`; the
  candidate has no engine id of its own.
* Measured-noise PSDs, MIT-BIH NST artifacts and MIT-BIH AF intervals are not
  implemented by the candidate (not admitted resources) and are not reachable
  through this engine.
* `candidate/validate.py` and `candidate/runner.py` import `engine` by name and
  must be run from inside `candidate/`.

## 7. Verifying

```bash
cd /u/siruili3ucla/SensorSim
uv run python auto_discovery_tmp/onboarding_contract/audit_current_engine.py utu_biosignal_auto
uv run python test/test_utu_biosignal_auto_engine.py
# the candidate's own self-diagnostics (paper-equation consistency only)
( cd engines/utu_biosignal_auto/candidate && ../../../.venv/bin/python validate.py )
```

## 8. Shared-drive generation (`shared_drive.py`, added 2026-09-15)

Purpose: produce, for every existing `engines/utu_biosignal` recording, an
auto-pipeline ECG + PPG pair that shares the **same beat-interval sequence**.
This is the comparison protocol of the calibration and of the notebook
`vis/v4/w4_v2/utu_w4_v2_balanced_tuned_waveforms_10cases.ipynb`, not a new
mechanism: `candidate.engine.build_waveform` (calibrated waves, `physiological`)
and `candidate.engine.generate_noise` are called exactly as the candidate's own
`generate()` calls them; `generate()` is bypassed only because it cannot take
external beat intervals.

* Drive: `metadata.generated_beat_intervals_s` of the source JSON, used
  verbatim for both channels.  The source engine crops each channel at a random
  0-0.25 s start that it does not record, so source and auto waveforms share
  beats but not necessarily the sample alignment.
* Noise (user decision, option "a"): candidate model-PSD noise per channel with
  parameters mapped from the source `parameters_used`:
  model noise -> `alpha`, `c`, `wn -> sigma2`, `noise_amplitude -> amplitude_abs`,
  `point_* -> mains` (freq = point_freq * fs/2; the source replaces the PSD bin,
  the candidate adds power: recorded in `metadata.noise.<ch>.notes`);
  measured-PSD noise (walking / hand_movement / muscle_artifact /
  baseline_wander) -> candidate model noise with the source amplitude and
  candidate default alpha / c / sigma2 (`mapping = "measured_fallback_model"`);
  NSTDB artifacts -> not reproduced (recorded under `metadata.noise.<ch>.source_artifact`).
  Source `alpha` values outside the candidate's Table II range are passed
  through unchanged (this path does not go through `validate_params` for noise).
  One `default_rng(source random_seed)` draws ECG noise then PPG noise
  (independent realizations, mirroring the released code's single global seed).
* Output: `npz_json` with channels `ecg`, `ecg_clean`, `ecg_noise`, `ppg`,
  `ppg_clean`, `ppg_noise` (+ `time`), named
  `utu_biosignal_auto_<source suffix>`; `metadata.source` holds the source JSON
  path, its SHA-256, seed and noise / artifact labels.  No mapping file.
* Batch of 2026-09-15: source
  `/work/nvme/bfwz/shared_data/SensorSim_utu/raw_signal` (10144 recordings),
  output `/work/nvme/bfwz/shared_data/SensorSim_utu_auto/raw_signal`, log under
  `.../SensorSim_utu_auto/logs/`.
* Not validated: the noise part of the auto output was never calibrated or
  compared against the source (the calibration covered clean waveforms only).
