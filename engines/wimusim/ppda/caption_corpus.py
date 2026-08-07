"""S-cap -- generate one <=77-token hierarchical caption per PPDAplus clip.

Uses :mod:`ppda.corpus_map` to resolve every clip to a grounded D window, then
:func:`caption.render_caption_77` (the UniMTS training seed). Features are cached
per unique ``(member, start, end)`` window so the ~3.3k clips collapse to a few
hundred forward passes (L3). Background/Null clips get a generic fallback line.

Output: ``PPDAplus/captions_v1.json`` = { clip_id: {caption, n_tokens, member,
start, end, dataset, scenario, split, activity_id, activity_name,
is_background, proxy} }.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from . import caption, corpus_map
from .caption_demo import _ntok_fn
from .clips import ClipMeta
from .index import Segment, parse_realworld_name, _REALDISP_ID_TO_NAME
from .loader import load, DEFAULT_ZIP

CLIP_LIMIT = 77
FALLBACK = "A person stands still or transitions between activities."
DEFAULT_OUT = Path(DEFAULT_ZIP).resolve().parents[1] / "PPDAplus" / "captions_v1.json"


def _label_for(cm) -> str:
    if cm.dataset == "realworld":
        return parse_realworld_name(cm.member)[1]
    return _REALDISP_ID_TO_NAME.get(cm.activity_id, f"activity_{cm.activity_id}")


def build_captions(datasets=None, with_l3: bool = True, limit: int = CLIP_LIMIT,
                   max_clips: int | None = None, progress_every: int = 200) -> dict:
    cmap = corpus_map.build_map()
    items = [(cid, cm) for cid, cm in cmap.items()
             if datasets is None or cm.dataset in datasets]
    # process member-major so each pkl is loaded once and freed after
    items.sort(key=lambda kv: (kv[1].member or "", kv[1].start))
    if max_clips:
        items = items[:max_clips]

    ntok, tname = _ntok_fn()
    print(f"[caption_corpus] {len(items)} clips | tokenizer={tname} | L3={with_l3}")

    out: dict[str, dict] = {}
    win_cache: dict[tuple, tuple[str, int]] = {}
    cur_member = None
    pp = None
    t0 = time.time()
    for i, (clip_id, cm) in enumerate(items):
        if cm.member is None:
            cap, nt = FALLBACK, int(ntok(FALLBACK))
        else:
            if cm.member != cur_member:
                pp = load(cm.member)
                cur_member = cm.member
            key = (cm.member, cm.start, cm.end)
            hit = win_cache.get(key)
            if hit is None:
                sr = float(pp.sample_rate)
                label = _label_for(cm)
                seg = Segment(cm.dataset, cm.member, clip_id, cm.activity_id,
                              label, cm.start, cm.end, sr)
                meta = ClipMeta(cm.dataset, cm.member, clip_id, cm.activity_id,
                                label, sr, seg.duration_s, seg.n_frames)
                f = caption.compute_features(pp, meta, seg, with_l3=with_l3)
                cap = caption.render_caption_77(f, ntok=ntok, limit=limit)
                nt = int(ntok(cap))
                win_cache[key] = (cap, nt)
            else:
                cap, nt = hit
        out[clip_id] = {
            "caption": cap, "n_tokens": nt, "member": cm.member,
            "start": cm.start, "end": cm.end, "dataset": cm.dataset,
            "scenario": cm.scenario, "split": cm.split,
            "activity_id": cm.activity_id, "activity_name": cm.activity_name,
            "is_background": cm.is_background, "proxy": cm.proxy,
        }
        if (i + 1) % progress_every == 0:
            dt = time.time() - t0
            print(f"  {i+1}/{len(items)}  ({dt:.0f}s, "
                  f"{len(win_cache)} unique windows)")
    print(f"[caption_corpus] done in {time.time()-t0:.0f}s, "
          f"{len(win_cache)} unique windows computed")
    return out


def _report(out: dict) -> None:
    toks = [v["n_tokens"] for v in out.values()]
    over = sum(1 for t in toks if t > CLIP_LIMIT)
    bg = sum(1 for v in out.values() if v["is_background"])
    proxy = sum(1 for v in out.values() if v["proxy"])
    uniq = len({v["caption"] for v in out.values()})
    by_ds = Counter(v["dataset"] for v in out.values())
    print("\n=== caption corpus report ===")
    print(f"  clips: {len(out)}  by dataset: {dict(by_ds)}")
    print(f"  tokens: min={min(toks)} max={max(toks)} mean={sum(toks)/len(toks):.1f}"
          f"  over-limit(>{CLIP_LIMIT}): {over}")
    print(f"  background(fallback): {bg}   proxy-D: {proxy}")
    print(f"  distinct caption strings: {uniq}")
    # a few samples
    seen = set()
    for cid, v in out.items():
        k = (v["dataset"], v["activity_name"], v["is_background"])
        if k in seen or v["is_background"]:
            continue
        seen.add(k)
        print(f"  [{v['dataset']}/{v['activity_name']}] ({v['n_tokens']}tok"
              f"{' ,proxy' if v['proxy'] else ''}) {v['caption']}")
        if len(seen) >= 8:
            break


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets", nargs="+", default=None,
                    help="subset, e.g. realworld realdisp")
    ap.add_argument("--no-l3", action="store_true")
    ap.add_argument("--max-clips", type=int, default=None)
    ap.add_argument("--out", type=str, default=str(DEFAULT_OUT))
    ap.add_argument("--dry", action="store_true", help="don't write json")
    args = ap.parse_args()

    out = build_captions(datasets=args.datasets, with_l3=not args.no_l3,
                         max_clips=args.max_clips)
    _report(out)
    if not args.dry:
        Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
        print(f"\nwrote {len(out)} captions -> {args.out}")
