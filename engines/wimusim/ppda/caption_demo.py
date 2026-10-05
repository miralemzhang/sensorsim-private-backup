"""Generate sample ground-truth captions for the three representative PPDA clips.

Uses the SAME fixed representative clip (ppda.clips.representative) that the LLM
review / IMU generation / visualization use, so the caption, the numbers and the
figures all describe one identical clip. Writes:

  captions/caption_<ds>.txt   human-readable layered caption + key numbers
  captions/caption_<ds>.json  structured features (for viz + results doc)
"""
from __future__ import annotations

import json
import os
import sys
import time

import numpy as np

# L3 runs a WIMUSim forward pass via ppda.generator, which imports the
# SensorSim-level ``engines`` package — make the SensorSim root importable.
_SENSORSIM_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _SENSORSIM_ROOT not in sys.path:
    sys.path.insert(0, _SENSORSIM_ROOT)

from ppda import caption, clips

OUT_DIR = os.environ.get(
    "CAPTION_OUT_DIR", os.path.join(os.path.dirname(__file__), "captions"))
# training-pool artifacts (one atomic ≤77-token caption per line) go next to
# the human-readable captions dir, in a sibling ``pool/`` folder.
POOL_DIR = os.path.join(os.path.dirname(OUT_DIR.rstrip("/")), "pool")
DATASETS = ("realdisp", "realworld", "mmfit")

CLIP_LIMIT = 77
_NTOK = None  # (fn, name), lazily initialised


def _ntok_fn():
    """CLIP token counter (same BPE clip.tokenize uses); heuristic fallback so
    the demo still runs offline. Used to GUARD that every pooled line fits 77."""
    global _NTOK
    if _NTOK is None:
        try:
            from transformers import CLIPTokenizerFast
            tk = CLIPTokenizerFast.from_pretrained("openai/clip-vit-base-patch32")
            _NTOK = ((lambda s: len(tk(s)["input_ids"])), "clip")
        except Exception as e:  # noqa: BLE001
            _NTOK = ((lambda s: int(len(s.split()) / 0.75) + 2),
                     f"heuristic({type(e).__name__})")
    return _NTOK


def _write_retry(path: str, data: str, attempts: int = 60, sleep: float = 2.0):
    """Write `data` to `path`, retrying on EDQUOT (Errno 122).

    The shared /projects/besp allocation flaps at its quota second-to-second, so
    new-file block allocation intermittently fails; retrying opens a window."""
    last = None
    for _ in range(attempts):
        try:
            with open(path, "w") as fh:
                fh.write(data)
            return
        except OSError as e:  # noqa: PERF203
            if e.errno != 122:
                raise
            last = e
            time.sleep(sleep)
    raise last


def _jsonable(o):
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    return o


def build_seed(feats, ds: str) -> tuple[str, int]:
    """The single <=77-token hierarchical caption that is the ACTUAL training
    text (UniMTS pool seed). Uses the CLIP tokenizer as the budget so
    render_caption_77 can gracefully drop low-priority clauses. Guards <=77."""
    ntok, tname = _ntok_fn()
    seed = caption.render_caption_77(feats, ntok=ntok, limit=CLIP_LIMIT)
    n = int(ntok(seed))
    if n > CLIP_LIMIT:
        raise AssertionError(
            f"[{ds}] seed caption is {n} > {CLIP_LIMIT} CLIP tokens ({tname}): "
            f"{seed!r}")
    return seed, n


def build_facts(feats, ds: str) -> list[dict]:
    """Atomic per-fact lines (render_pool) — DEBUG / LLM-rephrase input only, NOT
    the training pool. Each is still guarded <=77 tokens."""
    ntok, tname = _ntok_fn()
    entries = caption.render_pool(feats)
    for e in entries:
        e["n_tok"] = int(ntok(e["text"]))
    over = [e for e in entries if e["n_tok"] > CLIP_LIMIT]
    if over:
        raise AssertionError(
            f"[{ds}] {len(over)} fact line(s) > {CLIP_LIMIT} tokens ({tname})")
    return entries


def facts_body(entries: list[dict]) -> str:
    return "\n".join(f"{e['text']}  # {e['layer']}" for e in entries) + "\n"


def seed_readable(seed: str, n_tok: int, ds: str, meta, feats,
                  facts: list[dict]) -> str:
    """Human-readable v2 view: the single training caption + its token count and
    the grounded facts it was distilled from (for review / provenance)."""
    head = (f"# {ds}  |  label={meta.label}  |  fs={feats.fs:.0f} Hz  |  "
            f"duration={feats.duration_s:.1f} s  |  joints={len(feats.joints)}")
    out = [head, "",
           "----- v2 TRAINING CAPTION (single, <=77 CLIP tokens, whole L0-L4 "
           "hierarchy in one line; LLM will later rephrase it into a pool) -----",
           f"[{n_tok} tokens]  {seed}",
           "",
           "----- Grounded facts it is distilled from (per layer, debug) -----"]
    for L in ("L0", "L1", "L2", "L3", "L4"):
        rows = [e for e in facts if e["layer"] == L]
        for e in rows:
            out.append(f"  {L}: {e['text']}")
    return "\n".join(out) + "\n"


def run_one(ds: str) -> dict:
    pp, seg, meta = clips.representative(ds)
    feats = caption.compute_features(pp, meta, seg, with_l3=True)
    cap = caption.render_caption(feats)
    seed, seed_tok = build_seed(feats, ds)
    facts = build_facts(feats, ds)
    pool_full = seed_readable(seed, seed_tok, ds, meta, feats, facts)

    lines = [
        f"# {ds}  |  label={meta.label}  |  fs={feats.fs:.0f} Hz  |  "
        f"duration={feats.duration_s:.1f} s  |  joints={len(feats.joints)}",
        "",
        "----- Layered caption -----",
        f"L0  (semantic)  : {cap['L0']}",
        f"L1a (placement) : {cap['L1a']}",
        f"L2  (kinematics): {cap['L2']}",
        f"L3  (signal)    : {cap['L3']}",
        f"L4  (relative)  : {cap['L4']}",
        "",
        f"FULL: {cap['full']}",
        "",
        "----- Per-limb angular-speed (deg/s RMS, exact from D) -----",
    ]
    for g, v in feats.comparisons["ranking"]:
        rr = feats.region_rhythm.get(g, {})
        fz = rr.get("freq_hz")
        rtxt = (f"  rhythm {fz:.2f}Hz(conc {rr.get('concentration',0):.2f})"
                if fz is not None else "  rhythm --")
        lines.append(f"  {g:10s}: speed {v:6.1f} deg/s | ROM "
                     f"{feats.region_rom.get(g, float('nan')):6.1f} deg |{rtxt}")
    lc = feats.comparisons.get("leg_coordination", {})
    ac = feats.comparisons.get("arm_coordination", {})
    lines += [
        "",
        "----- Trunk posture (from D, yaw-invariant) -----",
        f"  tilt from vertical: mean={feats.trunk_posture.get('mean', float('nan')):.1f} deg "
        f"std={feats.trunk_posture.get('std', float('nan')):.1f} "
        f"p95={feats.trunk_posture.get('p95', float('nan')):.1f}",
        "",
        "----- Relative comparisons (dimensionless / relational) -----",
        f"  lower vs upper : ratio={feats.comparisons['lower_vs_upper']['ratio']:.2f}",
        f"  arm  L/R       : SI={feats.comparisons['arm_symmetry']['si']:+.2f} "
        f"({feats.comparisons['arm_symmetry']['word']})",
        f"  leg  L/R       : SI={feats.comparisons['leg_symmetry']['si']:+.2f} "
        f"({feats.comparisons['leg_symmetry']['word']})",
        f"  leg  coord     : {lc.get('word','n/a')} "
        f"(corr0={lc.get('corr0')}, corr_half={lc.get('corr_half')}, pair={lc.get('pair')})",
        f"  arm  coord     : {ac.get('word','n/a')} "
        f"(corr0={ac.get('corr0')}, corr_half={ac.get('corr_half')}, pair={ac.get('pair')})",
        "",
        "----- L3 per-IMU signal statistics (clean reference signal) -----",
    ]
    for imu, s in feats.l3.items():
        dh = s.get("acc_dom_hz")
        dh_txt = f"{dh:.2f}Hz(c{s.get('acc_dom_conc', 0):.2f})" if dh is not None else "--"
        lines.append(
            f"  {imu:6s}[{s.get('part', ''):16s}]: ENMO {s['enmo_g']:.3f} g | "
            f"|acc| {s['acc_mag_mean']:5.2f} accStd {s['acc_std']:4.2f} | "
            f"jerk {s['jerk_rms']:6.1f} | |gyro| {s['gyro_mag_mean']:5.1f}"
            f"\u00b1{s['gyro_mag_std']:4.1f} deg/s | accFreq {dh_txt}")
    txt = "\n".join(lines) + "\n"

    os.makedirs(OUT_DIR, exist_ok=True)
    _write_retry(os.path.join(OUT_DIR, f"caption_{ds}.txt"), txt)
    os.makedirs(POOL_DIR, exist_ok=True)
    # TRAINING pool = the single <=77-token seed caption (one line). UniMTS
    # random.choice() will later pick among this seed + its LLM paraphrases.
    _write_retry(os.path.join(POOL_DIR, f"pool_{ds}.txt"), seed + "\n")
    # atomic grounded facts (debug / LLM-rephrase input) — NOT training text.
    _write_retry(os.path.join(POOL_DIR, f"facts_{ds}.txt"), facts_body(facts))
    # human-readable v2 view; renamed so v1 rich caption_<ds>.txt is untouched.
    _write_retry(os.path.join(OUT_DIR, f"caption_{ds}_v2.txt"), pool_full)

    _, tname = _ntok_fn()
    print(f"[seed:{ds}] training caption = {seed_tok} CLIP tokens "
          f"(<= {CLIP_LIMIT}) [{tname}] -> {POOL_DIR}/pool_{ds}.txt")

    payload = {
        "dataset": ds, "label": meta.label, "fs": feats.fs,
        "duration_s": feats.duration_s, "joints": feats.joints,
        "caption": cap,
        "training_caption": seed, "training_caption_tok": seed_tok,
        "facts": facts, "tokenizer": tname,
        "joint_activity": feats.joint_activity,
        "limb_activity": feats.limb_activity,
        "joint_rom": feats.joint_rom, "region_rom": feats.region_rom,
        "region_rhythm": feats.region_rhythm, "trunk_posture": feats.trunk_posture,
        "l3": feats.l3,
        "upper": feats.upper, "lower": feats.lower, "trunk": feats.trunk,
        "sites": feats.sites, "comparisons": feats.comparisons,
    }
    _write_retry(os.path.join(OUT_DIR, f"caption_{ds}.json"),
                 json.dumps(_jsonable(payload), indent=2))

    print(txt)
    return payload


def main():
    for ds in DATASETS:
        run_one(ds)
    print(f"\n[done] captions written to {OUT_DIR}")


if __name__ == "__main__":
    main()
