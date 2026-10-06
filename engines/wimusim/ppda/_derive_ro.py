"""Derive anatomically-aligned ro for the 3 synthetic REALDISP trunk sensors
(BASE/ROOT, R_CLAVICLE/RCL, L_CLAVICLE/LCL) so each is CO-ORIENTED with the
existing, WIMUSim-fitted BACK trunk sensor (which is already aligned to the trunk
anatomical axes).

Convention: matches wimusim.utils.resolve_child_pose, i.e.
    sensor_world = joint_world @ R_ro   (R_ro from euler 'XYZ', pytorch3d)
    => to make joint_world @ R_ro_new == PELVIS_world @ R_ro_BACK:
       R_ro_new = (joint_world^T @ PELVIS_world) @ R_ro_BACK = R_rel @ R_ro_BACK
We use scipy Rotation (uni-sig has no pytorch3d). pytorch3d quats are wxyz; scipy
is xyzw -> reorder. pytorch3d euler 'XYZ' == scipy intrinsic 'XYZ' (Rx@Ry@Rz).

Run from repo root:
    python -m engines.wimusim.ppda._derive_ro
"""
from __future__ import annotations

import numpy as np
from scipy.spatial.transform import Rotation as R

from engines.wimusim.ppda.loader import list_members, load

REF = "PELVIS"                       # BACK is mounted here
NEW = [("BASE", "ROOT"), ("R_CLAVICLE", "RCL"), ("L_CLAVICLE", "LCL")]
RO_BACK_DEG = np.array([90.0, 0.0, -90.0])
NFR = 300
NMEM = 6


def _local(pp, joint: str, n: int) -> R:
    """the RAW (parent-relative) orientation stored in D.orientation."""
    q = pp.D.orientation[joint].detach().cpu().numpy()[:n]          # wxyz
    q = q / np.linalg.norm(q, axis=1, keepdims=True).clip(1e-9)
    xyzw = q[:, [1, 2, 3, 0]]                                       # -> scipy
    return R.from_quat(xyzw)


def _world(pp, n: int) -> dict[str, R]:
    """forward-kinematics WORLD orientation for the trunk chain.
    parent chain (from B.child_parent_pairs): BASE(root) -> PELVIS ->
    {R_CLAVICLE, L_CLAVICLE}."""
    base = _local(pp, "BASE", n)                       # root: local == world
    pel = base * _local(pp, "PELVIS", n)               # PELVIS_w = BASE_w . D[PELVIS]
    rcl = pel * _local(pp, "R_CLAVICLE", n)
    lcl = pel * _local(pp, "L_CLAVICLE", n)
    return {"BASE": base, "PELVIS": pel, "R_CLAVICLE": rcl, "L_CLAVICLE": lcl}


def main() -> None:
    ro_back = R.from_euler("XYZ", RO_BACK_DEG, degrees=True)
    members = list_members("realdisp")[:NMEM]
    print(f"using {len(members)} members\n")

    rel_means = {j: [] for j, _ in NEW}
    for m in members:
        pp = load(m)
        W = _world(pp, NFR)
        Rp = W[REF]
        row = [f"{m[-30:]:>30s}"]
        for j, _ in NEW:
            Rj = W[j]
            Rrel = Rj.inv() * Rp                     # joint -> PELVIS, per frame
            Rrel_mean = Rrel.mean()                  # chordal mean rotation
            spread = (Rrel * Rrel_mean.inv()).magnitude()
            rel_means[j].append(Rrel_mean)
            row.append(f"{j[:4]}:{np.degrees(Rrel_mean.magnitude()):5.1f}deg"
                       f"(spr<{np.degrees(spread.max()):.1f})")
        print("  ".join(row))

    print("\n=== derived ro (deg, XYZ) so each new sensor == BACK world frame ===")
    fixed = {}
    for j, imu in NEW:
        Rrel_all = R.concatenate(rel_means[j]).mean()
        disagree = np.degrees(
            (R.concatenate(rel_means[j]) * Rrel_all.inv()).magnitude().max())
        ro_new = Rrel_all * ro_back
        e = ro_new.as_euler("XYZ", degrees=True)
        fixed[j] = e
        print(f"  ({j:>11s},{imu:>4s}): ro = [{e[0]:8.2f}, {e[1]:8.2f}, {e[2]:8.2f}]"
              f"   (cross-member R_rel disagree < {disagree:.1f} deg)")

    print("\n=== verify (member 0): residual geodesic vs BACK world frame ===")
    pp = load(members[0])
    W = _world(pp, NFR)
    Rp = W[REF]
    Rback_world = Rp * ro_back
    for j, imu in NEW:
        Rrel_all = R.concatenate(rel_means[j]).mean()
        ro_new = Rrel_all * ro_back
        Rj = W[j]
        resid = np.degrees((Rj * ro_new * Rback_world.inv()).magnitude())
        naive = np.degrees((Rj * ro_back * Rback_world.inv()).magnitude())
        print(f"  {j:>11s}: derived ro residual mean={resid.mean():5.2f} "
              f"max={resid.max():5.2f} deg   |   naive [90,0,-90] "
              f"mean={naive.mean():5.1f} max={naive.max():5.1f} deg")


if __name__ == "__main__":
    main()
