# Provenance: `engines/utu_biosignal`

This engine wraps the **UTU Health Research "framework for synthetic biosignals"**
(synthetic ECG + PPG generator). The upstream code is vendored under `utu/` with
four kinds of minimal patches; everything else is as delivered. This file is the
authoritative record of what was copied, what was changed, and which upstream
behaviours are deliberately kept as-is.

## 1. Upstream

| field | value |
|---|---|
| repository | https://github.com/UTU-Health-Research/framework_for_synthetic_biosignals |
| commit | `020298e2c76b126d60901a26bbda2030cc5315a2` (2026-05-22, "run tutorial") |
| license | MIT, Copyright (c) 2026 Katri Karhinoja (`utu/LICENSE.txt`, verbatim) |
| paper | Karhinoja K. et al., "A flexible framework for generating synthetic electrocardiograms and photoplethysmograms", arXiv:2408.16291v1 (2024-08-29) |
| upstream deps | `requirements.txt`: matplotlib==3.8.2, numpy==1.26.2, scipy==1.15.1, wfdb==4.1.2 |
| SensorSim env | numpy 1.26.4, scipy 1.14.1, wfdb 4.3.1, matplotlib 3.10.8 (already in `pyproject.toml`; nothing added) |
| vendored on | 2026-09-11 |

Not vendored: `tutorial.ipynb` (5.3 MB notebook, documentation only) and
`requirements.txt` (pins differ from the SensorSim environment). `__pycache__/`
was dropped.

## 2. Directory

```
engines/utu_biosignal/
├── __init__.py            registers UTUBiosignalEngine
├── engine.py              BaseEngine wrapper (SensorSim-side code)
├── PARAMETERS.json        78 always_set parameters, see §6
├── PROVENANCE.md          this file
├── utu/                   vendored upstream package (+ patches, §4)
│   ├── __init__.py        ADDED (package marker + provenance docstring)
│   ├── signal_generator.py  utils.py  noise_generator.py
│   ├── beat_interval_generator.py  ecg_generator.py  ppg_generator.py
│   ├── LICENSE.txt  README.md      upstream, verbatim
│   └── measurements/*.csv           upstream fixtures, verbatim (2 rows: PSD, frequency)
└── nstdb/                 MIT-BIH NSTDB bw/ma records (ODC-By 1.0), see nstdb/README.md
```

## 3. SHA-256 digests

### 3.1 Upstream files as cloned (before patching)

| SHA-256 | file |
|---|---|
| `4fafa312ce78049353da2adbed2ae35e2f11068564116abb9613d2943704e6a0` | signal_generator.py |
| `31c48abcc8e99deb053c5608a041a2548080d6c4db0bb2723b63dd51b34bf0ef` | utils.py |
| `35447d998f84d695d1fb7a79ea57f1e3a7dab5b5c29e348dd83a75d57bf16e4c` | noise_generator.py |
| `935c471778d917a6484b57c8ce8b7d85da337574af06073feeea56183ca15bcf` | beat_interval_generator.py |
| `2edbe19017aa277df396f138464456ff40e61356fd4ba10a7d903c16b180c40a` | ecg_generator.py |
| `5e289aec40b7262396e601736e5f87fd2894dddee9a5f4851a42c1b56cd872df` | ppg_generator.py |
| `aacfd33cd951e3b8ddd1ec79f79fcd65b62f5543d25c93620173ae655811d104` | LICENSE.txt |
| `f233673d28acb8b1de36c990b11550f4b2624e965700f0d3eb8f725eb9609f6c` | README.md |
| `7bb99df820378e8069839f2570fd346583baed9fe759d831b5298ee5ebdd5d04` | measurements/baseline_wander.csv |
| `025ad398c42d73289076a94e7a4b192829c128aebfecb5260603cf14b1f61f1b` | measurements/hand_movement.csv |
| `f8f84a8a9f99667bb0231de32bde05ea95b71e11a9a5172ceac3f73eb5487bf2` | measurements/muscle_artifact.csv |
| `6323e61e706119d358fa25fdb46e575e632f53f3be74e9af55fec2587ebb07e2` | measurements/walking.csv |

### 3.2 Files as shipped in this directory (after patching) — verified by `test/test_utu_biosignal_engine.py`

| SHA-256 | file |
|---|---|
| `19096c6ad791cb5f8454757726a157b7a8e4142f1c9d6af27698569b0b0e6658` | utu/__init__.py |
| `081feb3d1682e3bef40a5bb81b23fbf17c1f31db3be8f9a94e513a83e61594f9` | utu/signal_generator.py |
| `31c48abcc8e99deb053c5608a041a2548080d6c4db0bb2723b63dd51b34bf0ef` | utu/utils.py |
| `36acf93f8c5afa7c431a1e9a91634bce7667618bb3b09a6286754961b5bf823d` | utu/noise_generator.py |
| `71fb56c64657d3a832e4a0e7d496ef8762f7d9d7fbc4c278732e7deb01d3c726` | utu/beat_interval_generator.py |
| `0ce08773e70d62249a0038de8a38acfc985ba4e913eb2e0e8a967f27e7f9aac5` | utu/ecg_generator.py |
| `67985753ead7fff63c11017f4fa34ed0f43da6a546e0090758d37f47074af075` | utu/ppg_generator.py |
| `aacfd33cd951e3b8ddd1ec79f79fcd65b62f5543d25c93620173ae655811d104` | utu/LICENSE.txt |
| `f233673d28acb8b1de36c990b11550f4b2624e965700f0d3eb8f725eb9609f6c` | utu/README.md |
| `7bb99df820378e8069839f2570fd346583baed9fe759d831b5298ee5ebdd5d04` | utu/measurements/baseline_wander.csv |
| `025ad398c42d73289076a94e7a4b192829c128aebfecb5260603cf14b1f61f1b` | utu/measurements/hand_movement.csv |
| `f8f84a8a9f99667bb0231de32bde05ea95b71e11a9a5172ceac3f73eb5487bf2` | utu/measurements/muscle_artifact.csv |
| `6323e61e706119d358fa25fdb46e575e632f53f3be74e9af55fec2587ebb07e2` | utu/measurements/walking.csv |
| `15f68280aba8b006f5497c14da44b558e68caaabc2afc5c4b710eea779b7512c` | nstdb/bw.dat |
| `e3ea3b09fb8d65877cf6ae4dec213b9693243c435333a150c14f6b551f7b7d61` | nstdb/bw.hea |
| `40bda613a3e65adb277df1b72f8a41d2c1c2e0131ea4ec1e03cf1e2cd68199c4` | nstdb/ma.dat |
| `c3751bb8d327b83158f3e4a81f821518a71d1ae8566189b098baa47fb89afaa7` | nstdb/ma.hea |

`utils.py`, `LICENSE.txt`, `README.md` and the four CSVs are byte-identical to upstream.

## 4. Patches (every changed line carries `# PATCHED 2026-09-11:`)

Line numbers refer to the **unpatched** upstream files. Marker counts per file:
`signal_generator.py` 1, `noise_generator.py` 15, `beat_interval_generator.py` 3,
`ecg_generator.py` 4, `ppg_generator.py` 4, `utils.py` 0, `utu/__init__.py` 1 (docstring).

| id | file:line | upstream | patched | why |
|---|---|---|---|---|
| (c) | signal_generator.py:4 | `import utils` | `from . import utils` | flat imports need `sys.path` hacks and `utils` is a collision-prone name |
| (c) | noise_generator.py:2, 7 | `from utils import ...` | `from .utils import ...` | same |
| (a)(b) | noise_generator.py:8 (inserted) | — | `from pathlib import Path`; `_PKG_DIR`, `_MEASUREMENTS_DIR`, `_NSTDB_DIR`, `_ARTIFACT_CACHE` constants | package-relative data paths + per-fs artifact cache |
| (a) | noise_generator.py:80 | `np.loadtxt(f'./measurements/{nt}.csv', ...)` | `np.loadtxt(str(_MEASUREMENTS_DIR / f'{nt}.csv'), ...)` | upstream path was relative to the process CWD |
| (b) | noise_generator.py:357-380 `_load_noise` | `rdsamp('bw', pn_dir='nstdb')`, `rdsamp('ma', pn_dir='nstdb')` on every construction (network, 25-55 s measured) | reads `nstdb/bw`, `nstdb/ma` locally; result cached in `_ARTIFACT_CACHE[int(fs)]`; concatenation + `resample_poly` lines unchanged; docstring extended | offline + fast; construction happens at import time via `default_field(NoiseGenerator())` (beat_interval_generator.py:59, ecg_generator.py:26, ppg_generator.py:23) |
| (c) | beat_interval_generator.py:4, 6 | `from utils import ...`, `from noise_generator import ...` | package-relative | same as (c) |
| (d) | beat_interval_generator.py:7 | `import matplotlib.pyplot as plt` | removed (comment left in place) | `plt` is never referenced; avoids a heavy import |
| (c) | ecg_generator.py:3-6 | four flat imports | package-relative | same as (c) |
| (c) | ppg_generator.py:3-5, 7 | four flat imports | package-relative | same as (c) |
| — | utu/__init__.py | (absent) | added, docstring only | makes `utu/` an importable package |

Safety notes: `_add_artifact` (noise_generator.py:338-349) only slices the cached
arrays and builds new ones, so sharing the cache across calls is safe.
`utils.py::data_from_records` still contains `rdsamp(..., pn_dir=db)`; it is a
notebook helper never called by the generators and is left verbatim. Importing
`engines` now costs about 3 s once (three template `NoiseGenerator` objects are
built at class-definition time and resample the NSTDB records for fs=200).

## 5. Third-party data

- `utu/measurements/*.csv` — upstream fixtures: measured noise power spectra
  (row 0 = PSD, row 1 = frequency in Hz). `walking`/`hand_movement` were measured
  from PPG (Nyquist ~50 Hz), `baseline_wander`/`muscle_artifact` come from the
  NSTDB ECG noise records (Nyquist 100 Hz). Acquisition details are not given
  upstream.
- `nstdb/` — PhysioNet MIT-BIH Noise Stress Test Database v1.0.0, records `bw`
  and `ma`, ODC-By 1.0. Citation: Moody GB, Muldrow WE, Mark RG. A noise stress
  test for arrhythmia detectors. Computers in Cardiology 1984; 11:381-384; plus
  the PhysioNet platform citation requested on the record page. Obtained with
  `wfdb.dl_database("nstdb", records=["bw", "ma"])` on 2026-09-11; digests in §3.2.

## 6. How the wrapper maps UTU to the SensorSim contract (`engine.py`)

- **Identity**: engine `utu_biosignal`, modality `ecg_ppg`; resolver keywords
  `ecg_ppg`, `ecg`, `ppg`, `utu` (`ecg` was re-pointed here from `pulse`; Pulse
  stays reachable via `ecg_vitals`/`vitals`/`heart`/`cardiac`).
- **Parameters** (`PARAMETERS.json`, 78 entries, all `always_set`, no
  `depends_on`): UTU names with prefixes — `ecg_{amplitude,width,distance,symmetry}_{p,q,r,s,t}`,
  `ppg_{amplitude,width,distance}_{fst,snd}`, `bi_*` (BeatIntervalGenerator
  fields), `{ecg,ppg}_noise_*` (NoiseType + noise switch), `{ecg,ppg}_artifact_*`
  (NoiseGenerator artifact fields), plus `duration_s` (pinned 30; was 15 at onboarding), `sampling_rate_hz`
  (pinned 200), `random_seed`. Ranges are upstream's `randomize()` ranges
  (`*_rng`, `*_low`/`*_high`); `bi_yc` is pinned to 1 (never randomized upstream).
  Ten gate parameters carry `path_root: true`; `config.yaml
  agents.simulator.path_split_ratios.utu_biosignal` reproduces upstream's
  probabilities (point 0.25, artifact 0.5, step 0.5, noise name 0.4/0.15×4) and
  pins `bi_hrv_method1=true` and `*_noise_enabled=true` (never randomized upstream).
- **Seeding / concurrency**: UTU has no seed API and uses `np.random` and
  `random` globals. `simulate()` takes a module lock, saves both global RNG
  states, seeds both from `random_seed`, generates, and restores the states.
- **Fresh objects per call**: upstream `generate()` mutates its own configuration
  (`beat_interval_generator.n`, `number_of_beats`, zeroing of `hrvc` or `bc`/`yc`,
  `noise_list` durations, `artifact_length`), so every call builds new
  `NoiseType`/`NoiseGenerator`/`BeatIntervalGenerator`/`ECGGenerator`/`PPGGenerator`.
- **Length**: UTU's `number_of_beats` is both a beat count and a seconds budget,
  so output ≈ `N·min(mu, 1/mu)` s minus a random 0-0.25 s start crop, capped by the
  noise length. Wrapper recipe: noise duration `D+5` s, `N = ceil((D+5)·max(mu_hi, 1/mu_lo)·1.25)+2`
  with `mu_lo/mu_hi = min/max(bi_mu, bi_mu_new)` when `bi_step` else `bi_mu`;
  if either channel is still shorter than `D·fs`, the margin grows ×1.5 (max 3
  attempts, re-seeded each time), then the output is cropped to exactly `D·fs`.
  Validated on 48 configurations × 40 seeds and on the step-change corner case
  (at D = 15 s). After re-pinning to D = 30 s (2026-09-15): 400 candidates from
  the batch sampler with the config.yaml path_split_ratios (plan seeds 0-3),
  80 of them forced to `bi_step` with RR 0.4→2.0 s or 1.2→0.3 s, all produced
  6000 samples per channel on the first attempt.
- **Shared beats**: the ECG generator draws the RR sequence; the PPG generator
  receives it via `BeatIntervalGenerator(beat_intervals=...)`. `gen_ppg_with_ptt`
  is not used.
- **Outputs**: `ecg`, `ppg`, `ecg_wave_label` (0 none, 1 P, 2 T, 3 R),
  `ppg_wave_label` (0 none, 1 foot, 2 systolic peak), `{ecg,ppg}_noise_amplitude_trace`,
  `{ecg,ppg}_artifact_amplitude_trace`; all length `D·fs`; units recorded in
  `metadata.signal_units` (`normalized_au` / `label`). Label strings, the full
  generated RR sequence (`generated_beat_intervals_s`, a Python list — the
  wrapper converts arrays because `SimulationResult.save_json` serializes
  metadata with `default=str`), the ECG→PPG offset statistics and the length
  bookkeeping go to `metadata`. Any upstream `print()` output is captured into
  `metadata.upstream_stdout`.

## 7. Known upstream behaviours and deviations (kept as delivered, not "fixed")

Upstream code vs. paper:
- `bc`, `bf`, `a`, `b` are randomized by `randomize()` although the paper fixes them (0.1, 0.28 Hz, 1.2, 0.075).
- T-wave symmetry range is [1, 5] in code (`ecg_symmetry_high.t`), [1, 3] in paper Table II.
- The LF/HF/VLF spectral HRV branch (`hrv_method1=False`, `bi_lf/hf/vlf`, `*_power`, `bi_hrvc`) is not described in the paper.
- `randomize()` never randomizes `mu_new` (beat_interval_generator.py:243 assigns a stray `step_size`); `step_min`/`step_max` are dead fields (not exposed).
- PPG waveform parameters are drawn jointly from one uniform number upstream (ppg_generator.py:138-141); SensorSim samples them independently.
- The realized ECG/PPG wave height scales with each beat's RR interval (`cumulative_trapezoid(..., dx=1/fs)` in signal_generator.py:68).
- `point_freq` is a fraction of the *noise source's* Nyquist (noise_generator.py:304): fs/2 for `model`, 100 Hz for `baseline_wander`/`muscle_artifact`, ~50 Hz for `walking`/`hand_movement`; out-of-range values are re-drawn with a `print()`.
- Clean signals are min-max normalized to [0, 1] (signal_generator.py:71); noise is added afterwards without renormalization (noise_generator.py:487), so noisy output can leave [0, 1].
- `combine_signal_noise` (noise_generator.py:490) does not crop the artifact label array; the wrapper crops all label arrays to `D·fs`.

ECG/PPG timing ("shared RR intervals, independently cropped, random phase offset"):
- Each generator crops its own random 0-0.25 s start (ecg_generator.py:97, ppg_generator.py:99), so the ECG→PPG phase is random per candidate (measured median PPG-peak minus R-peak offset −0.35 … −0.08 s over seeds).
- The R peak sits at the beat midpoint (ecg_generator.py:88) while the PPG systolic peak sits at a fixed phase fraction of the beat, so the per-beat offset also varies with RR within one signal (~0.05 s spread). The two channels share heartbeats but are not strictly synchronized paired channels; the user chose to accept this and report the measured offsets in `metadata` (`ppg_minus_r_offset_{median,min,max}_s`, `ppg_minus_r_pair_count`).

SensorSim-side deviations:
- ECG `width` defaults: upstream's single defaults (0.15, 0.1, 0.1, 0.1, 0.5) lie outside upstream's own randomization ranges, so `PARAMETERS.json` uses the range midpoints (0.075, 0.055, 0.0725, 0.055, 0.1475).
- `bi_bf` range written ascending [0.2, 0.3333] (upstream `bf_rng=[1/3, 1/5]`).
- SensorSim's sampler draws `*_noise_point_freq` and `bi_vlf` log-uniformly (range spans ≥100×, `samplers.py`), upstream draws linearly.
- With `bi_hrv_method1` pinned true, `bi_lf/hf/vlf`, `*_power`, `bi_hrvc` are sampled and recorded but have no effect (upstream zeroes `hrvc`).
- `generated_beat_intervals_s` is the full RR sequence generated with margin (at 60 bpm and 30 s: 46 beats requested, 44 generated for seed 7); only the first ~`duration_s` seconds fall inside the output window. `observed_ecg_r_count`/`observed_ppg_peak_count` count labelled peaks inside the window.
- `agents/simulator/sampling/samplers.py` now shuffles each path root's assignment list with an RNG derived from `plan.seed` (this engine has ten path roots; without the shuffle they would flip together across candidate indices). Per-root counts are unchanged; candidate order for other engines with path roots changes, their leaf-sampling stream does not.
- `test/test_batch_simulator/run_ecg_batch_full.py` now uses `MODALITY = "ecg_vitals"` so it keeps targeting Pulse.

## 8. Verifying

```bash
cd /u/siruili3ucla/SensorSim
uv run python auto_discovery_tmp/onboarding_contract/audit_current_engine.py utu_biosignal
uv run python test/test_utu_biosignal_engine.py            # or: uv run python -m pytest -q test/test_utu_biosignal_engine.py
uv run python -m pytest -q tests/simulator/test_samplers.py tests/simulator/test_constraints.py tests/simulator/test_sampling_end2end.py tests/simulator/test_schema.py
uv run python -m agents.simulator generate --modality ecg --n 3 --seed 1 -v --query "Resting adult ECG and finger PPG, 30 s, mild motion artifact" --output-dir /tmp/utu_batch
```
