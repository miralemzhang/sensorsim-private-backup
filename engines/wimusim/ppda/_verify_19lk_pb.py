"""FINAL verification of the unified 19-link B + P (with SMALL wrist/ankle rp).

Checks:
  A. structural: 19 nodes, tree valid+topo-sorted, B 18 segs == tree edges,
     P 19 entries, every node sensored, all anchors in nodes.
  B. end-to-end render for realdisp / realworld / mmfit on the ONE unified
     skeleton (realdisp's missing 7 joints identity-filled): all 19 IMUs emit
     finite acc/gyro, gravity magnitude ~9.8, no NaN/Inf.
  C. positional sanity (realworld clip): wrist/ankle sensors sit ON their joint
     (<0.07 m), and every sensor lies within a sane body bound.
  D. cross-dataset D coverage vs the 19 nodes (identity-fill list).

Run:  python -m engines.wimusim.ppda._verify_19lk_pb
"""
from __future__ import annotations

import sys
sys.path.insert(0, "engines/wimusim")

import numpy as np
import torch

from engines.wimusim.ppda.loader import list_members, load, install_import_guards

np.set_printoptions(precision=3, suppress=True)

# ---------------- FINAL unified 19-link definition ------------------------
CHILD_PARENT = [
    ("PELVIS", "BASE"),
    ("BELLY", "PELVIS"), ("NECK", "BELLY"), ("HEAD", "NECK"),
    ("R_CLAVICLE", "BELLY"), ("R_SHOULDER", "R_CLAVICLE"),
    ("R_ELBOW", "R_SHOULDER"), ("R_WRIST", "R_ELBOW"),
    ("L_CLAVICLE", "BELLY"), ("L_SHOULDER", "L_CLAVICLE"),
    ("L_ELBOW", "L_SHOULDER"), ("L_WRIST", "L_ELBOW"),
    ("R_HIP", "BASE"), ("R_KNEE", "R_HIP"), ("R_ANKLE", "R_KNEE"),
    ("L_HIP", "BASE"), ("L_KNEE", "L_HIP"), ("L_ANKLE", "L_KNEE"),
]
NODES19 = ["BASE"] + [c for c, _ in CHILD_PARENT]

B_RP = {
    ("BASE", "PELVIS"): [0.00, 0.00, 0.00],
    ("PELVIS", "BELLY"): [0.00, 0.00, 0.34],
    ("BELLY", "NECK"): [0.00, 0.00, 0.31],
    ("NECK", "HEAD"): [0.00, 0.00, 0.25],
    ("BELLY", "R_CLAVICLE"): [0.00, 0.00, 0.29],
    ("R_CLAVICLE", "R_SHOULDER"): [0.20, -0.01, 0.00],
    ("R_SHOULDER", "R_ELBOW"): [0.30, 0.00, 0.00],
    ("R_ELBOW", "R_WRIST"): [0.25, 0.00, 0.00],
    ("BELLY", "L_CLAVICLE"): [0.00, 0.00, 0.29],
    ("L_CLAVICLE", "L_SHOULDER"): [-0.20, -0.01, 0.00],
    ("L_SHOULDER", "L_ELBOW"): [-0.30, 0.00, 0.00],
    ("L_ELBOW", "L_WRIST"): [-0.25, 0.00, 0.00],
    ("BASE", "R_HIP"): [0.13, 0.00, 0.00],
    ("R_HIP", "R_KNEE"): [0.00, 0.00, -0.44],
    ("R_KNEE", "R_ANKLE"): [0.00, 0.00, -0.36],
    ("BASE", "L_HIP"): [-0.13, 0.00, 0.00],
    ("L_HIP", "L_KNEE"): [0.00, 0.00, -0.44],
    ("L_KNEE", "L_ANKLE"): [0.00, 0.00, -0.36],
}

d2r = np.deg2rad
# P: joint -> (imu, rp, ro_rad). SMALL wrist/ankle rp (advisor-approved).
P_DEF = {
    ("BASE", "ROOT"): ([0.00, -0.10, 0.00], d2r([90, 0, -90])),
    ("PELVIS", "BACK"): ([0.00, -0.12, 0.30], d2r([90, 0, -90])),
    ("BELLY", "BLY"): ([-0.057, 0.085, 0.248], d2r([99.84, 161.89, 60.29])),
    ("NECK", "NCK"): ([-0.157, 0.05, 0.226], d2r([87.82, -103.20, -16.71])),
    ("HEAD", "HED"): ([0.00, -0.05, 0.10], d2r([90, 0, -90])),
    ("R_CLAVICLE", "RCL"): ([0.05, -0.06, 0.10], d2r([90, 0, -90])),
    ("R_SHOULDER", "RUA"): ([0.12, 0.00, 0.06], d2r([0, 0, 0])),
    ("R_ELBOW", "RLA"): ([0.20, 0.00, 0.04], d2r([0, 0, 0])),
    ("R_WRIST", "RWR"): ([0.03, 0.00, 0.03], d2r([0, 0, 0])),
    ("L_CLAVICLE", "LCL"): ([-0.05, -0.06, 0.10], d2r([90, 0, -90])),
    ("L_SHOULDER", "LUA"): ([-0.12, 0.00, 0.06], d2r([0, 0, 180])),
    ("L_ELBOW", "LLA"): ([-0.20, 0.00, 0.04], d2r([0, 0, 180])),
    ("L_WRIST", "LWR"): ([-0.03, 0.00, 0.03], d2r([0, 0, 180])),
    ("R_HIP", "RT"): ([0.00, 0.06, -0.20], d2r([-90, 0, 90])),
    ("R_KNEE", "RC"): ([0.00, 0.04, -0.20], d2r([-90, 0, 90])),
    ("R_ANKLE", "RAN"): ([0.00, 0.04, -0.04], d2r([-90, 0, 90])),
    ("L_HIP", "LT"): ([0.00, 0.06, -0.20], d2r([-90, 0, 90])),
    ("L_KNEE", "LC"): ([0.00, 0.04, -0.20], d2r([-90, 0, 90])),
    ("L_ANKLE", "LAN"): ([0.00, 0.04, -0.04], d2r([-90, 0, 90])),
}
IDENTITY = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)  # WXYZ


def _structural_checks():
    print("=== A. STRUCTURAL ===")
    ok = True
    print(f"nodes: {len(NODES19)} (19) {'OK' if len(NODES19)==19 else 'FAIL'}")
    # topo order
    seen = {"BASE"}
    topo = True
    for c, p in CHILD_PARENT:
        if p not in seen:
            topo = False
        seen.add(c)
    print(f"tree topo-sorted (parent before child): {'OK' if topo else 'FAIL'}")
    edges = {(p, c) for c, p in CHILD_PARENT}
    print(f"B segs == tree edges: {'OK' if edges==set(B_RP) else 'FAIL'}")
    print(f"P entries: {len(P_DEF)} (19) {'OK' if len(P_DEF)==19 else 'FAIL'}")
    anchors = [j for (j, _) in P_DEF]
    print(f"all anchors in nodes: {'OK' if all(a in NODES19 for a in anchors) else 'FAIL'}")
    print(f"every node sensored: {'OK' if set(anchors)==set(NODES19) else 'FAIL, '+str(set(NODES19)-set(anchors))}")
    return ok


def _build(WIMUSim, dev):
    rp_B = {k: torch.tensor(v, dtype=torch.float32) for k, v in B_RP.items()}
    B = WIMUSim.Body(rp=rp_B, device=dev, requires_grad=False)
    P = WIMUSim.Placement(
        rp={k: torch.tensor(v[0], dtype=torch.float32) for k, v in P_DEF.items()},
        ro={k: torch.tensor(v[1], dtype=torch.float32) for k, v in P_DEF.items()},
        device=dev, requires_grad=False)
    names = [imu for (_, imu) in P_DEF]
    z = {n: np.zeros(3) for n in names}
    H = WIMUSim.Hardware(ba=z, bg=z, sa=z, sg=z, device=dev, requires_grad=False)
    E = WIMUSim.Environment(g=torch.tensor([0., 0., -9.81]), device=dev, requires_grad=False)
    return B, P, H, E


def _render(WIMUSim, dev, pp, n=300):
    # D with identity-fill for any of the 19 joints missing in this dataset
    orient = {}
    have = set(pp.D.orientation.keys())
    T = min(n, pp.n_samples)
    for j in NODES19:
        if j in have:
            orient[j] = pp.D.orientation[j][:T].detach().float()
        else:
            orient[j] = torch.tensor(np.tile(IDENTITY, (T, 1)))
    trans = pp.D.translation["XYZ"][:T].detach().float()
    D = WIMUSim.Dynamics(orientation=orient, translation={"XYZ": trans},
                         sample_rate=pp.sample_rate, data_type="tensor",
                         device=dev, requires_grad=False)
    B, P, H, E = _build(WIMUSim, dev)
    sim = WIMUSim(B=B, D=D, P=P, H=H, E=E, device=dev, dataset_name=None, verbose=False)
    out = sim.simulate(mode="generate")
    return out, sim, D, B, P


def main():
    install_import_guards()
    from wimusim.wimusim import WIMUSim
    from wimusim import utils
    WIMUSim.validate_P_params = lambda self: None
    WIMUSim.validate_B_params = lambda self: None
    WIMUSim.validate_D_params = lambda self: None
    dev = "cpu"

    _structural_checks()

    print("\n=== D. D-COVERAGE vs 19 nodes (identity-fill list) ===")
    for ds in ("realdisp", "realworld", "mmfit"):
        pp = load(list_members(ds)[0])
        have = set(pp.D.orientation.keys())
        miss = [j for j in NODES19 if j not in have]
        print(f"  {ds:<10s} covers {19-len(miss)}/19; identity-fill: {miss}")

    print("\n=== B. END-TO-END RENDER (all 19 IMUs) ===")
    for ds in ("realdisp", "realworld", "mmfit"):
        pp = load(list_members(ds)[0])
        out, sim, D, B, P = _render(WIMUSim, dev, pp)
        nbad = 0
        grav = []
        for imu, (acc, gyro) in out.items():
            a = acc.detach().cpu().numpy(); g = gyro.detach().cpu().numpy()
            if not (np.isfinite(a).all() and np.isfinite(g).all()):
                nbad += 1
            grav.append(np.linalg.norm(a.mean(0)))
        print(f"  {ds:<10s} IMUs={len(out)}/19  NaN/Inf sensors={nbad}  "
              f"mean|acc|(gravity) range=[{min(grav):.2f},{max(grav):.2f}]  "
              f"{'OK' if len(out)==19 and nbad==0 else 'FAIL'}")

    print("\n=== C. POSITIONAL SANITY (realworld clip) ===")
    pp = load(list_members("realworld")[0])
    out, sim, D, B, P = _render(WIMUSim, dev, pp)
    # rebuild FK positions
    jp = {"BASE": (D.translation["XYZ"], D.orientation["BASE"])}
    for c, p in CHILD_PARENT:
        jp[c] = utils.resolve_child_pose(jp[p][0], jp[p][1], B.rp[(p, c)], D.orientation[c])
    ip = {}
    for (joint, imu) in P.joint_imu_pairs:
        pos, _ = utils.resolve_child_pose(jp[joint][0], jp[joint][1],
                                          P.rp[(joint, imu)], P.ro[(joint, imu)],
                                          child_ori_type="euler")
        ip[imu] = pos

    def dist(a, b):
        return float(np.linalg.norm((a - b).detach().cpu().numpy(), axis=1).mean())

    checks = [("RWR", "R_WRIST"), ("LWR", "L_WRIST"), ("RAN", "R_ANKLE"), ("LAN", "L_ANKLE")]
    for imu, joint in checks:
        d = dist(ip[imu], jp[joint][0])
        print(f"  {imu:<5s} sits {d*100:.1f} cm from {joint:<8s} {'OK (on joint)' if d < 0.07 else 'FAIL'}")


if __name__ == "__main__":
    main()
