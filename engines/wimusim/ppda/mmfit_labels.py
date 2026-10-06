"""mmfit per-frame exercise labels, frame-aligned to the WIMUSim Dynamics.

The WIMUSim mmfit pickles (``PPDA/mmfit/wimusim_params/wNN_*_opt_best.pkl``)
carry motion D but no label. The original per-frame exercise labels live in
``PPDA/mmfit/{train-NN,val,test}.npz`` as an int64 ``target`` (0 = background,
1..10 = the 10 mmFIT exercises), on the SAME session frames as D.

Alignment
---------
* train workouts have a dedicated ``train-{NN}.npz`` (matched by workout number
  and exact frame count) -> target is that file verbatim (offset 0).
* held-out workouts are concatenated inside ``val.npz`` / ``test.npz``. Because
  those files are whole-workout blocks glued together, a workout of ``n`` frames
  sits either at the very start (offset 0) or the very end (offset N-n). We pick
  the block by correlating the D motion energy with the target activity mask
  (``target != 0``) -> the correct block lines "is moving" up with "is an
  exercise", which also self-verifies the alignment.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import numpy as np

from .loader import DEFAULT_ZIP

# id -> exercise name (from PPDAplus/build_ppdaplus.py; 0 is background)
MMFIT_LABELS: dict[int, str] = {
    0: "Background",
    1: "Squats",
    2: "Lunges",
    3: "Bicep curls",
    4: "Sit-ups",
    5: "Push-ups",
    6: "Tricep extensions",
    7: "Dumbbell rows",
    8: "Jumping jacks",
    9: "Dumbbell shoulder press",
    10: "Lateral shoulder raises",
}

# npz files that may hold a held-out workout's target, tried in order.
_HELDOUT_NPZ = ["PPDA/mmfit/val.npz", "PPDA/mmfit/test.npz"]
_MIN_CORR = 0.15  # sanity floor: aligned block should positively correlate


def workout_num(member: str) -> int:
    """``.../w07_293_opt_best.pkl`` -> 7."""
    stem = Path(member).stem                       # w07_293_opt_best
    return int(stem.split("_")[0].lstrip("w"))


def _read_target(zip_path, name: str) -> np.ndarray | None:
    with zipfile.ZipFile(zip_path) as z:
        if name not in z.namelist():
            return None
        with z.open(name) as f:
            d = np.load(io.BytesIO(f.read()), allow_pickle=True)
            return np.asarray(d["target"]).astype(int)


def _motion_energy(pp, n: int) -> np.ndarray:
    """Per-frame mean angular change across joints (a cheap 'is moving' proxy)."""
    keys = [k for k in pp.D.orientation if k != "BASE"]
    energy = np.zeros(n, dtype=np.float64)
    for j in keys:
        q = pp.D.orientation[j].detach().cpu().numpy()[:n].astype(np.float64)
        q = q / np.linalg.norm(q, axis=1, keepdims=True).clip(1e-9)
        dot = np.abs((q[1:] * q[:-1]).sum(1)).clip(-1.0, 1.0)
        energy[1:] += 2.0 * np.arccos(dot)          # rad between consecutive
    return energy / max(len(keys), 1)


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return float((a * b).sum() / denom) if denom > 0 else -2.0


def mmfit_target(pp, member: str | None = None,
                 zip_path=DEFAULT_ZIP) -> tuple[np.ndarray, float]:
    """Return ``(target, corr)`` frame-aligned to ``pp.D`` for one mmfit workout.

    ``corr`` is the D-motion vs activity-mask correlation of the chosen block
    (high for a correct alignment); raises if no candidate clears ``_MIN_CORR``.
    """
    member = member or pp.member
    n = int(pp.D.orientation["BASE"].shape[0])
    wnum = workout_num(member)

    # 1) dedicated per-workout train file (exact frame match -> offset 0)
    t = _read_target(zip_path, f"PPDA/mmfit/train-{wnum}.npz")
    motion = _motion_energy(pp, n)
    if t is not None and t.shape[0] == n:
        c = _corr(motion, (t != 0).astype(np.float64))
        if c >= _MIN_CORR:
            return t, c

    # 2) held-out workout concatenated in val/test: block is at start or end
    best_t, best_c, best_src = None, -2.0, None
    for name in _HELDOUT_NPZ:
        full = _read_target(zip_path, name)
        if full is None or full.shape[0] < n:
            continue
        N = full.shape[0]
        for off in ({0, N - n} if N > n else {0}):
            seg = full[off:off + n]
            c = _corr(motion, (seg != 0).astype(np.float64))
            if c > best_c:
                best_t, best_c, best_src = seg, c, f"{name}[{off}:{off + n}]"
    if best_t is not None and best_c >= _MIN_CORR:
        return best_t, best_c

    raise RuntimeError(
        f"mmfit: could not align a per-frame target for workout w{wnum:02d} "
        f"(n={n}); best corr={best_c:.3f} from {best_src}"
    )


if __name__ == "__main__":
    from .loader import list_members, load
    for m in list_members("mmfit"):
        if not m.endswith("_opt_best.pkl"):
            continue
        pp = load(m)
        try:
            tgt, c = mmfit_target(pp, m)
            uniq, cnt = np.unique(tgt, return_counts=True)
            dist = {MMFIT_LABELS.get(int(u), u): int(n) for u, n in zip(uniq, cnt)}
            print(f"w{workout_num(m):02d}  n={tgt.shape[0]}  corr={c:+.3f}  "
                  f"labels={sorted(int(u) for u in uniq)}")
        except Exception as e:
            print(f"w{workout_num(m):02d}  FAILED: {e}")
