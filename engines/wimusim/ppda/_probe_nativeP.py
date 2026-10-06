"""Dump the NATIVE P (sensor placement) fitted in each dataset's pickle, to check
whether extending from realworld's 5 sensors vs realdisp's 12 would land on the
same placement convention.

Run:  python -m engines.wimusim.ppda._probe_nativeP
"""
from __future__ import annotations

import numpy as np

from engines.wimusim.ppda.loader import list_members, load

np.set_printoptions(precision=3, suppress=True)


def _np(v) -> np.ndarray:
    try:
        v = v.detach().cpu().numpy()
    except AttributeError:
        pass
    return np.asarray(v).reshape(-1)


def _dump(tag: str, member: str) -> None:
    pp = load(member)
    P = pp.P
    print(f"\n================= {tag} native P =================")
    print(f"member: {member}")
    print(f"imu_names ({len(P.imu_names)}): {list(P.imu_names)}")
    print(f"joint_imu_pairs: {list(P.joint_imu_pairs)}")
    print("rp (sensor offset, m) | ro (deg):")
    for k in P.rp.keys():
        rp = _np(P.rp[k])
        ro = P.ro[k]
        ro = _np(ro)
        # ro may be stored as radians (Euler) or quaternion(4). Report both raw + deg.
        if ro.size == 3:
            ro_deg = np.rad2deg(ro)
            print(f"    {str(k):<26s} rp={rp}  ro(rad)={ro}  ro(deg)={ro_deg}")
        else:
            print(f"    {str(k):<26s} rp={rp}  ro={ro}  (size={ro.size})")


def main() -> None:
    for ds in ("realdisp", "realworld", "mmfit"):
        try:
            _dump(ds, list_members(ds)[0])
        except Exception as e:  # noqa: BLE001
            print(f"\n[{ds}] FAILED: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
