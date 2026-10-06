"""Feasibility probe for the advisor's mixed-source P plan:
  * prefer realworld native P where it exists,
  * fall back to realdisp consts P for joints realworld lacks,
  * use mmfit for the wrists.

For each of the 19 skeleton joints, show what each source can actually provide
(rp + ro), apply the advisor rule, and flag joints that NO dataset natively
sensors (must be hand-authored regardless).

Run:  python -m engines.wimusim.ppda._probe_Pmix
"""
from __future__ import annotations

import sys
sys.path.insert(0, "engines/wimusim")

import numpy as np

from engines.wimusim.ppda.loader import list_members, load
from dataset_configs.realdisp import consts as rd

np.set_printoptions(precision=2, suppress=True)

NODES19 = [
    "BASE", "PELVIS", "BELLY", "NECK", "HEAD",
    "R_CLAVICLE", "L_CLAVICLE", "R_SHOULDER", "L_SHOULDER",
    "R_ELBOW", "L_ELBOW", "R_WRIST", "L_WRIST",
    "R_HIP", "L_HIP", "R_KNEE", "L_KNEE", "R_ANKLE", "L_ANKLE",
]
WRISTS = {"R_WRIST", "L_WRIST"}


def _np(v):
    try:
        v = v.detach().cpu().numpy()
    except AttributeError:
        pass
    return np.asarray(v).reshape(-1)


def _src_map(pp):
    """joint -> (imu, rp, ro_deg) from a native pickle P."""
    out = {}
    for (j, imu) in pp.P.joint_imu_pairs:
        rp = _np(pp.P.rp[(j, imu)])
        ro = _np(pp.P.ro[(j, imu)])
        ro_deg = np.rad2deg(ro) if ro.size == 3 else ro
        out[j] = (imu, rp, ro_deg)
    return out


def main():
    rw = _src_map(load(list_members("realworld")[0]))
    mf = _src_map(load(list_members("mmfit")[0]))
    rd_map = {}
    for (j, imu) in rd.P_DEFAULT["rp"].keys():
        rp = _np(rd.P_DEFAULT["rp"][(j, imu)])
        ro = np.rad2deg(_np(rd.P_DEFAULT["ro"][(j, imu)]))
        rd_map[j] = (imu, rp, ro)

    print(f"{'joint':<12s} {'RW':<4s}{'RD':<4s}{'MF*':<5s} {'chosen':<10s} note")
    print("-" * 78)
    gaps = []
    for j in NODES19:
        has_rw = j in rw
        has_rd = j in rd_map
        # mmfit only has R_ELBOW/L_ELBOW anchors -> maps to the wrist watch
        mf_for_wrist = j in WRISTS  # candidate: borrow mmfit elbow-anchored watch
        # advisor rule
        if has_rw:
            chosen = "realworld"
        elif j in WRISTS:
            chosen = "mmfit*"
        elif has_rd:
            chosen = "realdisp"
        else:
            chosen = "NONE"
            gaps.append(j)
        note = ""
        if j in WRISTS:
            note = "mmfit watch anchored to ELBOW, not WRIST -> must re-anchor to WRIST node"
        if chosen == "NONE":
            note = "no dataset sensors this joint -> MUST hand-author"
        print(f"{j:<12s} {'Y' if has_rw else '-':<4s}"
              f"{'Y' if has_rd else '-':<4s}"
              f"{'Y' if mf_for_wrist else '-':<5s} {chosen:<10s} {note}")

    print("\n* MF column = mmfit; its only P anchors are R_ELBOW/L_ELBOW (the wrist watch).")
    print(f"\nrealworld covers {sum(j in rw for j in NODES19)}/19 (left+trunk).")
    print(f"realdisp  covers {sum(j in rd_map for j in NODES19)}/19.")
    print(f"joints with NO native source anywhere (author regardless): {gaps}")

    # show the raw rw values that would be adopted
    print("\n--- realworld native values that would be adopted ---")
    for j in NODES19:
        if j in rw:
            imu, rp, ro = rw[j]
            print(f"  {j:<12s} imu={imu:<5s} rp={rp}  ro(deg)={ro}")
    print("\n--- mmfit wrist-watch values (elbow-anchored) ---")
    for j in ("R_ELBOW", "L_ELBOW"):
        if j in mf:
            imu, rp, ro = mf[j]
            print(f"  {j:<12s} imu={imu:<5s} rp={rp}  ro(deg)={ro}")


if __name__ == "__main__":
    main()
