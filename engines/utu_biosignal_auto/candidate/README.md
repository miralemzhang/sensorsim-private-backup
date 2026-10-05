# Candidate: UTU Synthetic Biosignal Generator (reproduction)

Reproduction of the simulator in **"Flexible framework for generating synthetic
electrocardiograms and photoplethysmograms"**, Karhinoja, Vasankari, Sirkiä, Airola,
Wong, Kaisti, *arXiv:2408.16291v1* [cs.LG], 29 Aug 2024.

Built **only** from the in-paper equations (Eqs 1–6, Appendices A-B..A-E) and the
Table II parameter ranges, verified against `/inputs/paper/paper.txt` and the page
images `/inputs/paper/pages/pNN.png`. The target GitHub implementation
(`UTU-Health-Research/framework_for_synthetic_biosignals`, [txt L1177-1179]) was **not**
retrieved, imported or reconstructed. Citations use `[txt L####]` (paper.txt lines) and
`[pNN]` (page image), matching the evidence ledger (`/inputs/ledger/ledger.md`).

## Files
- `engine.py` — the science. Three subsystems: (A) beat intervals, (B) waveform,
  (C) noise, plus the top-level `generate(request)`.
- `runner.py` — file RPC: `python runner.py REQUEST.json RESPONSE.json` (PROTOCOL.md).
- `DEFAULT_REQUEST.json` — one supported request → default single-lead ECG.
- `PARAMETERS.json` — every public parameter with its in-paper source / CHOICE.
- `validate.py` — optional self-diagnostics (determinism, wave ordering, DFA, PSD slope).

## Run
```
/runtime/python/bin/python3.12 runner.py DEFAULT_REQUEST.json RESPONSE.json
```
Interpreter/dependencies are frozen in `/inputs/sensorsim/RUNTIME.json`
(`/runtime/python/bin/python3.12`, numpy 2.5.3, scipy 1.18.1). `runner.py` pins
`MKL/OMP/OPENBLAS_NUM_THREADS=1` before importing numpy and seeds `default_rng` from the
request, so runs are bit-reproducible.

## The DEFAULT mechanism (ledger `model_digest e6f46a56…`)
Single-lead **ECG** = parametric Gaussian-derivative waveform (Eqs 3–4, App A-D/A-E) over
beat intervals from Eq (1) + App A-B, **plus** additive **model-PSD** noise (Eq 6) via
complex-Gaussian spectral randomization + IFFT. No external datasets are required.
Off by default (all optional, none of their resources admitted): HR step change,
mains point-frequency, MIT-BIH NST artifact augmentation, MIT-BIH AF intervals.
PPG is an in-paper **variant** (`{"modality":"ppg"}`).

---

## Equations implemented (verbatim), with locations

**A. Beat intervals**
- Eq (1) [txt L231-248, p02]: `θ_i = µ + β·sin(2π f_b t_{i-1}) + γ_i`,
  `t_{i-1}=Σ_{j<i} θ_j`, `t_0=0` (forward recursion; `t_{i-1}` = running sum *before* θ_i).
- γ (App A-B) [txt L1075-1095, **p07 image verified**]:
  `γ_i = 0.05·Σ_{j≤i} y_j·Θ(k_j+j−i)`,
  `y_i = x_i·√(1 + (b/k_i)·Σ_{j=0}^{k_i−1} y²_{i−k_i+j})`,
  `k_i ~ ⌊Pareto(6,a)⌋`, `x_i ~ N(0,σ²)`, `Θ(m)=1 if m>0 else 0`.
- Eq (2)/App A-C step [txt L325-347, L1096-1129] (OFF by default):
  `θ_i = µ + (µ′−µ)·S((i−d)/τ) + ε_i`, `S(x)=1/(1+e^{−x})`, `d=l·T/µ`.

**B. Waveform**
- Phase (App A-D) [txt L1130-1144]: irregular sawtooth `x(t)`; within cycle *k*,
  `x=(t−T_{k-1})/θ_k`, `ϕ=2πx−π`.
- Derivative/complete signal (Eq 4, App A-E) [txt L382-403, L1145-1173, **p07 verified**]:
  `g(ϕ;j) = −(2π m_j a_j·arg_j/w_j²)·exp(−m_j·arg_j²/(2w_j²))`,
  `ECG = ∫ Σ_{P,Q,R,S,T} g dt` (trapezoid). See **Waveform sign** below for `arg_j`.

**C. Noise**
- Eqs (5)/(6) [txt L422-435]: `PSD(f)=c·(1/f^α)/P̄ + σ²`.
- Randomization [txt L436-467]: `R_i=√(PSD_i)·z_i/2`, `z_i=a_i+i b_i`, `a_i,b_i~N(0,1)`;
  `R(−f)=R(f)*`, `R(0)=0`; IFFT → real. Standardize by std, scale by amplitude [txt L566-572].

---

## Resolution of every open ambiguity (ledger `identifiability_and_ambiguities.md`)

**#1 Sampling rate `f_s` — not in paper.** CHOICE: **250 Hz**, exposed (`fs`). Common
single-lead ECG rate. Used only to map θ (s)→samples (App A-D) and to build the noise IFFT
grid. Nothing scientific depends on the specific value; changing it rescales sample counts.

**#2 HR-step `τ` mapping / `t_i` vs `t_{i-1}` / `d` units.** We use the **beat index** `i`
(0-based) in `S((i−d)/τ)` per App A-C, take **τ directly from Table II** ([1,10], default 5;
consistent with `1/τ∈[0.1,1]` in Eq 2), and set **`d = l·T/µ` in beat-index units** (`T` =
`duration_s`; `T/µ` ≈ number of beats). The main-text `ε_i` is written with `t_i` while
Eq (1) uses `t_{i-1}`; we use **`t_{i-1}` in both** for internal consistency with Eq (1)
(treated as an OCR/typographic inconsistency). The "input value 1→99.5%, 2→90.5%,
3→76.2% over five beats" text is *explanatory only*: solving `2·S(u)−1 = {0.995,0.905,0.762}`
gives edge arguments `u ≈ {5.99, 3.00, 2.00} = 6/n`, i.e. the sigmoid argument at the
transition edge is `≈ 6/(input value)`. We do **not** need this mapping because `τ` is
exposed directly; it is recorded for transparency. (HR step is OFF by default.)

**#3 Eq (6) normalization.** `P̄` = **arithmetic mean of `1/f^α` over the positive
frequency grid** `f_k=k·df, k≥1` (DC excluded, so `1/f^α` is never evaluated at `f=0`).
Order: normalize `1/f^α` by `P̄`, **then** scale by `c`, **then** add `σ²` — so 1/f power
and white power are independently adjustable (paper's stated intent). Sec III-D's "model PSD
normalized by dividing with its average power" [txt L577] is read as the *same* `P̄` step
(no second global normalization). Because the time-domain noise is subsequently standardized
by its std and rescaled by an amplitude, the overall PSD scale (the `/2`, `P̄`, IFFT norm)
affects only the **shape** across frequency, not the final noise level.

**#4 IFFT frequency-grid.** `df = f_s/N`, `N = round(f_s·duration_s)`. We build the
one-sided rFFT grid `f_k=k·df, k=0..⌊N/2⌋` (`numpy.rfftfreq`). `R(0):=0` (DC). For `k≥1`,
`R_k=√(PSD_k)·z_k/2`. `numpy.fft.irfft` enforces Hermitian symmetry `R(−f)=R(f)*` and returns
a **real** length-`N` series — exactly the paper's `(R_k)_{k=−n..n}→` real IFFT. For even `N`
the Nyquist bin (`k=N/2`) is made real (irfft uses only its real part). Noise length = signal
length `N`.

**#5 Integration constant / baseline.** After the trapezoid integral (App A-E) we
**(a) remove a linear trend** (the integration constant / slow drift) and **(b) subtract the
median** so the isoelectric baseline (TP segment, where the signal spends most time) sits at
`~0`. This realizes the paper's statement that the integral "smooths over baseline
differences". (The per-beat net integral of the derivative is ≈0 because each reconstructed
Gaussian returns to ≈0 at the cycle boundary, so drift is small; the detrend is a light touch.)

**#6 Non-randomized default wave values.** = **midpoints of Table II ranges**, with the
paper's fixed points kept exact: `R.d=0`; waves without an `m` entry use `m=1`; `T.m` default
= midpoint of `[1,3] = 2`. (`engine.default_waves`.) Rationale: Fig 4 shows low/high/default;
the natural non-randomized default is the range centre. All overridable via `waves`.

**#7 γ Pareto convention & boundary.** `Pareto(6,a)` read as **scale/minimum `x_m=6`,
shape/tail index `a`** (standard `Pareto(x_m,α)`); sampled `k_i=⌊6·(numpy.pareto(a)+1)⌋ ≥ 6`.
`⌊·⌋` = floor. For `i<k_i` the window `i−k_i..i−1` runs off the array start; out-of-range
`y` are treated as **0** (sum over the available prefix) with the divisor kept as `b/k_i`.

**#8 Carried discrepancies.**
- **γ `a`**: Table II `1.2` vs paper default **`1.02`** (max DFA correlation, Fig SI3
  [txt L730-732]). Default uses **1.02**; 1.2 kept only as the Table II randomization entry.
- **Noise ranges**: text `α∈[0,5], c∈[0,2], σ²∈[0,2]` (definitional) vs Table II
  `α∈[0.005,0.25], c∈[0,0.15], σ²∈[0,0.1]` (sampling). **Resolved in favour of Table II**
  sampling ranges for defaults/randomization; text bounds recorded in `PARAMETERS.json`.

---

## Waveform sign (documented model correction)

Appendix A-E writes `g(ϕ;j)` with argument `(ϕ + d_j·π)`. Its reconstructed Gaussian bump
peaks where the argument is 0, i.e. `ϕ=−d_j·π`, i.e. `x=(1−d_j)/2`. With **Table II's d signs**
(P `d<0`, T `d>0`) this places the waves in the **reverse** order `T,S,R,Q,P` within a cycle —
not a physiological ECG. The established prior model this paper builds on
(McSharry et al. 2003, ref [8]) places **P at a negative phase angle (before R)** and
**T at a positive angle (after R)**, which is consistent with Table II's d signs **only** if
the bump is centred at `ϕ=+d_j·π`, i.e. `arg_j = ϕ − d_j·π`.

We therefore default to **`wave_sign="physiological"`** (`arg = ϕ − d·π`), which reproduces the
correct **P,Q,R,S,T** ordering and the paper's figures. `wave_sign="literal_appendix"` selects
the verbatim `arg = ϕ + d·π` (mirror image) for transparency/audit. This is a *model* decision
(the literal appendix expression is internally inconsistent with Table II's sign convention and
the paper's own ECG figures), documented here and exposed as a parameter.

Verification (`validate.py`): with the default, the first beat's peak sample indices satisfy
`P < Q < R < S < T`, and `|R| ≫ |P|,|T| ≫ |Q|,|S|`, as expected for an ECG.

---

## Output (RESPONSE.json)
`modality, fs, duration_s, n_samples, seed, signal` (noisy), `clean_signal, noise,
beat_intervals` (θ covering the record), `labels` (ECG: `P, QRS, T, Q, S` sample-index lists;
PPG: `Sys, Dias`), `noise_level` (`amplitude_abs, noise_std, clean_std, snr_db`), and `meta`
(all resolved parameters, wave table, γ/noise params, `Pbar`, `wave_sign`). These are the
paper's stated outputs: noisy biosignal + noise-level label + segmentation event labels
(P/QRS/T for ECG) [txt L79-80, L955-958].

## What is NOT reproduced (and why)
Measured-noise PSDs (walking / hand-movement / muscle / baseline wander, refs [7],[24]),
MIT-BIH NST artifact augmentation (ref [24]), and MIT-BIH AF/arrhythmia intervals (ref [23])
all require external data that is **not an admitted resource**; they are disabled stubs
(`artifact`, `af_intervals`, `noise.mains` present but gated/off). Enabling `artifact` or
`af_intervals` raises `NotImplementedError` by design.

## Diagnostics observed (not target-truth; internal consistency only)
- Physiological ECG morphology: `P<Q<R<S<T`, R dominant, baseline ≈0, HR ≈ 60/µ.
- Determinism: identical output for a fixed seed; different for different seeds.
- Noise: log-log periodogram slope tracks `−α` (α↑ ⇒ steeper); noise level = requested SNR.
- Beat-interval DFA: exponent ≈1.1 at `a=1.02` (long-term correlation, "healthy awake")
  and lower for larger `a`, qualitatively matching the paper's Fig SI3 claim.

These are self-consistency checks against the paper's *equations*, not against the target
implementation or private reference waveforms.
