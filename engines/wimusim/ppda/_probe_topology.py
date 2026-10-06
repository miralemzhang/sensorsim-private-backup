"""Probe: is the 12-link parent topology the SAME across datasets?

If yes -> feeding each dataset's D directly into realdisp's B/P is exact (no
retarget). If the arm chain differs (e.g. realworld CLAVICLE<-BELLY vs realdisp
CLAVICLE<-PELVIS), a direct plug drops the intermediate rotation.

We (1) print each dataset's own child_parent_pairs for the 12 link joints, and
(2) A/B the WORLD orientation of the 12 joints computed two ways on the SAME
realworld D:
  own    = walk realworld's OWN child_parent_pairs
  direct = walk realdisp's 12-joint child_parent_pairs, plugging D[child] as-is
and report the per-joint geodesic angle between them.

Run:  python -m engines.wimusim.ppda._probe_topology
"""
from __future__ import annotations

import numpy as np
from scipy.spatial.transform import Rotation as Rot

from engines.wimusim.ppda.loader import list_members, load
from engines.wimusim.ppda import parts
from dataset_configs.realdisp import consts as realdisp

LINK = parts.JOINT_ORDER
# realdisp 12-joint parent chain (child, parent), root BASE excluded
REALDISP_CP = [(c, p) for c, p in
               [(j, parts.JOINT_PARENT[j]) for j in LINK] if p is not None]


def _R(q_wxyz: np.ndarray) -> Rot:
    q = np.asarray(q_wxyz, float)
    q = q / np.linalg.norm(q, axis=-1, keepdims=True).clip(1e-12)
    return Rot.from_quat(q[..., [1, 2, 3, 0]])  # wxyz->xyzw


def _q(pp, j, n):
    q = pp.D.orientation[j].detach().cpu().numpy()[:n]
    return _R(q)


def world_own(pp, n):
    """world orientation walking the dataset's OWN child_parent_pairs."""
    cp = list(pp.B.child_parent_pairs)
    w = {"BASE": _q(pp, "BASE", n)}
    for child, parent in cp:
        w[child] = w[parent] * _q(pp, child, n)
    return w


def world_direct(pp, n):
    """world orientation walking realdisp's 12-joint chain, D[child] as-is."""
    w = {"BASE": _q(pp, "BASE", n)}
    for child, parent in REALDISP_CP:
        w[child] = w[parent] * _q(pp, child, n)
    return w


def geod_deg(a: Rot, b: Rot) -> float:
    return float(np.degrees((a * b.inv()).magnitude().mean()))


def main():
    print("realdisp 12-joint parent chain:")
    for c, p in REALDISP_CP:
        print(f"   {c:12s} <- {p}")

    for ds in ("realdisp", "realworld", "mmfit"):
        pp = load(list_members(ds)[0])
        cp = {c: p for c, p in pp.B.child_parent_pairs}
        print(f"\n{'='*64}\n{ds}: own parent of each 12-link joint\n{'='*64}")
        for j in LINK:
            if j == "BASE":
                continue
            own_par = cp.get(j, "??? (absent)")
            rd_par = parts.JOINT_PARENT[j]
            flag = "" if own_par == rd_par else "   <-- DIFFERS"
            print(f"   {j:12s} own_parent={str(own_par):12s} "
                  f"realdisp={rd_par}{flag}")

        n = min(200, pp.D.orientation["BASE"].shape[0])
        wo = world_own(pp, n)
        wd = world_direct(pp, n)
        print(f"  per-joint world-orientation diff (own vs direct-plug), deg:")
        for j in LINK:
            if j in wo and j in wd:
                print(f"     {j:12s} {geod_deg(wo[j], wd[j]):7.2f}")


if __name__ == "__main__":
    main()
