"""Probe for the unified 19-link skeleton design.

For one recording of each dataset (realdisp / realworld / mmfit) print:
  * B.child_parent_pairs   (the fitted skeleton tree)
  * B.rp keys + values     (bone segment vectors -> source of the 19-node B_DEFAULT)
  * D.orientation keys      (which joints each dataset's motion actually covers)

Goal: lift a canonical 19-node B_DEFAULT from realworld's fitted B, and see which
joints realdisp is missing (need identity fill).

Run:  python -m engines.wimusim.ppda._probe_19lk
"""
from __future__ import annotations

import numpy as np

from engines.wimusim.ppda.loader import list_members, load

np.set_printoptions(precision=3, suppress=True)

# realworld 20-joint tree minus NOSE -> our target 19 nodes.
NOSE = {"NOSE"}


def _np(v) -> np.ndarray:
    try:
        v = v.detach().cpu().numpy()
    except AttributeError:
        pass
    return np.asarray(v).reshape(-1)


def _first(dataset: str) -> str:
    ms = list_members(dataset)
    return ms[0]


def _dump(tag: str, member: str) -> dict:
    pp = load(member)
    cp = {c: p for c, p in pp.B.child_parent_pairs}
    joints_tree = set(cp.keys()) | {p for p in cp.values()}
    d_keys = set(pp.D.orientation.keys())
    print(f"\n================= {tag} =================")
    print(f"member: {member}")
    print(f"tree joints ({len(joints_tree)}): {sorted(joints_tree)}")
    print(f"D.orientation joints ({len(d_keys)}): {sorted(d_keys)}")
    print("child -> parent:")
    for c, p in pp.B.child_parent_pairs:
        print(f"    {p:>12s} -> {c}")
    print("B.rp (segment vectors, meters):")
    for k, v in pp.B.rp.items():
        print(f"    {str(k):<28s} {_np(v)}")
    return {"cp": cp, "tree": joints_tree, "d": d_keys, "rp": pp.B.rp}


def main() -> None:
    info = {}
    for ds in ("realdisp", "realworld", "mmfit"):
        try:
            info[ds] = _dump(ds, _first(ds))
        except Exception as e:  # noqa: BLE001
            print(f"\n[{ds}] FAILED: {type(e).__name__}: {e}")

    if "realworld" in info:
        rw = info["realworld"]["tree"]
        target19 = sorted(rw - NOSE)
        print("\n================= TARGET 19-LINK =================")
        print(f"realworld tree - NOSE -> {len(target19)} nodes:")
        print(target19)
        for ds in ("realdisp", "mmfit"):
            if ds in info:
                have = info[ds]["d"]
                missing = sorted(set(target19) - have)
                print(f"\n[{ds}] D covers {len(have & set(target19))}/19; "
                      f"MISSING (identity-fill): {missing}")


if __name__ == "__main__":
    main()
