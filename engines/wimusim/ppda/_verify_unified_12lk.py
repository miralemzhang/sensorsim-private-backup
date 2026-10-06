"""Verify the unified 12-link placement across ALL three datasets.

After unifying `generator._build_P` / `_imu_names` to realdisp's 12-sensor
`P_DEFAULT`, every dataset should render the SAME 12 link nodes from its own D.
This renders one real clip per dataset (clean: no perturbation / no noise) and
checks:

  1. generate() does not KeyError -> each dataset's B/D carry all 12 link joints;
  2. _to_12lk populates all 12/12 slots (was 9 realdisp / <=7 realworld / 2 mmfit);
  3. per-sensor mean specific force (gravity proxy) is sane (|g|~9.8, a plausible
     dominant axis), and the trunk sensors (BACK/ROOT/RCL/LCL) are mutually
     consistent (same skeleton frame convention).

Run from the repo root:
    python -m engines.wimusim.ppda._verify_unified_12lk
"""
from __future__ import annotations

import numpy as np

from engines.wimusim.ppda.generator import WIMUSimPPDAEngine
from engines.wimusim.ppda.index import Segment, build_segments
from engines.wimusim.ppda.loader import list_members, load
from engines.wimusim.ppda import build_trainset as B
from engines.wimusim.ppda import parts

CLEAN = {
    "placement_perturbation_m": 0.0,
    "placement_perturbation_deg": 0.0,
    "acc_sigma": 0.0, "gyro_sigma": 0.0,
    "acc_bias": 0.0, "gyro_bias": 0.0,
    "gravity_x": 0.0, "gravity_y": 0.0, "gravity_z": -9.81,
}
AX = "xyz"
TRUNK = ["BACK", "ROOT", "RCL", "LCL"]


def _mean_grav(sig: dict, imu: str) -> np.ndarray:
    v = np.stack([sig[f"{imu}_acc_{a}"] for a in AX], axis=1)
    return v.mean(axis=0)


def check(ds: str) -> None:
    print(f"\n{'='*70}\n{ds}\n{'='*70}")
    m = list_members(ds)[0]
    pp = load(m)

    # all 12 link joints must exist in this dataset's D / B before rendering
    miss_D = [j for j in parts.JOINT_ORDER if j not in pp.D.orientation]
    miss_B = [j for j in parts.JOINT_ORDER
              if j not in {c for c, _ in getattr(pp.B, "child_parent_pairs", [])}
              and j != "BASE"]
    print(f"member={m}")
    print(f"  12-link joints missing from D: {miss_D or 'none'}")

    seg = build_segments(pp)[0]
    cap = 200
    if seg.n_frames > cap:
        seg = Segment(seg.dataset, seg.member, seg.clip_id, seg.activity_id,
                      seg.label, seg.start, seg.start + cap, seg.sample_rate)

    eng = WIMUSimPPDAEngine(device="cpu")
    res = eng.generate(pp, seg, seed=0, params=CLEAN)

    imus = res.metadata["imu_names"]
    pairs = res.metadata["joint_imu_pairs"]
    print(f"  rendered {len(imus)} IMUs: {imus}")

    tens, active = B._to_12lk(res)
    filled = sorted(parts.JOINT_ORDER[i] for i in active)
    print(f"  _to_12lk populated {len(active)}/12 slots: idx={active}")
    print(f"    joints={filled}")
    assert len(active) == 12, f"{ds}: only {len(active)}/12 slots populated!"
    assert np.isfinite(tens).all(), f"{ds}: non-finite tensor!"

    print("  mean specific-force (gravity proxy) per sensor [m/s^2]:")
    for j, imu in pairs:
        if f"{imu}_acc_x" not in res.signals:
            continue
        g = _mean_grav(res.signals, imu)
        gn = g / (np.linalg.norm(g) + 1e-9)
        dom = int(np.argmax(np.abs(gn)))
        print(f"    {imu:5s}<-{j:12s} |a|={np.linalg.norm(g):5.2f}  "
              f"unit=[{gn[0]:+.2f} {gn[1]:+.2f} {gn[2]:+.2f}]  "
              f"dom={AX[dom]}{'+' if gn[dom] > 0 else '-'}")

    # trunk mutual consistency (same-frame check)
    ref = None
    print("  trunk gravity-axis cosine vs BACK:")
    for imu in TRUNK:
        if f"{imu}_acc_x" not in res.signals:
            continue
        gn = _mean_grav(res.signals, imu)
        gn = gn / (np.linalg.norm(gn) + 1e-9)
        if imu == "BACK":
            ref = gn
        elif ref is not None:
            print(f"    {imu:5s}  cos={float(np.dot(ref, gn)):+.3f}")


def main() -> None:
    for ds in ("realdisp", "realworld", "mmfit"):
        try:
            check(ds)
        except Exception as e:
            print(f"\n!!! {ds} FAILED: {type(e).__name__}: {e}")
            raise
    print("\nOK: all three datasets render the unified 12/12 link placement")


if __name__ == "__main__":
    main()
