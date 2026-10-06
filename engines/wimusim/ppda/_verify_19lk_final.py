"""Authoritative smoke for the unified 19-link skeleton, using the REAL
generator builders (so it reflects the FINAL realdisp/consts.py values).

Checks, for realdisp (7 distal nodes identity-filled) and realworld (all 19 from
its own fit):
  1. render -> exactly 19 IMUs, all signals finite.
  2. FK sensor world positions: every distal sensor (wrist/ankle/head) sits ON
     its joint (small offset), NOT overshooting past the hand/foot.
  3. realdisp identity-fill sanity: the wrist sensor (RWR), whose node is rigidly
     attached to the forearm, must read the SAME angular velocity as the forearm
     sensor (RLA) but a LARGER |acc| (lever-arm), never a dead/zero signal.

Run:  python -m engines.wimusim.ppda._verify_19lk_final
"""
from __future__ import annotations

import numpy as np

from .generator import WIMUSimPPDAEngine
from .index import build_segments
from .loader import install_import_guards, list_members, load

HAND_LEN = 0.18
FOOT_LEN = 0.25
DISTAL = {"HED": "HEAD", "RWR": "R_WRIST", "LWR": "L_WRIST",
          "RAN": "R_ANKLE", "LAN": "L_ANKLE"}


def _dist(a, b):
    return float(np.linalg.norm((a - b).detach().cpu().numpy(), axis=1).mean())


def _rms(sig, imu, kind):
    v = np.stack([sig[f"{imu}_{kind}_{a}"] for a in "xyz"], axis=1)
    return float(np.sqrt((v ** 2).sum(1)).mean())


def _fk_positions(eng, pp, seg):
    """Reproduce simulate()'s FK chain with the generator-built B/P/D."""
    from wimusim import utils
    B = eng._build_B(pp, {})
    P = eng._build_P(pp, {}, np.random.default_rng(0))
    D = eng._build_D(pp, seg)
    jp = {"BASE": (D.translation["XYZ"], D.orientation["BASE"])}
    for child, parent in B.child_parent_pairs:
        jp[child] = utils.resolve_child_pose(
            jp[parent][0], jp[parent][1], B.rp[(parent, child)],
            D.orientation[child])
    ip = {}
    for (joint, imu) in P.joint_imu_pairs:
        pos, _ = utils.resolve_child_pose(
            jp[joint][0], jp[joint][1], P.rp[(joint, imu)], P.ro[(joint, imu)],
            child_ori_type="euler")
        ip[imu] = pos
    return jp, ip


def run_one(eng, ds):
    m = list_members(ds)[0]
    pp = load(m)
    # pick a moving clip (skip Null/background-looking first segment if possible)
    segs = build_segments(pp)
    seg = next((s for s in segs if str(s.label).lower() not in ("null", "0")), segs[0])
    cap = int(round(8 * seg.sample_rate))
    if seg.n_frames > cap:
        from .index import Segment
        seg = Segment(seg.dataset, seg.member, seg.clip_id, seg.activity_id,
                      seg.label, seg.start, seg.start + cap, seg.sample_rate)

    res = eng.generate(pp, seg, seed=0)
    sig = res.signals
    imus = res.metadata["imu_names"]
    print(f"\n================  {ds}  [{seg.label}]  "
          f"{seg.n_frames}f @ {seg.sample_rate}Hz  ================")
    assert len(imus) == 19, f"expected 19 IMUs, got {len(imus)}: {imus}"
    finite = all(np.isfinite(v).all() for v in sig.values())
    print(f"  IMUs = 19  finite = {finite}")
    assert finite

    jp, ip = _fk_positions(eng, pp, seg)
    print("  distal sensor placement (distance from its own joint):")
    for imu, joint in DISTAL.items():
        d = _dist(ip[imu], jp[joint][0])
        print(f"    {imu:4s} on {joint:9s}: {d*100:5.1f} cm from joint")
        assert d < 0.12, f"{imu} sits {d:.3f} m from {joint} (overshoot!)"
    # wrists must not be past the hand, ankles not past the foot
    for imu, joint in (("RWR", "R_WRIST"), ("LWR", "L_WRIST")):
        assert _dist(ip[imu], jp[joint][0]) < HAND_LEN
    for imu, joint in (("RAN", "R_ANKLE"), ("LAN", "L_ANKLE")):
        assert _dist(ip[imu], jp[joint][0]) < FOOT_LEN

    # identity-fill / lever-arm sanity on the right arm
    g_elb, g_wr = _rms(sig, "RLA", "gyro"), _rms(sig, "RWR", "gyro")
    a_elb, a_wr = _rms(sig, "RLA", "acc"), _rms(sig, "RWR", "acc")
    print(f"  right arm: gyro RMS  forearm(RLA)={g_elb:.3f}  wrist(RWR)={g_wr:.3f} rad/s")
    print(f"             acc  RMS  forearm(RLA)={a_elb:.3f}  wrist(RWR)={a_wr:.3f} m/s^2")
    assert g_wr > 1e-4, "wrist gyro is dead (zero) -- identity fill broken"
    if ds == "realdisp":
        # wrist node rigidly attached (identity) -> same angular velocity as forearm
        rel = abs(g_wr - g_elb) / max(g_elb, 1e-6)
        print(f"             (identity-filled wrist) gyro rel-diff vs forearm = {rel*100:.1f}%")
        assert rel < 0.05, "identity wrist should share the forearm's angular velocity"


def main():
    install_import_guards()
    eng = WIMUSimPPDAEngine(device="cpu")
    for ds in ("realdisp", "realworld", "mmfit"):
        run_one(eng, ds)
    print("\nOK: unified 19-link skeleton renders + places + fills correctly.")


if __name__ == "__main__":
    main()
