"""Measure ACTUAL world positions (via WIMUSim FK) to confirm the wrist/ankle
rp overshoot. Reproduces simulate()'s two-step resolve_child_pose chain and
reports distances of each sensor from its proximal joint.

Sensors probed:
  WRIST: ELB (on R_ELBOW rp=0.20), WRfar (on R_WRIST rp=0.20), WRnear (rp=0.03)
  ANKLE: SHK (on R_KNEE rp=-0.20), ANfar (on R_ANKLE rp=-0.20), ANnear (rp=-0.04)

Run:  python -m engines.wimusim.ppda._probe_positions
"""
from __future__ import annotations

import sys
sys.path.insert(0, "engines/wimusim")

import numpy as np
import torch

from engines.wimusim.ppda.loader import list_members, load, install_import_guards

HAND_LEN = 0.18   # typical adult hand length (m), for the "past the hand?" check
FOOT_LEN = 0.25   # typical adult foot length (m)


def _dist(a, b):
    return float(np.linalg.norm((a - b).detach().cpu().numpy(), axis=1).mean())


def main():
    install_import_guards()
    from wimusim.wimusim import WIMUSim
    from wimusim import utils
    WIMUSim.validate_P_params = lambda self: None
    WIMUSim.validate_B_params = lambda self: None
    WIMUSim.validate_D_params = lambda self: None

    pp = load(list_members("realworld")[0])
    dev = "cpu"
    n = 300

    rp_B = {k: torch.as_tensor(np.asarray(v.detach().cpu()), dtype=torch.float32)
            for k, v in pp.B.rp.items()}
    B = WIMUSim.Body(rp=rp_B, device=dev, requires_grad=False)
    orientation = {j: q[:n].detach().float() for j, q in pp.D.orientation.items()}
    trans = pp.D.translation["XYZ"][:n].detach().float()
    D = WIMUSim.Dynamics(orientation=orientation, translation={"XYZ": trans},
                         sample_rate=pp.sample_rate, data_type="tensor",
                         device=dev, requires_grad=False)

    d2r = np.deg2rad
    P_rp = {
        ("R_ELBOW", "ELB"):    np.array([0.20, 0.0, 0.04]),
        ("R_WRIST", "WRfar"):  np.array([0.20, 0.0, 0.04]),
        ("R_WRIST", "WRnear"): np.array([0.03, 0.0, 0.03]),
        ("R_KNEE",  "SHK"):    np.array([0.0, 0.04, -0.20]),
        ("R_ANKLE", "ANfar"):  np.array([0.0, 0.04, -0.20]),
        ("R_ANKLE", "ANnear"): np.array([0.0, 0.04, -0.04]),
    }
    P_ro = {k: d2r(np.array([0.0, 0.0, 0.0])) for k in P_rp}
    P = WIMUSim.Placement(rp={k: torch.tensor(v).float() for k, v in P_rp.items()},
                          ro={k: torch.tensor(v).float() for k, v in P_ro.items()},
                          device=dev, requires_grad=False)

    # --- reproduce simulate()'s FK chain to get world positions ---
    jp = {"BASE": (D.translation["XYZ"], D.orientation["BASE"])}
    for child, parent in B.child_parent_pairs:
        jp[child] = utils.resolve_child_pose(
            jp[parent][0], jp[parent][1],
            B.rp[(parent, child)], D.orientation[child])
    ip = {}
    for (joint, imu) in P.joint_imu_pairs:
        pos, ori = utils.resolve_child_pose(
            jp[joint][0], jp[joint][1], P.rp[(joint, imu)], P.ro[(joint, imu)],
            child_ori_type="euler")
        ip[imu] = pos

    elbow = jp["R_ELBOW"][0]; wrist = jp["R_WRIST"][0]
    knee = jp["R_KNEE"][0];   ankle = jp["R_ANKLE"][0]

    print(f"clip: {pp.member.split('/')[-1]}  n={n}")
    print(f"forearm bone |wrist-elbow| = {_dist(wrist, elbow):.3f} m")
    print(f"shank   bone |ankle-knee|  = {_dist(ankle, knee):.3f} m")

    print("\n=== WRIST (distance from ELBOW) ===")
    print(f"  ELB   (on elbow, rp0.20)   : {_dist(ip['ELB'],  elbow):.3f} m   <- normal forearm sensor")
    print(f"  WRfar (on wrist, rp0.20)   : {_dist(ip['WRfar'],elbow):.3f} m   <- elbow rp copied verbatim")
    print(f"  WRnear(on wrist, rp0.03)   : {_dist(ip['WRnear'],elbow):.3f} m   <- proposed small rp")
    past = _dist(ip['WRfar'], wrist)
    print(f"  WRfar is {past:.3f} m PAST the wrist joint (hand length ~{HAND_LEN} m -> "
          f"{'PAST fingertips' if past>HAND_LEN else 'within hand'})")
    print(f"  WRnear is {_dist(ip['WRnear'], wrist):.3f} m from the wrist joint (on the wrist)")

    print("\n=== ANKLE (distance from KNEE) ===")
    print(f"  SHK   (on knee,  rp-0.20)  : {_dist(ip['SHK'],  knee):.3f} m   <- normal shank sensor")
    print(f"  ANfar (on ankle, rp-0.20)  : {_dist(ip['ANfar'],knee):.3f} m   <- knee rp copied verbatim")
    print(f"  ANnear(on ankle, rp-0.04)  : {_dist(ip['ANnear'],knee):.3f} m   <- proposed small rp")
    apast = _dist(ip['ANfar'], ankle)
    print(f"  ANfar is {apast:.3f} m PAST the ankle joint (foot length ~{FOOT_LEN} m, but points DOWN "
          f"-> into/through the floor)")
    print(f"  ANnear is {_dist(ip['ANnear'], ankle):.3f} m from the ankle joint (on the ankle)")


if __name__ == "__main__":
    main()
