"""EMPIRICAL check of the wrist rp overshoot claim.

Render one realworld clip (its native B carries the elbow->wrist segment and its
D carries real wrist motion). Anchor THREE sensors and compare:

  ELB   on R_ELBOW,  rp=[0.20,0,0.04]   (the normal forearm sensor, reference)
  WRfar on R_WRIST,  rp=[0.20,0,0.04]   (elbow rp copied VERBATIM onto wrist node)
  WRnear on R_WRIST, rp=[0.03,0,0.03]   (the proposed SMALL wrist rp)

WRfar vs WRnear share the SAME anchor joint + SAME ro -> identical gyro; any acc
difference is purely the lever-arm (rp distance) effect. Report:
  * gyro RMS (sanity: WRfar==WRnear)
  * total acc RMS and DYNAMIC acc RMS (gravity removed) + the far/near ratio.

Run:  python -m engines.wimusim.ppda._probe_wrist_leverarm
"""
from __future__ import annotations

import sys
sys.path.insert(0, "engines/wimusim")

import numpy as np
import torch

from engines.wimusim.ppda.loader import list_members, load

np.set_printoptions(precision=3, suppress=True)


def _rms(a):
    return float(np.sqrt((a ** 2).sum(1).mean()))  # RMS of vector magnitude


def main():
    from engines.wimusim.ppda import loader as _loader
    _loader.install_import_guards()
    from wimusim.wimusim import WIMUSim
    # generate-mode only: skip the pybullet-oriented validators.
    WIMUSim.validate_P_params = lambda self: None
    WIMUSim.validate_B_params = lambda self: None
    WIMUSim.validate_D_params = lambda self: None

    import os
    members = list_members("realworld")
    # a few different activities to see the ratio range
    picks = [members[0]] + [m for m in members if any(
        a in m for a in ("jumping", "running", "walking", "stairsup"))][:3]
    for mem in picks:
        _one(WIMUSim, mem)


def _one(WIMUSim, member):
    pp = load(member)
    dev = "cpu"

    # B: native realworld body (has elbow->wrist segment + full tree)
    rp_B = {k: torch.as_tensor(np.asarray(v.detach().cpu() if hasattr(v, "detach") else v,
                                           dtype=np.float64)).float()
            for k, v in pp.B.rp.items()}
    B = WIMUSim.Body(rp=rp_B, device=dev, requires_grad=False)

    # D: full native (has R_WRIST real motion)
    n = min(600, pp.n_samples)
    orientation = {j: q[:n].detach().float() for j, q in pp.D.orientation.items()}
    trans = pp.D.translation["XYZ"][:n].detach().float()
    D = WIMUSim.Dynamics(orientation=orientation, translation={"XYZ": trans},
                         sample_rate=pp.sample_rate, data_type="tensor",
                         device=dev, requires_grad=False)

    # P: three probe sensors
    d2r = np.deg2rad
    rp = {
        ("R_ELBOW", "ELB"):   np.array([0.20, 0.0, 0.04]),
        ("R_WRIST", "WRfar"): np.array([0.20, 0.0, 0.04]),
        ("R_WRIST", "WRnear"):np.array([0.03, 0.0, 0.03]),
    }
    ro = {k: d2r(np.array([0.0, 0.0, 0.0])) for k in rp}  # elbow ro (R side = 0)
    P = WIMUSim.Placement(rp={k: torch.tensor(v).float() for k, v in rp.items()},
                          ro={k: torch.tensor(v).float() for k, v in ro.items()},
                          device=dev, requires_grad=False)

    names = ["ELB", "WRfar", "WRnear"]
    z = {n_: np.zeros(3) for n_ in names}
    s = {n_: np.ones(3) * 0.0 for n_ in names}  # noiseless
    H = WIMUSim.Hardware(ba={n_: z[n_] for n_ in names}, bg={n_: z[n_] for n_ in names},
                         sa={n_: s[n_] for n_ in names}, sg={n_: s[n_] for n_ in names},
                         device=dev, requires_grad=False)
    E = WIMUSim.Environment(g=torch.tensor([0.0, 0.0, -9.81]), device=dev, requires_grad=False)

    sim = WIMUSim(B=B, D=D, P=P, H=H, E=E, device=dev, dataset_name=None, verbose=False)
    out = sim.simulate(mode="generate")

    print(f"clip: {pp.member.split('/')[-1]}  n={n}  fs={pp.sample_rate}")
    print(f"forearm seg (elbow->wrist) = {np.asarray(pp.B.rp[('R_ELBOW','R_WRIST')].detach().cpu())}")
    print(f"\n{'sensor':<8s}{'gyro_RMS':>10s}{'acc_RMS':>10s}{'accDYN_RMS':>12s}")
    res = {}
    for nm in names:
        acc = out[nm][0].detach().cpu().numpy()
        gyro = out[nm][1].detach().cpu().numpy()
        acc_dyn = acc - acc.mean(0, keepdims=True)  # remove gravity/DC
        res[nm] = (_rms(gyro), _rms(acc), _rms(acc_dyn))
        print(f"{nm:<8s}{res[nm][0]:>10.3f}{res[nm][1]:>10.3f}{res[nm][2]:>12.3f}")

    print("\n--- lever-arm (WRfar vs WRnear, same anchor R_WRIST, same ro) ---")
    print(f"gyro ratio far/near   = {res['WRfar'][0]/res['WRnear'][0]:.3f}  (expect ~1.000)")
    print(f"acc  ratio far/near   = {res['WRfar'][1]/res['WRnear'][1]:.3f}")
    print(f"accDYN ratio far/near = {res['WRfar'][2]/res['WRnear'][2]:.3f}  <-- lever-arm inflation")


if __name__ == "__main__":
    main()
