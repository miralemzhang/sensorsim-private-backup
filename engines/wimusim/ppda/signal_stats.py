"""L3 statistical layer — signal-derived per-IMU statistics.

Unlike L0/L1a/L2/L4 (which read the ground-truth D/P directly), L3 describes the
SIMULATED IMU SIGNAL, so it needs a forward pass through WIMUSim. We caption the
CLEAN reference signal (hardware noise/bias = 0, standard gravity), which is
deterministic and reproducible; domain-randomised draws (with sampled H/E) only
shift these numbers, they do not change what the activity fundamentally reads.

All statistics here are standard, threshold-free HAR / actigraphy descriptors:

* ``acc_mag_mean``  mean |acc| (m/s^2)  — ~9.8 at rest; gravity reference.
* ``enmo_g``        Euclidean Norm Minus One, mean(max(|acc|-g,0))/g in g units —
                    the actigraphy gold-standard movement-intensity scalar.
* ``acc_std``       mean per-axis acc std (m/s^2) — linear-motion variability.
* ``jerk_rms``      RMS of d(acc)/dt (m/s^3) — smoothness / burstiness.
* ``gyro_mag_mean`` mean |gyro| (deg/s) — rotational-motion intensity.
* ``gyro_mag_std``  |gyro| std (deg/s).
* ``acc_dom_hz``    dominant frequency of |acc| in 0.3-3 Hz (signal-domain rhythm,
                    a cross-check on the D-derived L2 rhythm) + its concentration.
"""
from __future__ import annotations

import numpy as np

RAD2DEG = 180.0 / np.pi
G = 9.81


def _hampel_clip(a: np.ndarray, k: float = 5.0) -> np.ndarray:
    """Per-axis Hampel clip: cap each column to median +/- k*1.4826*MAD.

    The clean signal's acceleration is the 2nd time-derivative of the IMU world
    position, which explosively amplifies the occasional high-frequency jitter in
    a fitted-D joint (verified: the left-shank clip has ~9% frames spiking to
    ~18 g while its median is a normal ~1 g). This spike removal mirrors L2's
    percentile-based ROM and keeps the reported statistics physical."""
    a = np.asarray(a, dtype=np.float64)
    med = np.median(a, axis=0)
    mad = np.median(np.abs(a - med), axis=0) * 1.4826
    mad = np.where(mad < 1e-9, np.inf, mad)          # constant axis -> no clip
    return np.clip(a, med - k * mad, med + k * mad)


def imu_stats(acc: np.ndarray, gyro: np.ndarray, fs: float) -> dict:
    """Per-IMU L3 statistics. acc (T,3) m/s^2 incl. gravity; gyro (T,3) rad/s.

    Signals are Hampel-clipped per axis first to reject fitted-D jitter spikes
    (the 2nd-derivative acceleration is very spike-prone), so the statistics
    reflect the sustained activity, not a handful of non-physical frames."""
    acc = _hampel_clip(np.asarray(acc, dtype=np.float64))
    gyro = _hampel_clip(np.asarray(gyro, dtype=np.float64))
    amag = np.linalg.norm(acc, axis=1)
    enmo = float(np.maximum(amag - G, 0.0).mean() / G)
    acc_std = float(acc.std(axis=0).mean())
    jerk = np.diff(acc, axis=0) * fs
    jerk_rms = float(np.sqrt((jerk ** 2).sum(axis=1)).mean()) if len(jerk) else 0.0
    gmag = np.linalg.norm(gyro, axis=1) * RAD2DEG

    f0, conc = _dominant_freq(amag - amag.mean(), fs)
    return {
        "acc_mag_mean": float(amag.mean()),
        "enmo_g": enmo,
        "acc_std": acc_std,
        "jerk_rms": jerk_rms,
        "gyro_mag_mean": float(gmag.mean()),
        "gyro_mag_std": float(gmag.std()),
        "acc_dom_hz": f0,
        "acc_dom_conc": conc,
    }


def _dominant_freq(sig: np.ndarray, fs: float,
                   band: tuple[float, float] = (0.3, 3.0)) -> tuple[float | None, float]:
    n = len(sig)
    if n < 8 or np.std(sig) < 1e-9:
        return None, 0.0
    x = (sig - sig.mean()) * np.hanning(n)
    p = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(n, d=1.0 / fs)
    m = (f >= band[0]) & (f <= band[1])
    if not m.any():
        return None, 0.0
    k = int(np.argmax(p[m]))
    return float(f[m][k]), float(p[m][k] / (p.sum() + 1e-12))


def stats_from_signals(signals: dict, imu: str, fs: float) -> dict:
    """Pull one IMU's acc/gyro (x,y,z) out of a SimulationResult.signals dict and
    compute its L3 stats."""
    acc = np.stack([signals[f"{imu}_acc_{a}"] for a in "xyz"], axis=1)
    gyro = np.stack([signals[f"{imu}_gyro_{a}"] for a in "xyz"], axis=1)
    return imu_stats(acc, gyro, fs)


# intensity wording from ENMO (rough actigraphy-style bands, in g)
def intensity_word(enmo_g: float) -> str:
    if enmo_g < 0.05:
        return "low-intensity"
    if enmo_g < 0.15:
        return "moderate-intensity"
    return "vigorous-intensity"
