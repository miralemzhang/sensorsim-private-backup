"""C6 render smoke: unified bank + 19-link packing, all 3 datasets, no LLM.

For realdisp/realworld/mmfit: load one member, take one active 10 s clip, draw 2
B/P/H/E sets from the UNIFIED bank, render with WIMUSim, pack via _to_19lk.
Asserts (200,19,6), all 19 slots populated, finite; also renders the same clip
with override ON vs OFF to prove the unified custom_B_overrides actually reshapes
the skeleton (distal sensors move -> signal changes).
"""
from __future__ import annotations

import copy

import numpy as np

from ppda import param_bank, preprocess
from ppda.build_trainset import _proxy_pp, _seg, _to_19lk
from ppda.generator import WIMUSimPPDAEngine


def main() -> int:
    eng = WIMUSimPPDAEngine(device="cpu")
    for ds in ("realdisp", "realworld", "mmfit"):
        picked = None
        for pp, dclips in preprocess.iter_clips([ds], members_limit=1):
            for dc in dclips:
                if not dc.is_background:
                    picked = (pp, dc)
                    break
            if picked:
                break
        assert picked, f"no active clip for {ds}"
        pp, dc = picked
        prms = param_bank.draws_for_clip(ds, dc.clip_id, n=2, seed=0)
        proxy, seg = _proxy_pp(pp, dc), _seg(dc)

        a0, act0 = _to_19lk(eng.generate(proxy, seg, seed=1, params=prms[0]))
        a1, act1 = _to_19lk(eng.generate(proxy, seg, seed=2, params=prms[1]))
        assert a0.shape == (200, 19, 6), a0.shape
        assert len(act0) == 19 and len(act1) == 19, (act0, act1)
        assert np.isfinite(a0).all() and np.isfinite(a1).all()

        # override ON vs OFF on the SAME draw/seed -> isolate skeleton effect
        p_on = prms[0]
        p_off = copy.deepcopy(prms[0])
        p_off["custom_B_overrides"] = {}
        p_off["body_scale"] = 1.0
        b_on, _ = _to_19lk(eng.generate(proxy, seg, seed=7, params=p_on))
        b_off, _ = _to_19lk(eng.generate(proxy, seg, seed=7, params=p_off))
        # right wrist node = index 8 (distal -> most lever-arm sensitive)
        wr = 8
        d_wrist = float(np.abs(b_on[:, wr] - b_off[:, wr]).max())

        print(f"{ds:10s} clip={dc.clip_id} shape={a0.shape} active={len(act0)} "
              f"finite=OK | ov0={len(prms[0]['custom_B_overrides'])} "
              f"ov1={len(prms[1]['custom_B_overrides'])} | "
              f"draw0-vs-draw1 max|Δ|={np.abs(a0 - a1).max():.3f} | "
              f"override ON-vs-OFF wrist max|Δ|={d_wrist:.3f}")
        assert d_wrist > 1e-3, f"{ds}: override had no effect on wrist signal"

    print("\nSMOKE OK: 3 datasets -> (200,19,6), 19/19 active, finite; "
          "unified override reshapes skeleton (wrist signal changes).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
