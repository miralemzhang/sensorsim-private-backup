"""Ad-hoc verification for the 3 synthetic REALDISP trunk sensors
(ROOT / RCL / LCL added to P_DEFAULT). Renders one real realdisp clip with the
new 12-IMU placement and checks:

  1. generate() does not KeyError -> B / D actually contain BASE / clavicle joints;
  2. all 12 link nodes are now populated by _to_12lk (was 9);
  3. the gravity axis of the 3 new trunk sensors is CONSISTENT with the existing
     BACK trunk sensor (same dominant axis + sign of the low-freq / mean acc),
     i.e. the chosen ro anchor mounts them the same way as BACK.

Run from the repo root:
    python -m engines.wimusim.ppda._verify_new_sensors
"""
from __future__ import annotations

import numpy as np

from engines.wimusim.ppda.generator import WIMUSimPPDAEngine
from engines.wimusim.ppda.index import build_segments
from engines.wimusim.ppda.loader import list_members, load
from engines.wimusim.ppda import build_trainset as B

# clean render: no placement perturbation, no sensor noise, standard gravity.
CLEAN = {
    "placement_perturbation_m": 0.0,
    "placement_perturbation_deg": 0.0,
    "acc_sigma": 0.0,
    "gyro_sigma": 0.0,
    "acc_bias": 0.0,
    "gyro_bias": 0.0,
    "gravity_x": 0.0,
    "gravity_y": 0.0,
    "gravity_z": -9.81,
}

TRUNK = ["BACK", "ROOT", "RCL", "LCL"]
AX = "xyz"


def _mean_grav(sig: dict, imu: str) -> np.ndarray:
    """mean specific-force vector (proxy for the gravity axis in sensor frame)."""
    v = np.stack([sig[f"{imu}_acc_{a}"] for a in AX], axis=1)  # (T,3)
    return v.mean(axis=0)


def main() -> None:
    m = list_members("realdisp")[0]
    pp = load(m)

    # check the body/dynamics really carry the 3 new joints before rendering
    for j in ("BASE", "R_CLAVICLE", "L_CLAVICLE"):
        in_D = j in pp.D.orientation
        in_B = j in pp.B.rp
        print(f"joint {j:12s}  in D.orientation={in_D}  in B.rp={in_B}")

    # a real segment, capped to 200 frames
    seg = build_segments(pp)[0]
    cap = 200
    if seg.n_frames > cap:
        from engines.wimusim.ppda.index import Segment  # type: ignore
        seg = Segment(seg.dataset, seg.member, seg.clip_id, seg.activity_id,
                      seg.label, seg.start, seg.start + cap, seg.sample_rate)

    eng = WIMUSimPPDAEngine(device="cpu")
    res = eng.generate(pp, seg, seed=0, params=CLEAN)

    imus = res.metadata["imu_names"]
    pairs = res.metadata["joint_imu_pairs"]
    print(f"\nrendered {len(imus)} IMUs: {imus}")
    print(f"joint_imu_pairs ({len(pairs)}): {pairs}")

    # 12-link fill check
    tens, active = B._to_12lk(res)
    print(f"\n_to_12lk populated {len(active)}/12 slots: idx={active}")

    # gravity-axis consistency across trunk sensors
    print("\nmean specific-force (gravity proxy) per trunk sensor [m/s^2]:")
    ref = None
    for imu in TRUNK:
        if f"{imu}_acc_x" not in res.signals:
            print(f"  {imu:5s}  MISSING")
            continue
        g = _mean_grav(res.signals, imu)
        gn = g / (np.linalg.norm(g) + 1e-9)
        dom = int(np.argmax(np.abs(gn)))
        print(f"  {imu:5s}  vec=[{g[0]:+6.2f} {g[1]:+6.2f} {g[2]:+6.2f}]  "
              f"unit=[{gn[0]:+.2f} {gn[1]:+.2f} {gn[2]:+.2f}]  "
              f"dominant={AX[dom]}{'+' if gn[dom] > 0 else '-'}")
        if imu == "BACK":
            ref = gn
    if ref is not None:
        print("\ncosine similarity of gravity axis vs BACK:")
        for imu in TRUNK[1:]:
            if f"{imu}_acc_x" in res.signals:
                gn = _mean_grav(res.signals, imu)
                gn = gn / (np.linalg.norm(gn) + 1e-9)
                print(f"  {imu:5s}  cos={float(np.dot(ref, gn)):+.3f}")


if __name__ == "__main__":
    main()
