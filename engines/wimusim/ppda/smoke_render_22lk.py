"""SMOKE: render one real clip on the 22-link (SMPL) skeleton and verify
  (1) output tensor is (WIN, 22, 6),
  (2) all 22 sensors are populated,
  (3) the 3 filler nodes (SPINE2 / L_FOOT / R_FOOT) exhibit ONLY rigid
      parent-driven motion — i.e. their gyroscope angular-rate MAGNITUDE equals
      the parent segment's at every step (identity joint => same rigid-body
      angular velocity; sensor frames differ by a constant tilt, so |gyro| is
      preserved). Independent joint rotation would break this equality.

Run: cd engines/wimusim && PYTHONPATH=<repo> python -m ppda.smoke_render_22lk
"""
from __future__ import annotations

import os

os.environ.setdefault("PPDA_BANK_NAME", "unified22")

import numpy as np

from . import build_trainset_22lk as B
from . import param_bank, preprocess
from .generator_22lk import WIMUSimPPDA22Engine

# filler -> parent (must match consts_22lk.JOINT_PARENT)
FILLER_PARENT = {"SPINE2": "SPINE1", "L_FOOT": "L_ANKLE", "R_FOOT": "R_ANKLE"}


def _gyro_by_joint(res) -> dict:
    sig = res.signals
    out = {}
    for joint, imu in res.metadata["joint_imu_pairs"]:
        out[joint] = np.stack([sig[f"{imu}_gyro_{a}"] for a in "xyz"], axis=1)
    return out


def main() -> None:
    datasets = ["realdisp"]
    bg_keep, _ = preprocess.plan_bg_subsample(datasets, bg_ratio=0.15, seed=0,
                                              members_limit=1)
    eng = WIMUSimPPDA22Engine(device="cpu")

    got = None
    for pp, dclips in preprocess.iter_clips(datasets, bg_keep_keys=bg_keep,
                                            members_limit=1):
        for dc in dclips:
            got = (pp, dc)
            break
        if got:
            break
    assert got, "no clip found"
    pp, dc = got
    print(f"clip: dataset={dc.dataset} member={pp.member} "
          f"activity={dc.label!r} clip_id={dc.clip_id}")

    params = param_bank.draws_for_clip(dc.dataset, dc.clip_id, n=1, seed=0)
    prm = params[0]
    print(f"draw override keys: {sorted((prm.get('custom_B_overrides') or {}).keys())}")

    proxy = B._proxy_pp(pp, dc)
    print(f"proxy D.orientation keys after remap ({len(proxy.D.orientation)}): "
          f"{sorted(proxy.D.orientation.keys())}")

    seg = B._seg(dc)
    res = eng.generate(proxy, seg, seed=int(prm.get("random_seed") or 0), params=prm)

    # CLEAN render (no H noise/bias) for the exact-kinematics rigidity check:
    # the domain-randomized draw above adds independent per-sensor gyro noise, so
    # rigidity must be verified on the noise-free forward pass.
    from .caption_22lk import CLEAN_PARAMS
    res_clean = eng.generate(proxy, seg, seed=0, params=dict(CLEAN_PARAMS))

    arr, active = B._to_22lk(res)
    print(f"\n[1] tensor shape: {arr.shape}  (expect ({B.WIN}, 22, 6))")
    assert arr.shape == (B.WIN, 22, 6), arr.shape
    print(f"[2] populated sensor indices: {len(active)}/22  -> "
          f"{'OK' if len(active) == 22 else 'MISSING ' + str(sorted(set(range(22)) - set(active)))}")
    assert len(active) == 22

    # [3] filler rigidity on the CLEAN render: an identity-D child rigidly shares
    # its parent's world orientation, so the two sensors read the SAME angular
    # velocity magnitude (frames differ only by a constant tilt -> |gyro| equal).
    gyro = _gyro_by_joint(res_clean)
    print("\n[3] filler rigid-parent-follow check on CLEAN render (|gyro| vs parent):")
    all_ok = True
    for filler, parent in FILLER_PARENT.items():
        gf = np.linalg.norm(gyro[filler], axis=1)
        gp = np.linalg.norm(gyro[parent], axis=1)
        denom = np.maximum(gp.max(), 1e-6)
        rel = np.abs(gf - gp).max() / denom
        indep = np.abs(gf - gp).max()  # abs deg/s discrepancy
        ok = rel < 1e-2  # allow tiny finite-difference/frame numeric error
        all_ok &= ok
        print(f"    {filler:8s} vs {parent:8s}: "
              f"max|Δ|={indep:.4e} deg/s  rel={rel:.2e}  "
              f"parent|gyro|max={gp.max():.3f}  -> {'RIGID-OK' if ok else 'FAIL'}")
    # contrast: a genuinely independent joint (SPINE1 lumbar) should NOT equal BASE
    g1 = np.linalg.norm(gyro['SPINE1'], axis=1)
    g0 = np.linalg.norm(gyro['BASE'], axis=1)
    contrast = np.abs(g1 - g0).max()
    print(f"    (contrast) SPINE1 vs BASE max|Δ|={contrast:.3f} deg/s "
          f"(expect >> filler Δ: SPINE1 carries real independent lumbar motion)")

    print(f"\nRESULT: {'ALL SMOKE CHECKS PASSED' if all_ok else 'FILLER RIGIDITY FAILED'}")
    assert all_ok


if __name__ == "__main__":
    main()
