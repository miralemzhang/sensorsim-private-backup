"""Derive a 22-link (SMPL) parameter bank from the existing 19-link unified bank.

SMOKE / bootstrap ONLY. This programmatically relabels each candidate's
``custom_B_overrides`` (19-link PARENT__CHILD keys) onto the 22-link segment
keys so the 22-link build/render pipeline can run end-to-end. The FULL run will
instead use a fresh LLM ``bank_synth`` pass with a 22-link segment schema.

Key transform per candidate (uses consts_22lk.REMAP_19_TO_22 on both key sides):
  * general:      REMAP[P]__REMAP[C]                    (e.g. BELLY__NECK -> SPINE3__NECK,
                                                          BASE__R_HIP -> PELVIS__R_HIP)
  * spine split:  PELVIS__BELLY vector V ->  SPINE1__SPINE2 = V/2, SPINE2__SPINE3 = V/2
                  (old single 0.34 m segment is now two; PELVIS__SPINE1 stays [0,0,0])
  * new feet:     R/L_ANKLE__R/L_FOOT = foot_default * leg_scale (per-candidate),
                  where leg_scale ties foot size to that candidate's shank length.

Run:  cd engines/wimusim && python -m ppda.derive_bank_22lk
Writes: ppda/agent_runs/latest_unified22.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from dataset_configs.realdisp import consts_22lk as sk

BANK_DIR = Path(__file__).resolve().parent / "agent_runs"
SRC = BANK_DIR / "latest_unified.json"
DST = BANK_DIR / "latest_unified22.json"

FOOT_DEFAULT = {
    "R_ANKLE__R_FOOT": np.array(sk.B_DEFAULT["rp"][("R_ANKLE", "R_FOOT")]),
    "L_ANKLE__L_FOOT": np.array(sk.B_DEFAULT["rp"][("L_ANKLE", "L_FOOT")]),
}
# valid 22lk override keys (all bones except the zero-length PELVIS__SPINE1)
VALID_22 = {f"{p}__{c}" for (p, c) in sk.B_DEFAULT["rp"].keys()} - {"PELVIS__SPINE1"}


def _remap_key(k: str) -> str | None:
    parts = k.split("__")
    if len(parts) != 2:
        return None
    p, c = parts
    np_, nc = sk.REMAP_19_TO_22.get(p), sk.REMAP_19_TO_22.get(c)
    if np_ is None or nc is None:
        return None
    return f"{np_}__{nc}"


def _transform_overrides(ov: dict) -> dict:
    out: dict[str, list] = {}
    leg_scale = 1.0
    if "R_KNEE__R_ANKLE" in ov:
        try:
            leg_scale = float(abs(np.asarray(ov["R_KNEE__R_ANKLE"])[2]) / 0.36)
        except Exception:
            leg_scale = 1.0
    leg_scale = float(np.clip(leg_scale, 0.6, 1.5))

    for k, vec in ov.items():
        v = np.asarray(vec, dtype=float)
        if k == "PELVIS__BELLY":
            out["SPINE1__SPINE2"] = (v / 2.0).tolist()
            out["SPINE2__SPINE3"] = (v / 2.0).tolist()
            continue
        nk = _remap_key(k)
        if nk is None or nk not in VALID_22:
            continue
        out[nk] = v.tolist()
    # new feet segments, tied to this candidate's leg scale
    for fk, fdef in FOOT_DEFAULT.items():
        out[fk] = (fdef * leg_scale).tolist()
    return out


def main() -> None:
    data = json.loads(SRC.read_text())
    cands = data.get("finalized_candidates", [])
    n_ov = 0
    for c in cands:
        fp = c.get("final_params") or {}
        ov = fp.get("custom_B_overrides") or {}
        if ov:
            fp["custom_B_overrides"] = _transform_overrides(ov)
            n_ov += 1
        c["final_params"] = fp
    data["_derived_from"] = "latest_unified.json (19lk) via derive_bank_22lk (SMOKE)"
    DST.write_text(json.dumps(data, indent=1))
    # report
    sample = next((c["final_params"]["custom_B_overrides"]
                   for c in cands if c.get("final_params", {}).get("custom_B_overrides")), {})
    print(f"wrote {DST}")
    print(f"candidates: {len(cands)}  with overrides: {n_ov}")
    print(f"sample 22lk override keys ({len(sample)}): {sorted(sample)}")
    # sanity: every derived key is a valid 22lk bone
    bad = [k for k in sample if k not in VALID_22]
    print(f"invalid keys: {bad if bad else 'none'}")


if __name__ == "__main__":
    main()
