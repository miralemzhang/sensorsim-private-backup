"""A-3 check (22-link): validate the unified 22-link LLM bank (latest_unified22.json).

22-link counterpart of ``_verify_unified_bank.py``. Asserts every finalized
candidate's custom_B_overrides uses ONLY the 20 valid 22-link SMPL-topology
'PARENT__CHILD' keys (no stale 19-link keys such as BELLY__/PELVIS__/*_CLAVICLE),
is L/R symmetric (including the new foot bones), and stays inside [0.6, 1.5]x of
the 22-link B_DEFAULT. Also reports placement / strap coverage.

Run:  cd engines/wimusim && python -m ppda._verify_unified_bank_22lk
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))  # engines/wimusim
from dataset_configs.realdisp import consts_22lk as sk  # noqa: E402

BANK = HERE / "agent_runs" / "latest_unified22.json"

# 22-link B_DEFAULT as 'PARENT__CHILD' -> np.array, the ground truth for keys+range.
DEFAULT = {f"{p}__{c}": np.asarray(v, float)
           for (p, c), v in sk.B_DEFAULT["rp"].items()}
VALID_KEYS = {k for k, v in DEFAULT.items() if np.linalg.norm(v) > 0}  # 20 non-zero
# The zero-length BASE__SPINE1 must never be overridden.
ZERO_KEYS = {k for k, v in DEFAULT.items() if np.linalg.norm(v) == 0}
# 19-link node tokens that must NOT appear in any 22-link key.
STALE_19LK_TOKENS = ("BELLY", "PELVIS", "CLAVICLE")

MIRROR = {  # right -> left ; x flips sign, other comps equal in magnitude
    "SPINE3__R_COLLAR": "SPINE3__L_COLLAR",
    "R_COLLAR__R_SHOULDER": "L_COLLAR__L_SHOULDER",
    "R_SHOULDER__R_ELBOW": "L_SHOULDER__L_ELBOW",
    "R_ELBOW__R_WRIST": "L_ELBOW__L_WRIST",
    "BASE__R_HIP": "BASE__L_HIP",
    "R_HIP__R_KNEE": "L_HIP__L_KNEE",
    "R_KNEE__R_ANKLE": "L_KNEE__L_ANKLE",
    "R_ANKLE__R_FOOT": "L_ANKLE__L_FOOT",
}


def main() -> int:
    if not BANK.exists():
        print(f"bank not found: {BANK}\n"
              "run the 22-link bank first: "
              "PPDA_SKELETON=22lk PPDA_DATASETS=unified python -m ppda.run_agent")
        return 2
    data = json.loads(BANK.read_text())
    cands = [c["final_params"] for c in data.get("finalized_candidates", [])
             if c.get("final_params")]
    print(f"bank: {BANK}")
    print(f"finalized sets: {len(cands)}")
    print(f"22-link valid override keys ({len(VALID_KEYS)}): {sorted(VALID_KEYS)}")
    print(f"non-overridable zero-length keys: {sorted(ZERO_KEYS)}\n")

    n_with_ov = 0
    problems: list[str] = []
    key_hist: dict[str, int] = {}
    for i, c in enumerate(cands):
        ov = c.get("custom_B_overrides") or {}
        strap = c.get("loose_strap")
        pm = c.get("placement_perturbation_m")
        pd = c.get("placement_perturbation_deg")
        bs = c.get("body_scale")
        tag = f"[{i}] ov={len(ov)} strap={strap} place=({pm},{pd}) body_scale={bs}"
        if not ov:
            print(tag + "  (uniform body_scale path)")
            continue
        n_with_ov += 1
        for k in ov:
            key_hist[k] = key_hist.get(k, 0) + 1
        # 1) keys must all be valid 22-link, no stale 19-link keys, no zero-length key
        bad = [k for k in ov if k not in VALID_KEYS]
        if bad:
            problems.append(f"[{i}] INVALID keys (not a 22lk override bone): {bad}")
        stale = [k for k in ov
                 if any(tok in k for tok in STALE_19LK_TOKENS)]
        if stale:
            problems.append(f"[{i}] STALE 19-link keys present: {stale}")
        zero = [k for k in ov if k in ZERO_KEYS]
        if zero:
            problems.append(f"[{i}] zero-length key overridden (forbidden): {zero}")
        # 2) range [0.6,1.5]x per axis; zero-default axis must stay zero
        for k, vec in ov.items():
            if k not in DEFAULT:
                continue
            d = DEFAULT[k]
            v = np.asarray(vec, float)
            for ax in range(3):
                if abs(d[ax]) < 1e-9:
                    if abs(v[ax]) > 1e-6:
                        problems.append(f"[{i}] {k} axis{ax} nonzero where default 0: {v[ax]}")
                else:
                    r = v[ax] / d[ax]
                    if not (0.6 - 1e-6 <= r <= 1.5 + 1e-6):
                        problems.append(f"[{i}] {k} axis{ax} ratio {r:.2f} out of [0.6,1.5]")
        # 3) L/R symmetry (x flips sign; y/z equal). Foot bones have x=0 -> still holds.
        for rk, lk in MIRROR.items():
            if (rk in ov) != (lk in ov):
                problems.append(f"[{i}] asymmetric: {rk} vs {lk} (one side missing)")
            elif rk in ov and lk in ov:
                rv, lv = np.asarray(ov[rk], float), np.asarray(ov[lk], float)
                if abs(rv[0] + lv[0]) > 1e-6:
                    problems.append(f"[{i}] {rk}/{lk} x not mirrored: {rv[0]} vs {lv[0]}")
                if np.any(np.abs(rv[1:] - lv[1:]) > 1e-6):
                    problems.append(f"[{i}] {rk}/{lk} y/z not equal")
        print(tag + "  keys=" + ",".join(sorted(ov)))

    print(f"\nsets with overrides: {n_with_ov}/{len(cands)}")
    print("override key frequency:")
    for k in sorted(key_hist, key=lambda x: -key_hist[x]):
        flag = "" if k in VALID_KEYS else "  <-- INVALID"
        print(f"   {key_hist[k]:2d}  {k}{flag}")

    if problems:
        print(f"\n!!! {len(problems)} PROBLEMS:")
        for p in problems:
            print("   " + p)
        return 1
    print("\nOK: all override sets use valid 22-link keys, symmetric, in-range.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
