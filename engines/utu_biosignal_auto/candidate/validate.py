#!/usr/bin/env python3
"""
validate.py -- optional self-diagnostics for the candidate simulator.

These are INTERNAL CONSISTENCY checks against the paper's equations only. They do NOT
compare against the target implementation or any private reference waveform.

Run:  /runtime/python/bin/python3.12 validate.py
Exit code 0 if all boolean checks pass.
"""
import os
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

import numpy as np
import engine


def _dfa_alpha(x, scales):
    x = np.asarray(x, float)
    y = np.cumsum(x - x.mean())
    F = []
    for s in scales:
        s = int(s); nseg = len(y) // s
        if nseg < 1:
            F.append(np.nan); continue
        rms = []
        for v in range(nseg):
            seg = y[v * s:(v + 1) * s]; tt = np.arange(s)
            fit = np.polyval(np.polyfit(tt, seg, 1), tt)
            rms.append(np.sqrt(np.mean((seg - fit) ** 2)))
        F.append(np.sqrt(np.mean(np.square(rms))))
    F = np.array(F); ok = np.isfinite(F) & (F > 0)
    return np.polyfit(np.log(np.asarray(scales)[ok]), np.log(F[ok]), 1)[0]


def main():
    checks = []

    # 1. Default ECG runs, correct shape, baseline ~0
    r = engine.generate({})
    clean = np.array(r["clean_signal"])
    checks.append(("default ECG N==round(fs*dur)",
                   r["n_samples"] == round(r["fs"] * r["duration_s"])))
    checks.append(("baseline (|median clean|<0.02)", abs(np.median(clean)) < 0.02))

    # 2. Physiological wave ordering within first beat
    lab = r["labels"]
    seq = [lab["P"][0], lab["Q"][0], lab["QRS"][0], lab["S"][0], lab["T"][0]]
    checks.append(("wave order P<Q<R<S<T", all(seq[i] < seq[i + 1] for i in range(4))))

    # 3. R dominates P and T in amplitude
    def amp(idxs): return np.mean([abs(clean[i]) for i in idxs])
    checks.append(("|R| dominant", amp(lab["QRS"]) > amp(lab["P"]) and amp(lab["QRS"]) > amp(lab["T"])))

    # 4. Determinism
    r2 = engine.generate({})
    checks.append(("deterministic (same seed)",
                   np.array_equal(np.array(r2["signal"]), np.array(r["signal"]))))
    r3 = engine.generate({"seed": 7})
    checks.append(("seed changes output",
                   not np.array_equal(np.array(r3["signal"]), np.array(r["signal"]))))

    # 5. Requested SNR realized (10% rel amplitude -> ~20 dB)
    snr = r["noise_level"]["snr_db"]
    checks.append(("SNR ~20 dB for amp_rel=0.1", snr is not None and abs(snr - 20.0) < 1.0))

    # 6. Noise PSD slope tracks -alpha
    def slope(alpha):
        rr = engine.generate({"noise": {"enabled": True, "alpha": alpha, "c": 1.0,
                                         "sigma2": 0.0, "amplitude_abs": 1.0}})
        nz = np.array(rr["noise"]); fs = rr["fs"]
        f = np.fft.rfftfreq(len(nz), d=1 / fs)[1:]
        P = (np.abs(np.fft.rfft(nz)) ** 2)[1:]
        band = (f > 0.5) & (f < 40)
        return np.polyfit(np.log(f[band]), np.log(P[band] + 1e-30), 1)[0]
    s_lo, s_hi = slope(0.1), slope(1.0)
    checks.append(("noise slope decreases with alpha", s_hi < s_lo))

    # 7. DFA long-term correlation higher at a=1.02 than a=3.0
    scales = np.unique(np.floor(np.logspace(np.log10(8), np.log10(500), 12)).astype(int))
    g1 = engine.generate_gamma(4000, 1.02, 0.075, 0.5, 0.05, 6.0, np.random.default_rng(7))
    th1 = engine.generate_intervals(g1["gamma"], 0.8, 0.1, 0.28, 0.2, {"enabled": False}, 1e3)
    g2 = engine.generate_gamma(4000, 3.0, 0.075, 0.5, 0.05, 6.0, np.random.default_rng(7))
    th2 = engine.generate_intervals(g2["gamma"], 0.8, 0.1, 0.28, 0.2, {"enabled": False}, 1e3)
    a1, a2 = _dfa_alpha(th1, scales), _dfa_alpha(th2, scales)
    checks.append(("DFA(a=1.02) > DFA(a=3.0)", a1 > a2))

    # 8. PPG variant runs with 2 labels
    rp = engine.generate({"modality": "ppg"})
    checks.append(("PPG has Sys/Dias labels",
                   len(rp["labels"]["Sys"]) > 0 and len(rp["labels"]["Dias"]) > 0))

    # 9. HR step trends mu -> mu'
    rs = engine.generate({"hr_step": {"enabled": True, "mu_prime": 0.5, "l": 0.5, "tau": 3.0},
                          "noise": {"enabled": False}})
    th = np.array(rs["beat_intervals"])
    checks.append(("HR step trends down", np.mean(th[:3]) > np.mean(th[-3:])))

    # 10. Gated stubs raise
    try:
        engine.generate({"artifact": {"enabled": True}}); art_raises = False
    except NotImplementedError:
        art_raises = True
    checks.append(("artifact stub gated", art_raises))

    print("DFA a=1.02 -> %.3f ; a=3.0 -> %.3f ; noise slopes: alpha0.1=%.3f alpha1.0=%.3f ; SNR=%.2f dB"
          % (a1, a2, s_lo, s_hi, snr))
    allok = True
    for name, ok in checks:
        print(("  [PASS] " if ok else "  [FAIL] ") + name)
        allok = allok and ok
    print("ALL PASS" if allok else "SOME FAILED")
    return 0 if allok else 1


if __name__ == "__main__":
    raise SystemExit(main())
