"""S2(22lk) -- build the 22-link (SMPL) training set FRESH from preprocessed D.

For every 20 Hz, 200-frame :class:`preprocess.DClip`:

  1. caption  -- ``compute_features`` (fs=20) + ``render_caption_77`` -> one
     <=77-token hierarchical seed caption, then LLM rephrase (SensorSim agent's
     Claude) into 3 paraphrases. Rephrases are cached by exact seed string
     (byte-identical captions reuse one LLM call) and persisted (resumable).
  2. IMU      -- ``param_bank.draws_for_clip`` draws ``draws`` B/P/H/E sets and
     ``WIMUSimPPDA22Engine.generate`` renders each into a (200,22,6) 22-link tensor
     (IMU->joint via generator ``joint_imu_pairs`` -> ``parts_22lk.JOINT_INDEX``).

Output ``<out>/{sim/{k}.npy, aug_texts/{k}.txt, manifest.json}`` -- the same
layout ``pretrain.py`` / ``data.py`` consume. Each aug_texts file holds the seed
+ its 3 paraphrases (UniMTS samples one line per epoch).

The caption + generate paths reuse the UNCHANGED ``caption``/``generator`` code by
wrapping the 20 Hz window in a proxy ``PPDAParams`` (D swapped, B/P/H from the
real pkl).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

import numpy as np

import os as _os
# 22-link build uses the 22-segment LLM bank (latest_unified22.json). Set the
# bank name BEFORE importing param_bank consumers so draws pull 22lk overrides.
_os.environ.setdefault("PPDA_BANK_NAME", "unified22")

from . import param_bank, preprocess
from . import caption_22lk as caption
from . import parts_22lk as parts
from .clips import ClipMeta
from .index import Segment
from .loader import PPDAParams
from dataset_configs.realdisp import consts_22lk as _sk22

WIN = preprocess.WIN
FS = preprocess.FS_TARGET
CLIP_LIMIT = 77
N_LINKS = 22

DEFAULT_OUT = Path("/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2")
REPHRASE_N = 3


# ---------------------------------------------------------------------------
# proxy PPDAParams so the unchanged caption / generator run on the 20 Hz window
# ---------------------------------------------------------------------------
class _ProxyD:
    def __init__(self, orient: dict[str, np.ndarray], trans: np.ndarray | None):
        import torch
        self.orientation = {j: torch.from_numpy(np.ascontiguousarray(q)).float()
                            for j, q in orient.items()}
        tr = trans if trans is not None else np.zeros((WIN, 3), dtype=np.float64)
        self.translation = {"XYZ": torch.from_numpy(np.ascontiguousarray(tr)).float()}
        self.sample_rate = FS
        self.n_samples = WIN
        self.data_type = "tensor"


def _remap_orient_22(orient: dict) -> dict:
    """Relabel a 19-link-named orientation dict onto 22-link SMPL node names
    (drops NOSE / any key not in REMAP_19_TO_22). Done ONCE here so BOTH the
    caption and the generator see one consistent 22lk namespace; the generator
    then identity-fills the 3 filler nodes (SPINE2/L_FOOT/R_FOOT) + realdisp's
    unobserved nodes."""
    out = {}
    for k, v in orient.items():
        nk = _sk22.REMAP_19_TO_22.get(k)
        if nk is not None:
            out[nk] = v
    return out


def _proxy_pp(pp: PPDAParams, dclip: preprocess.DClip) -> PPDAParams:
    return PPDAParams(dataset=pp.dataset, member=pp.member,
                      D=_ProxyD(_remap_orient_22(dclip.orient), dclip.translation),
                      B=pp.B, P=pp.P, H=pp.H, target=None)


def _seg(dclip: preprocess.DClip) -> Segment:
    return Segment(dataset=dclip.dataset, member=dclip.member, clip_id=dclip.clip_id,
                   activity_id=dclip.activity_id, label=dclip.label,
                   start=0, end=WIN, sample_rate=FS)


def _meta(dclip: preprocess.DClip) -> ClipMeta:
    return ClipMeta(dataset=dclip.dataset, member=dclip.member, clip_id=dclip.clip_id,
                    activity_id=dclip.activity_id, label=dclip.label,
                    sample_rate=FS, duration_s=WIN / FS, n_frames=WIN)


# ---------------------------------------------------------------------------
# IMU -> 22-link (SMPL)
# ---------------------------------------------------------------------------
def _to_22lk(res) -> tuple[np.ndarray, list[int]]:
    """(200,22,6) float32 from a generate() result: each IMU's acc(0:3)+gyro(3:6)
    placed at its joint's 22-link SMPL index (``parts_22lk.JOINT_INDEX``). All 22
    rendered sensors map into a node; the ``idx is None`` guard is a safety net."""
    sig = res.signals
    out = np.zeros((WIN, N_LINKS, 6), dtype=np.float32)
    active: list[int] = []
    for joint, imu in res.metadata["joint_imu_pairs"]:
        idx = parts.JOINT_INDEX.get(joint)
        if idx is None:
            continue
        acc = np.stack([sig[f"{imu}_acc_{a}"] for a in "xyz"], axis=1)
        gyro = np.stack([sig[f"{imu}_gyro_{a}"] for a in "xyz"], axis=1)
        out[:, idx, 0:3] = acc[:WIN]
        out[:, idx, 3:6] = gyro[:WIN]
        active.append(idx)
    return out, sorted(active)


# ---------------------------------------------------------------------------
# caption
# ---------------------------------------------------------------------------
def _ntok():
    try:
        from .caption_demo import _ntok_fn
        return _ntok_fn()[0]
    except Exception:
        return lambda s: len(s.split())


def caption_for(pp: PPDAParams, dclip: preprocess.DClip, ntok, with_l3=True) -> str:
    proxy = _proxy_pp(pp, dclip)
    feats = caption.compute_features(proxy, _meta(dclip), _seg(dclip), with_l3=with_l3)
    return caption.render_caption_77(feats, ntok=ntok, limit=CLIP_LIMIT)


# ---------------------------------------------------------------------------
# LLM rephrase (SensorSim agent provider) with on-disk cache
# ---------------------------------------------------------------------------
_REPHRASE_SYS = (
    "You rewrite descriptions of human activity captured by wearable IMUs. "
    "Every description follows a fixed coarse-to-fine structure, from most "
    "general to most specific, written as a few short sentences (roughly one "
    "idea per sentence):\n"
    "  1. the activity;\n"
    "  2. where the sensors are worn on the body;\n"
    "  3. QUALITATIVE comparisons of how body regions move relative to each "
    "other (which region moves more, rhythm, left/right coordination, trunk "
    "posture);\n"
    "  4. a few CONCRETE numeric anchors (angular speed in deg/s, the ratio, "
    "rhythm in Hz, range of motion in degrees);\n"
    "  5. which single sensor reads strongest.\n"
    "When you rewrite, PRESERVE this general-to-specific order AND this layered, "
    "multi-sentence style: keep it as a few short sentences (do NOT collapse "
    "everything into one long run-on sentence). Keep EVERY fact, number and "
    "unit exactly as given; never add, drop, merge away, or alter any fact. "
    "Be terse: no filler openers like 'is occurring' or 'is performed', prefer "
    "abbreviations like 'deg/s'. Always keep the literal activity word from the "
    "original (e.g. 'walking', 'running', 'sitting', 'standing') near the start. "
    "Keep it SHORT, no longer than the original and never more than 45 words "
    "total (it must stay well under 77 CLIP tokens)."
)


def _rephrase_prompt(seed: str, n: int) -> str:
    return (f"Description: {seed}\n\nWrite {n} distinct paraphrases. Vary the "
            f"vocabulary and phrasing, but keep the SAME facts, the SAME "
            f"general-to-specific ordering, and a similar short multi-sentence "
            f"layout. Output exactly {n} paraphrases, one paraphrase per line "
            f"(each paraphrase may contain a few sentences but MUST stay on a "
            f"single line), plain text, no numbering, no bullets.")


def _load_env(path: Path) -> None:
    """Populate os.environ from a .env file (python-dotenv-free)."""
    try:
        from dotenv import load_dotenv
        load_dotenv(str(path))
        return
    except Exception:
        pass
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


async def _rephrase_one(provider, model, seed: str, n: int) -> list[str]:
    resp = await provider.chat_with_retry(
        messages=[{"role": "system", "content": _REPHRASE_SYS},
                  {"role": "user", "content": _rephrase_prompt(seed, n)}],
        model=model, max_tokens=400, temperature=0.9)
    lines = [l.strip().lstrip("-*0123456789. ").strip()
             for l in (resp.content or "").splitlines() if l.strip()]
    return lines[:n]


async def rephrase_all(seeds: list[str], cache: dict[str, list[str]],
                       concurrency: int = 8) -> dict[str, list[str]]:
    todo = [s for s in dict.fromkeys(seeds) if s not in cache]
    if not todo:
        return cache
    import sys
    REPO = Path(__file__).resolve().parents[3]
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    _load_env(REPO / ".env")
    from agents.simulator.config import load_deps
    deps, _cfg = load_deps(config_path=REPO / "config.yaml")
    model = deps.model_for("narrator")
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def _work(seed):
        nonlocal done
        async with sem:
            try:
                out = await _rephrase_one(deps.provider, model, seed, REPHRASE_N)
            except Exception as exc:  # noqa: BLE001 - degrade to seed-only
                out = []
                print(f"  rephrase failed ({exc}) for: {seed[:60]}...", flush=True)
            cache[seed] = out
            done += 1
            if done % 50 == 0:
                print(f"  rephrased {done}/{len(todo)} unique captions", flush=True)

    print(f"[rephrase] {len(todo)} unique captions via {model} "
          f"(conc={concurrency})", flush=True)
    await asyncio.gather(*[_work(s) for s in todo])
    return cache


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def build(out_dir: Path, draws: int, datasets, members_limit=None, max_clips=None,
          bg_ratio=0.15, with_l3=True, do_rephrase=True, seed=0) -> dict:
    out_dir = Path(out_dir)
    sim_dir = out_dir / "sim"
    txt_dir = out_dir / "aug_texts"
    sim_dir.mkdir(parents=True, exist_ok=True)
    txt_dir.mkdir(parents=True, exist_ok=True)
    cache_path = out_dir / "rephrase_cache.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}

    from .generator_22lk import WIMUSimPPDA22Engine
    eng = WIMUSimPPDA22Engine(device="cpu")
    ntok = _ntok()

    print("[plan] bg subsample ...", flush=True)
    bg_keep, bg_stats = preprocess.plan_bg_subsample(
        datasets, bg_ratio=bg_ratio, seed=seed, members_limit=members_limit)
    print(f"[plan] {bg_stats}", flush=True)

    # ---- pass 1: caption every clip (collect DClip refs + seeds) ----
    clips: list[tuple] = []           # (pp, dclip, seed_caption)
    seeds: list[str] = []
    t0 = time.time()
    for pp, dclips in preprocess.iter_clips(datasets, bg_keep_keys=bg_keep,
                                            members_limit=members_limit):
        for dc in dclips:
            cap = caption_for(pp, dc, ntok, with_l3=with_l3)
            clips.append((pp, dc, cap))
            seeds.append(cap)
            if max_clips and len(clips) >= max_clips:
                break
        if max_clips and len(clips) >= max_clips:
            break
    print(f"[cap] {len(clips)} clips captioned in {time.time()-t0:.0f}s "
          f"({len(set(seeds))} unique captions)", flush=True)

    # ---- pass 2: rephrase unique seeds ----
    if do_rephrase:
        cache = asyncio.run(rephrase_all(seeds, cache))
        cache_path.write_text(json.dumps(cache, indent=1), encoding="utf-8")

    # ---- pass 3: generate IMU + write sim/aug_texts (resumable) ----
    # A stream is already done iff its .npy exists at full size AND its .txt
    # exists; such (clip, draw) pairs are skipped so an interrupted build (e.g.
    # login-node reaper) can be re-run and only fills the gaps. Stream index ``k``
    # is deterministic across runs (same clip order, same 30 draws).
    _NPY_BYTES = WIN * N_LINKS * 6 * 4 + 128
    manifest: list[dict] = []
    k = 0
    n_gen = 0
    t0 = time.time()
    for pp, dc, cap in clips:
        seg = _seg(dc)
        params = param_bank.draws_for_clip(dc.dataset, dc.clip_id, n=draws, seed=seed)
        texts = [cap] + [t for t in cache.get(cap, []) if t]
        proxy = None
        for pi, prm in enumerate(params):
            npy_p = sim_dir / f"{k}.npy"
            txt_p = txt_dir / f"{k}.txt"
            done = (npy_p.exists() and npy_p.stat().st_size >= _NPY_BYTES
                    and txt_p.exists())
            if done:
                active = None
            else:
                if proxy is None:
                    proxy = _proxy_pp(pp, dc)
                res = eng.generate(proxy, seg, seed=int(prm.get("random_seed") or pi),
                                   params=prm)
                arr, active = _to_22lk(res)
                np.save(npy_p, arr)
                txt_p.write_text("\n".join(texts) + "\n", encoding="utf-8")
                n_gen += 1
                if n_gen % 1500 == 0:
                    print(f"  generated {n_gen} new streams "
                          f"(k={k}, {time.time()-t0:.0f}s)", flush=True)
            manifest.append({
                "idx": k, "clip_id": dc.clip_id, "dataset": dc.dataset,
                "activity_id": dc.activity_id, "activity_name": dc.label,
                "is_background": dc.is_background, "param_index": pi,
                "active_joints": active, "n_frames": WIN, "n_texts": len(texts),
            })
            k += 1

    man = {"num_streams": k, "num_clips": len(clips), "draws": draws,
           "datasets": list(datasets), "bg": bg_stats, "padding_hint": WIN,
           "fs": FS, "streams": manifest}
    (out_dir / "manifest.json").write_text(json.dumps(man, indent=1), encoding="utf-8")
    print(f"[done] {k} streams from {len(clips)} clips -> {out_dir} "
          f"({time.time()-t0:.0f}s gen)", flush=True)
    return man


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--draws", type=int, default=5)
    ap.add_argument("--datasets", nargs="+", default=list(preprocess.DATASETS))
    ap.add_argument("--members-limit", type=int, default=None)
    ap.add_argument("--max-clips", type=int, default=None)
    ap.add_argument("--bg-ratio", type=float, default=0.15)
    ap.add_argument("--no-l3", action="store_true")
    ap.add_argument("--no-rephrase", action="store_true")
    args = ap.parse_args()

    build(Path(args.out), draws=args.draws, datasets=args.datasets,
          members_limit=args.members_limit, max_clips=args.max_clips,
          bg_ratio=args.bg_ratio, with_l3=not args.no_l3,
          do_rephrase=not args.no_rephrase)
