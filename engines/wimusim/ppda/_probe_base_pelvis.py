"""Probe: is PELVIS (and BASE) D near-identity or does it carry real motion?

Decides the 22-link BASE+PELVIS merge strategy (compose vs just-BASE).
Run: python -m ppda._probe_base_pelvis   (cwd = engines/wimusim)
"""
import numpy as np

from .loader import list_members, load


def _ang_deg(q):
    """geodesic angle (deg) of each unit quaternion [w,x,y,z] from identity."""
    q = np.asarray(q, dtype=np.float64)
    w = np.clip(np.abs(q[:, 0]), -1.0, 1.0)
    return 2.0 * np.degrees(np.arccos(w))


for ds in ("realdisp", "realworld", "mmfit"):
    m = list_members(ds)[0]
    pp = load(m)
    keys = list(pp.D.orientation.keys())
    print(f"\n=== {ds}  member={m} ===")
    print(f"  D.orientation keys ({len(keys)}): {keys}")
    for j in ("BASE", "PELVIS"):
        if j in pp.D.orientation:
            q = pp.D.orientation[j]
            q = q.detach().cpu().numpy() if hasattr(q, "detach") else np.asarray(q)
            ang = _ang_deg(q)
            print(f"  {j:7s}: n={len(q)}  |rot from identity| "
                  f"mean={ang.mean():.2f} deg  max={ang.max():.2f} deg  "
                  f"std={ang.std():.2f}")
        else:
            print(f"  {j:7s}: ABSENT (would be identity-filled)")
