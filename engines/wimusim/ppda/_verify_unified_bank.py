"""A-3 check: validate the unified LLM bank (latest_unified.json).

Asserts every finalized candidate's custom_B_overrides uses ONLY the 19-link
'PARENT__CHILD' keys (no stale 12-link keys), is L/R symmetric, and stays inside
[0.6, 1.5]x of the 19-link B_DEFAULT. Also reports placement / strap coverage.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))  # engines/wimusim
from dataset_configs.realdisp import consts as realdisp  # noqa: E402

BANK = HERE / "agent_runs" / "latest_unified.json"

# 19-link B_DEFAULT as 'PARENT__CHILD' -> np.array, the ground truth for keys+range.
DEFAULT = {f"{p}__{c}": np.asarray(v, float)
           for (p, c), v in realdisp.B_DEFAULT["rp"].items()}
VALID_KEYS = {k for k, v in DEFAULT.items() if np.linalg.norm(v) > 0}  # 17 non-zero
OLD_12LK = {"PELVIS__R_CLAVICLE", "PELVIS__L_CLAVICLE"}  # keys that MUST be gone

MIRROR = {  # right -> left ; x flips sign, other comps equal in magnitude
    "BELLY__R_CLAVICLE": "BELLY__L_CLAVICLE",
    "R_CLAVICLE__R_SHOULDER": "L_CLAVICLE__L_SHOULDER",
    "R_SHOULDER__R_ELBOW": "L_SHOULDER__L_ELBOW",
    "R_ELBOW__R_WRIST": "L_ELBOW__L_WRIST",
    "BASE__R_HIP": "BASE__L_HIP",
    "R_HIP__R_KNEE": "L_HIP__L_KNEE",
    "R_KNEE__R_ANKLE": "L_KNEE__L_ANKLE",
}


def main() -> int:
    data = json.loads(BANK.read_text())
    cands = [c["final_params"] for c in data.get("finalized_candidates", [])
             if c.get("final_params")]
    print(f"bank: {BANK}")
    print(f"finalized sets: {len(cands)}")
    print(f"19-link valid override keys ({len(VALID_KEYS)}): {sorted(VALID_KEYS)}\n")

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
        # 1) keys must all be valid 19-link, no old keys
        bad = [k for k in ov if k not in VALID_KEYS]
        if bad:
            problems.append(f"[{i}] INVALID/stale keys: {bad}")
        old = [k for k in ov if k in OLD_12LK]
        if old:
            problems.append(f"[{i}] STALE 12-link keys present: {old}")
        # 2) range [0.6,1.5]x on the non-zero (dominant) component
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
        # 3) L/R symmetry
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
    print("\nOK: all override sets use valid 19-link keys, symmetric, in-range.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
