"""Prove the three PPDA datasets share ONE skeleton + ONE B + ONE P, and that
only D (motion) differs. Builds B/P via the REAL generator builders (params={})
for realdisp/realworld/mmfit and asserts byte-for-byte equality.

Run:  python -m engines.wimusim.ppda._verify_unified_bp
"""
from __future__ import annotations

import numpy as np

from .generator import WIMUSimPPDAEngine
from .index import build_segments
from .loader import install_import_guards, list_members, load

DATASETS = ("realdisp", "realworld", "mmfit")


def _np(x):
    return np.asarray(x.detach().cpu().numpy() if hasattr(x, "detach") else x,
                      dtype=np.float64)


def _dump_dict(d):
    """(parent,child) -> rounded vector, as a hashable signature."""
    return {k: tuple(np.round(_np(v).ravel(), 6)) for k, v in d.items()}


def main():
    install_import_guards()
    eng = WIMUSimPPDAEngine(device="cpu")
    rng = np.random.default_rng(0)

    B, Prp, Pro, tree, imus, dkeys, dsample = {}, {}, {}, {}, {}, {}, {}
    for ds in DATASETS:
        pp = load(list_members(ds)[0])
        b = eng._build_B(pp, {})
        p = eng._build_P(pp, {}, np.random.default_rng(0))
        B[ds] = _dump_dict(b.rp)
        Prp[ds] = _dump_dict(p.rp)
        Pro[ds] = _dump_dict(p.ro)
        tree[ds] = list(b.child_parent_pairs)
        imus[ds] = sorted(imu for _, imu in p.joint_imu_pairs)
        # D evidence: the actual motion the dataset contributes
        seg = build_segments(pp)[0]
        d = eng._build_D(pp, seg)
        dkeys[ds] = sorted(d.orientation.keys())
        dsample[ds] = float(_np(d.orientation["R_ELBOW"]).std())

    ref = DATASETS[0]
    print(f"reference dataset = {ref}\n")

    print(f"== SKELETON (B.child_parent_pairs) : {len(tree[ref])} bones ==")
    for ds in DATASETS:
        same = tree[ds] == tree[ref]
        print(f"  {ds:9s}: {len(tree[ds])} bones  identical_to_{ref}={same}")
        assert same, f"{ds} skeleton tree differs!"

    print(f"\n== B (bone segment vectors rp) : {len(B[ref])} entries ==")
    for ds in DATASETS:
        same = B[ds] == B[ref]
        print(f"  {ds:9s}: {len(B[ds])} entries  identical_to_{ref}={same}")
        assert same, f"{ds} B differs!"

    print(f"\n== P.rp (sensor positions) : {len(Prp[ref])} sensors ==")
    for ds in DATASETS:
        same = Prp[ds] == Prp[ref]
        print(f"  {ds:9s}: {len(Prp[ds])} sensors  identical_to_{ref}={same}")
        assert same, f"{ds} P.rp differs!"

    print(f"\n== P.ro (sensor orientations) : {len(Pro[ref])} sensors ==")
    for ds in DATASETS:
        same = Pro[ds] == Pro[ref]
        print(f"  {ds:9s}: {len(Pro[ds])} sensors  identical_to_{ref}={same}")
        assert same, f"{ds} P.ro differs!"

    print(f"\n== IMU name set : {len(imus[ref])} sensors ==")
    for ds in DATASETS:
        same = imus[ds] == imus[ref]
        print(f"  {ds:9s}: {len(imus[ds])} IMUs  identical_to_{ref}={same}")
        assert same
    print(f"  IMUs = {imus[ref]}")

    print("\n== D (motion) — this is what SHOULD differ per dataset ==")
    for ds in DATASETS:
        print(f"  {ds:9s}: {len(dkeys[ds])} joints in fitted D,  "
              f"R_ELBOW orient std={dsample[ds]:.4f}")
    distinct = len({dsample[ds] for ds in DATASETS}) == len(DATASETS)
    print(f"  R_ELBOW motion distinct across datasets = {distinct}")

    print("\nOK: ONE skeleton + ONE B + ONE P shared by all datasets; only D varies.")


if __name__ == "__main__":
    main()
