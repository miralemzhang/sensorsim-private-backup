"""
engine.py -- Science core for the candidate reproduction of the UTU synthetic
biosignal generator described in:

  "Flexible framework for generating synthetic electrocardiograms and
   photoplethysmograms", Karhinoja, Vasankari, Sirkia, Airola, Wong, Kaisti,
   arXiv:2408.16291v1 [cs.LG], 29 Aug 2024.

This module implements ONLY the in-paper equations (Eqs 1-6, Appendices A-B..A-E)
and the Table II parameter ranges.  It does NOT use, import or reconstruct the
target GitHub implementation (UTU-Health-Research/framework_for_synthetic_biosignals).

Evidence citations use the ledger convention:
  [txt L####]  = /inputs/paper/paper.txt line range (verified against page images)
  [pNN]        = /inputs/paper/pages/pNN.png

Three subsystems (paper Sec III, Fig 1):
  A. Beat-interval generation  -- Eq (1) + Appendix A-B (gamma), optional Eq (2)/A-C step
  B. Waveform generation       -- Eqs (3)/(4) + Appendices A-D (phase) / A-E (complete signal)
  C. Noise generation          -- Eqs (5)/(6) + spectral randomization -> IFFT

Every implementation choice that is NOT pinned by the paper is centralised here and in
DEFAULTS / documented in README.md.  Such choices are flagged with  # CHOICE:.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Tuple, Optional

import numpy as np
from scipy.integrate import cumulative_trapezoid


# ---------------------------------------------------------------------------
# Table II -- MODEL PARAMETERS (verbatim ranges)  [DIRECT txt L965-998, p06]
# Stored as (low, high); a fixed scalar is stored as (v, v).
# ---------------------------------------------------------------------------
TABLE_II = {
    "ecg": {
        # wave: {d:(lo,hi), a:(lo,hi), w:(lo,hi), m:(lo,hi)}   m absent -> symmetric (m=1)
        "P": {"d": (-0.18, -0.12), "a": (0.05, 0.20), "w": (0.065, 0.085)},
        "Q": {"d": (-0.05, -0.03), "a": (-0.20, -0.05), "w": (0.03, 0.08)},
        "R": {"d": (0.0, 0.0),     "a": (0.80, 1.20), "w": (0.06, 0.085)},
        "S": {"d": (0.03, 0.05),   "a": (-0.20, -0.05), "w": (0.03, 0.08)},
        "T": {"d": (0.20, 0.25),   "a": (0.10, 0.60), "w": (0.085, 0.21), "m": (1.0, 3.0)},
    },
    "ppg": {
        "Sys":  {"d": (-0.32, -0.22), "a": (0.50, 1.00), "w": (0.50, 0.90)},
        "Dias": {"d": (0.06, 0.16),   "a": (0.50, 0.90), "w": (1.70, 2.10)},
    },
    # Beat interval  [txt L977-978]
    "beat": {"mu": (0.4, 1.2), "beta": (0.1, 0.1), "f_b": (0.28, 0.28)},
    # gamma long-term component  [txt L979-980]; note a=1.2 is the Table-II randomisation
    # entry, but the paper's *default* is a=1.02 (max DFA correlation, Fig SI3) [txt L730-732].
    "gamma": {"a": (1.2, 1.2), "b": (0.075, 0.075), "sigma": (0.45, 0.55)},
    # Noise (Table II sampling ranges; text Eq5/6 gives wider definitional bounds) [txt L982]
    "noise": {"alpha": (0.005, 0.25), "c": (0.0, 0.15), "sigma2": (0.0, 0.1)},
    # HR step  [txt L983-984]
    "hr_step": {"mu_prime": (0.3, 2.0), "l": (0.0, 1.0), "tau": (1.0, 10.0)},
}

# Waves that carry an explicit asymmetry parameter m in Table II (else m defaults to 1)
_WAVE_ORDER = {"ecg": ["P", "Q", "R", "S", "T"], "ppg": ["Sys", "Dias"]}


def _mid(rng_pair: Tuple[float, float]) -> float:
    return 0.5 * (rng_pair[0] + rng_pair[1])


def default_waves(modality: str) -> List[Dict]:
    """Non-randomised default wave parameters = midpoints of Table II ranges.

    CHOICE: The paper tabulates *ranges* only (Table II); it gives point values for
    R.d=0 and (implicitly) m=1 for waves without an m entry.  For a single documented
    'default' signal we take the midpoint of each range (Fig 4 shows low/high/default;
    the natural non-randomised default is the range centre).  T.m midpoint = 2.
    [ambiguity #6 in ledger]  These are all overridable via the request.
    """
    tab = TABLE_II[modality]
    waves = []
    for name in _WAVE_ORDER[modality]:
        p = tab[name]
        waves.append({
            "name": name,
            "d": _mid(p["d"]),
            "a": _mid(p["a"]),
            "w": _mid(p["w"]),
            "m": _mid(p["m"]) if "m" in p else 1.0,
        })
    return waves


# ---------------------------------------------------------------------------
# DEFAULTS -- the documented single default mechanism (ledger model_digest e6f46a56)
# ---------------------------------------------------------------------------
DEFAULTS: Dict = {
    "modality": "ecg",
    "fs": 250.0,            # CHOICE: sampling rate; NOT stated in paper. 250 Hz is a common
                            # single-lead ECG rate. Exposed parameter. [ambiguity #1]
    "duration_s": 10.0,     # CHOICE: default record length (standard 10 s ECG strip).
    "seed": 12345,          # RNG seed for determinism (exposed).
    "min_interval": 0.2,    # CHOICE: numerical floor (s) on beat interval (<=300 bpm) so the
                            # App A-D sawtooth never divides by a non-positive interval.
    "wave_sign": "physiological",  # CHOICE: see build_waveform docstring (sign resolution).

    "beat": {"mu": 0.8, "beta": 0.1, "f_b": 0.28},  # mu midpoint-ish (~75 bpm); beta,f_b Table II
    "gamma": {"a": 1.02, "b": 0.075, "sigma": 0.5,  # a=1.02 paper default; b Table II; sigma mid
              "scale": 0.05, "pareto_scale": 6.0},

    "hr_step": {"enabled": False, "mu_prime": 0.6, "l": 0.5, "tau": 5.0},

    "noise": {
        "enabled": True,
        "alpha": _mid(TABLE_II["noise"]["alpha"]),    # 0.1275
        "c": _mid(TABLE_II["noise"]["c"]),            # 0.075
        "sigma2": _mid(TABLE_II["noise"]["sigma2"]),  # 0.05
        # CHOICE: paper randomises a noise *amplitude* whose range is NOT tabulated.
        # We express it relative to the clean-signal std for interpretability.
        "amplitude_rel": 0.1,      # noise std = 10% of clean-signal std by default
        "amplitude_abs": None,     # if set, overrides amplitude_rel (absolute std)
        "mains": {"enabled": False, "freq": None, "power": 1.0},  # optional point-frequency stub
    },

    # External-resource-gated options (NOT admitted -> disabled stubs)
    "artifact": {"enabled": False},        # MIT-BIH NST artifact augmentation [txt L468-475]
    "af_intervals": {"enabled": False},    # MIT-BIH AF/arrhythmia intervals    [txt L348-353]

    "return_arrays": {"clean": True, "noise": True},
    "waves": None,   # optional list of per-wave overrides
}


# ===========================================================================
# A. BEAT-INTERVAL GENERATION
# ===========================================================================

def generate_gamma(n: int, a: float, b: float, sigma: float,
                   scale: float, pareto_scale: float,
                   rng: np.random.Generator) -> Dict[str, np.ndarray]:
    """Long-term-correlation component gamma_i -- Appendix A-B  [txt L1075-1095, p07].

        gamma_i = scale * sum_{j=1..i} y_j * Theta(k_j + j - i)         (scale = 0.05)
        y_i     = x_i * sqrt(1 + (b/k_i) * sum_{j=0..k_i-1} y^2_{i-k_i+j})
        k_i     ~ floor(Pareto(pareto_scale=6, shape=a))
        x_i     ~ N(0, sigma^2)
        Theta(m)= 1 if m>0 else 0

    Indexing is 0-based here (paper is 1-based); the relative offsets (k_j + j - i)
    are convention-independent.  Theta(k_j+j-i)>0  <=>  i < j+k_j  <=> innovation j
    is "active" for samples i in [j, j+k_j-1] (a run of length k_j).

    CHOICE (Pareto convention, ambiguity #7): 'Pareto(6, a)' is read as
    scale/minimum x_m = 6 and shape (tail index) = a, matching the standard Pareto
    parameterisation Pareto(x_m, alpha).  Sampled as x_m*(1+G) with G~numpy Lomax(a),
    i.e. k_i = floor(6*(rng.pareto(a)+1)) >= 6.

    CHOICE (boundary, ambiguity #7): for i < k_i the window i-k_i..i-1 runs off the
    start of the array; out-of-range y are treated as 0 (sum over the available
    prefix) while the divisor stays b/k_i as written.
    """
    x = rng.normal(0.0, sigma, size=n)                       # x_i ~ N(0, sigma^2)
    k = np.floor(pareto_scale * (rng.pareto(a, size=n) + 1.0)).astype(np.int64)
    k = np.maximum(k, 1)

    y = np.zeros(n, dtype=np.float64)
    for i in range(n):
        ki = int(k[i])
        lo = i - ki
        if lo < 0:
            lo = 0
        if i > lo:
            w = y[lo:i]
            ssq = float(np.dot(w, w))
        else:
            ssq = 0.0
        y[i] = x[i] * math.sqrt(1.0 + (b / ki) * ssq)

    gamma = np.zeros(n, dtype=np.float64)
    for j in range(n):
        end = j + int(k[j])          # active i in [j, j+k_j-1]  -> slice end exclusive
        if end > n:
            end = n
        gamma[j:end] += y[j]
    gamma *= scale
    return {"gamma": gamma, "k": k, "y": y, "x": x}


def generate_intervals(gamma: np.ndarray, mu: float, beta: float, f_b: float,
                       min_interval: float, hr_step: Dict, T_len: float) -> np.ndarray:
    """Beat intervals theta_i -- Eq (1)  [txt L231-248], optional step Eq (2)/A-C.

    Eq (1):  theta_i = mu + beta*sin(2*pi*f_b*t_{i-1}) + gamma_i,
             t_{i-1} = sum_{j<i} theta_j,  t_0 = 0.
    Forward recursion: t_{i-1} is the running cumulative sum BEFORE adding theta_i.

    Step change (Eq 2 / App A-C), OFF by default:
             theta_i = mu + (mu'-mu)*S((i-d)/tau) + eps_i,  eps_i = beta*sin(2*pi*f_b*t_{i-1}) + gamma_i
             S(x) = 1/(1+exp(-x)),  d = l*T/mu  (beat-index units), i = 0-based beat index.

    CHOICE (ambiguity #2): the main text writes eps_i with t_i whereas Eq (1) uses
    t_{i-1}; we use t_{i-1} in BOTH branches for internal consistency with Eq (1)
    (Appendix A-C uses the beat index i for the sigmoid argument, which we follow).
    tau is taken directly from Table II ([1,10]); the '5-beat / input-value' calibration
    text is only explanatory (see README) and is not needed once tau is exposed.
    """
    n = gamma.shape[0]
    theta = np.zeros(n, dtype=np.float64)
    t_prev = 0.0
    step_on = bool(hr_step.get("enabled", False))
    if step_on:
        mu_p = float(hr_step["mu_prime"]); l = float(hr_step["l"]); tau = float(hr_step["tau"])
        d = l * T_len / mu
    for i in range(n):
        eps = beta * math.sin(2.0 * math.pi * f_b * t_prev) + gamma[i]
        if step_on:
            s = 1.0 / (1.0 + math.exp(-((i - d) / tau)))
            ti = mu + (mu_p - mu) * s + eps
        else:
            ti = mu + eps
        if ti < min_interval:
            ti = min_interval
        theta[i] = ti
        t_prev += ti
    return theta


def estimate_num_beats(duration_s: float, min_interval: float) -> int:
    """Upper bound on beats needed to cover `duration_s` given the interval floor."""
    return int(math.ceil(duration_s / min_interval)) + 8


# ===========================================================================
# B. WAVEFORM (SIGNAL) GENERATION
# ===========================================================================

def build_waveform(theta: np.ndarray, fs: float, duration_s: float,
                   waves: List[Dict], wave_sign: str = "physiological"
                   ) -> Dict[str, np.ndarray]:
    """ECG/PPG waveform -- Eqs (3)/(4) + Appendices A-D / A-E  [txt L354-414, L1130-1173].

    Phase (App A-D):  x(t) is an irregular sawtooth; within cycle k (t in (T_{k-1},T_k])
    x = (t - T_{k-1})/theta_k ramps 0->1.  phi = 2*pi*x - pi in [-pi, pi].

    Derivative sum (App A-E):
        g(phi;j) = -(2*pi*m_j*a_j*arg_j / w_j^2) * exp(-m_j*arg_j^2/(2*w_j^2))
        ecg = sum_j g(phi;j);   ECG = integral(ecg dt)   (trapezoid over samples)

    SIGN RESOLUTION (documented model correction; ledger waveform note):
      The literal Appendix-E argument is arg_j = phi + d_j*pi, whose reconstructed
      Gaussian bump peaks at phi = -d_j*pi, i.e. x = (1 - d_j)/2.  With Table II's d
      signs (P d<0, T d>0) that places the waves in the *reverse* order T,S,R,Q,P and
      does not yield a physiological ECG.  The established prior model this paper builds
      on (McSharry et al. 2003, ref [8]) places P at a NEGATIVE phase angle (before R)
      and T at a POSITIVE angle (after R), which matches Table II's sign convention only
      if the bump is centred at phi = +d_j*pi, i.e. arg_j = phi - d_j*pi.  We therefore
      default to `wave_sign='physiological'` (arg = phi - d*pi), which reproduces the
      correct P,Q,R,S,T ordering and the paper's figures.  `wave_sign='literal_appendix'`
      selects the verbatim arg = phi + d*pi (mirror image) for transparency.
    """
    N = int(round(duration_s * fs))
    t = np.arange(N, dtype=np.float64) / fs

    T_cum = np.cumsum(theta)                              # T_k end times
    T_start = np.concatenate(([0.0], T_cum[:-1]))         # T_{k-1}

    beat_idx = np.searchsorted(T_cum, t, side="right")    # index of beat containing t
    beat_idx = np.clip(beat_idx, 0, theta.shape[0] - 1)

    x = (t - T_start[beat_idx]) / theta[beat_idx]
    x = np.clip(x, 0.0, 1.0)
    phi = (2.0 * x - 1.0) * np.pi

    flip = -1.0 if wave_sign == "physiological" else +1.0  # arg = phi + flip*d*pi
    deriv = np.zeros(N, dtype=np.float64)
    for wv in waves:
        d = float(wv["d"]); a = float(wv["a"]); w = float(wv["w"]); m = float(wv.get("m", 1.0))
        arg = phi + flip * d * np.pi
        deriv += -(2.0 * np.pi * m * a * arg / (w * w)) * np.exp(-m * arg * arg / (2.0 * w * w))

    raw = cumulative_trapezoid(deriv, dx=1.0 / fs, initial=0.0)
    sig = _baseline_correct(raw)

    return {
        "signal": sig, "deriv": deriv, "x": x, "phi": phi,
        "beat_idx": beat_idx, "T_start": T_start, "T_cum": T_cum, "N": N, "t": t,
        "flip": flip,
    }


def _baseline_correct(sig: np.ndarray) -> np.ndarray:
    """Per-signal baseline handling for the trapezoid integral (ambiguity #5).

    CHOICE: the App A-E integral is defined only up to an integration constant and may
    accumulate a slow drift.  We (a) remove a linear trend (integration-constant / drift)
    and (b) subtract the median so the isoelectric baseline (the level the signal spends
    most time at, i.e. the TP segment) sits at ~0.  This matches the paper's statement
    that integration 'smooths over baseline differences'.
    """
    n = sig.shape[0]
    if n < 2:
        return sig - (np.median(sig) if n else 0.0)
    idx = np.arange(n, dtype=np.float64)
    coef = np.polyfit(idx, sig, 1)
    detr = sig - np.polyval(coef, idx)
    return detr - np.median(detr)


def segmentation_labels(theta: np.ndarray, T_start: np.ndarray, waves: List[Dict],
                        fs: float, N: int, flip: float) -> Dict[str, List[int]]:
    """Sample indices of wave peaks per beat (P / QRS / T for ECG).

    Peak of wave j is where arg_j = 0.  With arg = phi + flip*d*pi and phi=(2x-1)pi:
        x_peak = (1 - flip*d_j)/2   ->   t_peak = T_{k-1} + x_peak*theta_k.
    For ECG we expose P (P wave), QRS (R peak) and T (T wave); Q,S onsets/offsets
    are also returned under 'Q'/'S' for convenience.  For PPG we expose Sys/Dias feet-peaks.
    """
    by_wave: Dict[str, List[int]] = {}
    wave_map = {wv["name"]: wv for wv in waves}
    for name, wv in wave_map.items():
        d = float(wv["d"])
        x_peak = 0.5 * (1.0 - flip * d)
        idxs: List[int] = []
        for k in range(theta.shape[0]):
            tp = T_start[k] + x_peak * theta[k]
            s = int(round(tp * fs))
            if 0 <= s < N:
                idxs.append(s)
        by_wave[name] = idxs

    labels: Dict[str, List[int]] = {}
    if "R" in wave_map:      # ECG
        labels["P"] = by_wave.get("P", [])
        labels["QRS"] = by_wave.get("R", [])
        labels["T"] = by_wave.get("T", [])
        labels["Q"] = by_wave.get("Q", [])
        labels["S"] = by_wave.get("S", [])
    else:                    # PPG
        labels["Sys"] = by_wave.get("Sys", [])
        labels["Dias"] = by_wave.get("Dias", [])
    return labels


# ===========================================================================
# C. NOISE GENERATION
# ===========================================================================

def model_psd(freqs_pos: np.ndarray, alpha: float, c: float, sigma2: float
              ) -> Tuple[np.ndarray, float]:
    """Model PSD -- Eqs (5)/(6)  [txt L422-435, p03].

        Eq5:  PSD(f) = 1/f^alpha + sigma^2
        Eq6:  PSD(f) := c*(1/f^alpha)/Pbar + sigma^2

    Pbar = arithmetic mean of (1/f^alpha) over the POSITIVE frequency grid (DC excluded,
    so 1/f^alpha is never evaluated at f=0).  [ambiguity #3]  Ordering: normalise 1/f^alpha
    by Pbar, then scale by c, then add sigma^2 -- so 1/f power and white power are
    independently adjustable, as stated in the paper.
    """
    one_over = 1.0 / np.power(freqs_pos, alpha)
    Pbar = float(np.mean(one_over))
    psd = c * one_over / Pbar + sigma2
    return psd, Pbar


def generate_noise(N: int, fs: float, alpha: float, c: float, sigma2: float,
                   amplitude_abs: float, mains: Dict, rng: np.random.Generator
                   ) -> Dict:
    """Time-domain noise from the model PSD -- spectral randomization + IFFT [txt L436-467].

    Grid construction (ambiguity #4):
      df = fs/N.  Use the one-sided rFFT grid f_k = k*df, k=0..floor(N/2) (numpy.rfftfreq).
      DC (k=0) is fixed to 0 (R(0):=0).  For k>=1 randomise:
          R_k = sqrt(PSD_k) * z_k / 2 ,   z_k = a_k + i*b_k,  a_k,b_k ~ N(0,1).
      numpy.fft.irfft enforces Hermitian (conjugate) symmetry R(-f)=R(f)* and returns a
      real length-N series -- exactly the paper's construction R_{-n..n} -> real IFFT.
      For even N the Nyquist bin (k=N/2) is made real (irfft uses only its real part).

    Amplitude standardization [txt L566-572]: divide the time-domain noise by its std,
    then multiply by the (randomised) amplitude.
    """
    freqs = np.fft.rfftfreq(N, d=1.0 / fs)     # length N//2 + 1, freqs[0]=0
    pos = freqs[1:]
    psd_pos, Pbar = model_psd(pos, alpha, c, sigma2)

    if mains.get("enabled", False):
        fm = mains.get("freq", None)
        nyq = fs / 2.0
        if fm is None:
            fm = rng.uniform(0.0, nyq)         # point freq random in (0, Nyquist) [txt L572-574]
        bidx = int(np.argmin(np.abs(pos - fm)))
        psd_pos[bidx] += float(mains.get("power", 1.0))
        mains_freq_used = float(pos[bidx])
    else:
        mains_freq_used = None

    a = rng.standard_normal(pos.shape[0])
    b = rng.standard_normal(pos.shape[0])
    z = a + 1j * b
    R_pos = np.sqrt(psd_pos) * z / 2.0

    R_half = np.empty(freqs.shape[0], dtype=np.complex128)
    R_half[0] = 0.0                             # R(0) := 0
    R_half[1:] = R_pos
    if N % 2 == 0:                              # make Nyquist real
        R_half[-1] = R_half[-1].real + 0j

    noise = np.fft.irfft(R_half, n=N)
    std = float(np.std(noise))
    if std > 0.0:
        noise = noise / std
    noise = noise * amplitude_abs

    return {"noise": noise, "Pbar": Pbar, "std_before_scale": std,
            "mains_freq_used": mains_freq_used}


# ===========================================================================
# TOP-LEVEL DRIVER
# ===========================================================================

def _merge(defaults: Dict, override: Optional[Dict]) -> Dict:
    out = {}
    for k, v in defaults.items():
        if isinstance(v, dict):
            ov = (override or {}).get(k) if override else None
            out[k] = _merge(v, ov if isinstance(ov, dict) else None)
        else:
            out[k] = v
    if override:
        for k, v in override.items():
            if k not in defaults:
                out[k] = v
            elif not isinstance(defaults[k], dict):
                out[k] = v
    return out


def generate(request: Optional[Dict] = None) -> Dict:
    """Generate one synthetic biosignal from a (partial) request dict.

    Returns a JSON-serialisable response dict:
      signal (noisy), clean_signal, noise, fs, n_samples, duration_s, modality,
      beat_intervals, labels {P,QRS,T,...}, noise_level {...}, meta {params, seed, ...}.
    """
    cfg = _merge(DEFAULTS, request or {})

    modality = cfg["modality"]
    if modality not in ("ecg", "ppg"):
        raise ValueError(f"modality must be 'ecg' or 'ppg', got {modality!r}")

    # Gated / not-yet-admitted resource branches -------------------------------
    if cfg["artifact"].get("enabled", False):
        raise NotImplementedError(
            "artifact augmentation requires MIT-BIH NST data (ref [24]) which is NOT an "
            "admitted resource; this branch is a disabled stub.")
    if cfg["af_intervals"].get("enabled", False):
        raise NotImplementedError(
            "AF/arrhythmia measured intervals require MIT-BIH Arrhythmia DB (ref [23]) "
            "which is NOT an admitted resource; this branch is a disabled stub.")

    fs = float(cfg["fs"])
    duration_s = float(cfg["duration_s"])
    seed = int(cfg["seed"])
    min_interval = float(cfg["min_interval"])
    rng = np.random.default_rng(seed)

    beat = cfg["beat"]; gm = cfg["gamma"]
    mu = float(beat["mu"]); beta = float(beat["beta"]); f_b = float(beat["f_b"])

    # --- A. beat intervals ---------------------------------------------------
    n_beats = estimate_num_beats(duration_s, min_interval)
    gres = generate_gamma(n_beats, a=float(gm["a"]), b=float(gm["b"]),
                          sigma=float(gm["sigma"]), scale=float(gm["scale"]),
                          pareto_scale=float(gm["pareto_scale"]), rng=rng)
    theta = generate_intervals(gres["gamma"], mu=mu, beta=beta, f_b=f_b,
                               min_interval=min_interval, hr_step=cfg["hr_step"],
                               T_len=duration_s)
    if float(np.sum(theta)) < duration_s:
        # Extremely unlikely given the interval floor, but guarantee coverage.
        raise RuntimeError("generated beats do not cover requested duration; "
                           "increase estimate_num_beats margin")

    # --- B. waveform ---------------------------------------------------------
    waves = cfg["waves"] if cfg["waves"] else default_waves(modality)
    # normalise wave dicts (ensure name present)
    norm_waves = []
    for i, wv in enumerate(waves):
        w2 = dict(wv)
        w2.setdefault("name", _WAVE_ORDER[modality][i] if i < len(_WAVE_ORDER[modality]) else f"w{i}")
        w2.setdefault("m", 1.0)
        norm_waves.append(w2)

    wf = build_waveform(theta, fs, duration_s, norm_waves, wave_sign=cfg["wave_sign"])
    clean = wf["signal"]
    N = wf["N"]

    labels = segmentation_labels(theta, wf["T_start"], norm_waves, fs, N, wf["flip"])

    # --- C. noise ------------------------------------------------------------
    noise_cfg = cfg["noise"]
    clean_std = float(np.std(clean)) if clean.size else 0.0
    if noise_cfg.get("enabled", True):
        if noise_cfg.get("amplitude_abs", None) is not None:
            amp_abs = float(noise_cfg["amplitude_abs"])
        else:
            amp_abs = float(noise_cfg["amplitude_rel"]) * clean_std
        nres = generate_noise(N, fs, alpha=float(noise_cfg["alpha"]),
                              c=float(noise_cfg["c"]), sigma2=float(noise_cfg["sigma2"]),
                              amplitude_abs=amp_abs, mains=noise_cfg["mains"], rng=rng)
        noise = nres["noise"]
        Pbar = nres["Pbar"]
        mains_used = nres["mains_freq_used"]
    else:
        noise = np.zeros(N, dtype=np.float64)
        amp_abs = 0.0
        Pbar = None
        mains_used = None

    noisy = clean + noise

    noise_std = float(np.std(noise)) if noise.size else 0.0
    snr_db = (10.0 * math.log10((clean_std ** 2) / (noise_std ** 2))
              if noise_std > 0 and clean_std > 0 else None)

    # --- assemble response ---------------------------------------------------
    resp: Dict = {
        "modality": modality,
        "fs": fs,
        "duration_s": duration_s,
        "n_samples": int(N),
        "seed": seed,
        "signal": noisy.tolist(),
        "beat_intervals": theta[: int(np.searchsorted(wf["T_cum"], duration_s, "right")) + 1].tolist(),
        "labels": labels,
        "noise_level": {
            "amplitude_abs": amp_abs,
            "amplitude_rel_to_clean_std": (amp_abs / clean_std) if clean_std > 0 else None,
            "noise_std": noise_std,
            "clean_std": clean_std,
            "snr_db": snr_db,
            "enabled": bool(noise_cfg.get("enabled", True)),
        },
        "meta": {
            "paper": "arXiv:2408.16291v1",
            "wave_sign": cfg["wave_sign"],
            "waves": norm_waves,
            "beat": {"mu": mu, "beta": beta, "f_b": f_b},
            "gamma": {"a": float(gm["a"]), "b": float(gm["b"]), "sigma": float(gm["sigma"]),
                      "scale": float(gm["scale"]), "pareto_scale": float(gm["pareto_scale"])},
            "hr_step": cfg["hr_step"],
            "noise_params": {"alpha": float(noise_cfg["alpha"]), "c": float(noise_cfg["c"]),
                             "sigma2": float(noise_cfg["sigma2"]),
                             "Pbar": Pbar, "mains_freq_used": mains_used,
                             "enabled": bool(noise_cfg.get("enabled", True))},
            "min_interval": min_interval,
            "n_beats_generated": int(n_beats),
        },
    }
    ra = cfg["return_arrays"]
    if ra.get("clean", True):
        resp["clean_signal"] = clean.tolist()
    if ra.get("noise", True):
        resp["noise"] = noise.tolist()
    return resp
