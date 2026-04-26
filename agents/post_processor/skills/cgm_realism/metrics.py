"""Canonical CGM realism metrics shared by build_priors and signal_analysis.

Keep both sides on the same MAGE definition so runtime measurements are
directly comparable to the Shanghai T1DM neighbor/cohort bands stored in
``cgm_priors.json``. The Service/Yu prominence-based formulation is
sample-rate independent (it operates on amplitude, not sample spacing),
so the same function works for the dataset's 15-min cadence and for any
runtime CGM signal regardless of fs.
"""

from __future__ import annotations

import numpy as np
from scipy.signal import find_peaks


def mage(values: np.ndarray) -> float:
    """MAGE — mean amplitude of glycemic excursions exceeding 1 SD.

    Service 1970 / Yu 2018 formulation. Counts only peak-to-trough (or
    trough-to-peak) amplitudes that exceed the 24h SD of the trace.
    Returns NaN when the trace is too short or has zero variance.
    """
    arr = np.asarray(values, dtype=float)
    arr = arr[~np.isnan(arr)]
    if len(arr) < 8:
        return float("nan")
    sd = float(np.std(arr))
    if sd <= 0:
        return float("nan")
    peaks, _ = find_peaks(arr, prominence=sd)
    troughs, _ = find_peaks(-arr, prominence=sd)
    extrema = sorted(
        [(int(i), "peak") for i in peaks]
        + [(int(i), "trough") for i in troughs]
    )
    diffs: list[float] = []
    for (i1, t1), (i2, t2) in zip(extrema, extrema[1:]):
        if t1 == t2:
            continue
        d = abs(arr[i1] - arr[i2])
        if d > sd:
            diffs.append(float(d))
    return float(np.mean(diffs)) if diffs else float("nan")
