"""Ad-hoc: re-run rephrase on a few real seeds with the CURRENT prompt and print
seed + paraphrases + CLIP-token counts, to eyeball whether the new hierarchy
prompt keeps the coarse-to-fine order. Run as a module from the repo root:
    python -m engines.wimusim.ppda._test_rephrase
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

# rephrase path never touches pytorch3d; stub it so build_trainset imports
# cleanly in the (uni-sig) env used for LLM calls.
if "pytorch3d" not in sys.modules:
    _p3d = types.ModuleType("pytorch3d")
    _tr = types.ModuleType("pytorch3d.transforms")
    _rc = types.ModuleType("pytorch3d.transforms.rotation_conversions")
    _tr.rotation_conversions = _rc
    _p3d.transforms = _tr
    sys.modules["pytorch3d"] = _p3d
    sys.modules["pytorch3d.transforms"] = _tr
    sys.modules["pytorch3d.transforms.rotation_conversions"] = _rc

from engines.wimusim.ppda import build_trainset as B


def _ntok_fn():
    try:
        from transformers import CLIPTokenizerFast
        tk = CLIPTokenizerFast.from_pretrained("openai/clip-vit-base-patch32")
        return lambda s: len(tk(s)["input_ids"])
    except Exception as e:  # noqa: BLE001
        print("tokenizer fallback:", e)
        return lambda s: int(len(s.split()) * 1.35) + 2


def main() -> None:
    cache_path = Path("/projects/besp/miralemzhang/UniMTS_12lk/"
                      "ppdaplus_12lk_v2/rephrase_cache.json")
    old = json.loads(cache_path.read_text())
    keys = list(old.keys())

    # pick a few structurally different seeds
    want_prefix = ["A person is walking", "A person is running",
                   "A person is jumping", "A person is sitting",
                   "A person is standing"]
    seeds = []
    for p in want_prefix:
        for k in keys:
            if k.startswith(p):
                seeds.append(k)
                break
    if len(seeds) < 4:  # top up with whatever is there
        for k in keys:
            if k not in seeds:
                seeds.append(k)
            if len(seeds) >= 5:
                break
    seeds = seeds[:5]

    f = _ntok_fn()
    import asyncio
    fresh = asyncio.run(B.rephrase_all(seeds, {}))  # empty cache -> re-generate

    for s in seeds:
        print("=" * 100)
        print(f"[SEED  t={f(s):>2}] {s}")
        for i, r in enumerate(fresh.get(s, []), 1):
            flag = "OK" if f(r) <= 77 else "**OVER77**"
            print(f"[REPH{i} t={f(r):>2} {flag}] {r}")

    out_p = Path("/projects/besp/miralemzhang/UniMTS_12lk/"
                 "rephrase_cache_newprompt_demo.json")
    out_p.write_text(json.dumps({s: fresh.get(s, []) for s in seeds},
                                ensure_ascii=True, indent=1))
    print("\nsaved ->", out_p)


if __name__ == "__main__":
    main()
