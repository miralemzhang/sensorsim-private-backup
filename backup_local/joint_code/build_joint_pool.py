"""Build PPDA+HML joint-pool METADATA (no per-stream files).

IMU stays in the original sim/ directories. CLIPDataset (joint_code/data.py)
resolves npy/text via sources.json + OFFSET.

  PPDA old idx -> new = old
  HML  old idx -> new = old + OFFSET (252990)

Usage:
  python build_joint_pool.py
"""
from __future__ import annotations

import json
from pathlib import Path

PPDA_DIR = Path("/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2")
HML_DIR = Path("/work/nvme/besp/miralemzhang/hml3d_data_hml22")
OUT_DIR = Path("/work/nvme/besp/miralemzhang/joint_pool_22lk")
CACHE_PPDA = OUT_DIR / "ppda_label_texts_cache.json"
OFFSET = 252990
DRAWS = 30
EXPECT = {
    "ppda": {"train": 202380, "val": 25290, "test": 25320},
    "hml": {"train": 701190, "val": 43800, "test": 131520},
}


def _hml_lines(cid: str, bodies: dict, cache: dict) -> list[str]:
    r = bodies[cid]
    fts = [t.split("#")[0].strip() for t in (r.get("free_texts") or []) if t]
    fts = [t for t in fts if t][:3]
    para = [p.strip() for p in (cache.get(cid) or []) if p and p.strip()]
    return (fts or ["a person moving"]) + para


def main() -> None:
    print("[1] load PPDA/HML metadata", flush=True)
    ppda_man = json.loads((PPDA_DIR / "manifest.json").read_text())
    assert int(ppda_man["num_streams"]) == OFFSET, ppda_man["num_streams"]
    ppda_sp = json.loads((PPDA_DIR / "splits_clip.json").read_text())
    hml_sp = json.loads((HML_DIR / "splits_clip.json").read_text())
    bodies = json.loads((HML_DIR / "bodies_all.json").read_text())
    hml_cache = json.loads((HML_DIR / "textaug_cache.json").read_text())
    ppda_texts = json.loads(CACHE_PPDA.read_text())

    labels_in_data = {s["activity_name"] for s in ppda_man["streams"]}
    missing = sorted(labels_in_data - set(ppda_texts))
    if missing:
        raise SystemExit(f"PPDA labels missing from cache: {missing}")
    for lab, lines in ppda_texts.items():
        if len(lines) != 6:
            raise SystemExit(f"{lab} has {len(lines)} lines")

    for src, sp in (("ppda", ppda_sp), ("hml", hml_sp)):
        for k in ("train", "val", "test"):
            if len(sp[k]) != EXPECT[src][k]:
                raise SystemExit(f"{src} {k} {len(sp[k])} != {EXPECT[src][k]}")
            if len(sp[k]) != len(set(sp[k])):
                raise SystemExit(f"{src} {k} has duplicates")

    print("[2] write ppda_meta + hml clip texts", flush=True)
    ppda_meta = {}
    mmfit_n = 0
    for s in ppda_man["streams"]:
        i = int(s["idx"])
        ppda_meta[str(i)] = {
            "dataset": s.get("dataset"),
            "activity_name": s["activity_name"],
            "clip_id": s["clip_id"],
        }
        if s.get("dataset") == "mmfit":
            mmfit_n += 1

    ci2cid = {str(int(r["clip_index"])): cid for cid, r in bodies.items()}
    hml_texts = {}
    hml_nlines = {}
    for cid in bodies:
        lines = _hml_lines(cid, bodies, hml_cache)
        if not (1 <= len(lines) <= 6):
            raise SystemExit(f"HML {cid} n_lines={len(lines)}")
        hml_texts[cid] = lines
        hml_nlines[len(lines)] = hml_nlines.get(len(lines), 0) + 1

    splits = {}
    for k in ("train", "val", "test"):
        hml_new = [int(i) + OFFSET for i in hml_sp[k]]
        splits[k] = sorted(list(ppda_sp[k]) + hml_new)

    all_idx = splits["train"] + splits["val"] + splits["test"]
    assert len(all_idx) == len(set(all_idx)), "split overlap"
    assert len(all_idx) == 1_129_500, len(all_idx)
    for k in ("train", "val", "test"):
        exp = EXPECT["ppda"][k] + EXPECT["hml"][k]
        assert len(splits[k]) == exp, (k, len(splits[k]), exp)

    # HML every split idx has a clip_index in bodies
    for k in ("train", "val", "test"):
        for old in hml_sp[k][:5] + hml_sp[k][-5:]:
            ci = int(old) // DRAWS
            if str(ci) not in ci2cid:
                raise SystemExit(f"HML idx {old} clip_index {ci} missing from bodies_all")

    # npy spot-check (not 1.13M exists() calls)
    for old in (0, OFFSET - 1, ppda_sp["train"][0], ppda_sp["val"][0], ppda_sp["test"][0]):
        p = PPDA_DIR / "sim" / f"{old}.npy"
        if not p.is_file():
            raise SystemExit(f"missing PPDA npy {p}")
    for old in (hml_sp["train"][0], hml_sp["val"][0], hml_sp["test"][0]):
        p = HML_DIR / "sim" / f"{old}.npy"
        if not p.is_file():
            raise SystemExit(f"missing HML npy {p}")

    # smoke split: 1 PPDA train clip (30) + 1 HML train clip + 1 HML test clip
    p0 = ppda_sp["train"][0]
    pcid = ppda_meta[str(p0)]["clip_id"]
    ppda_clip = sorted(int(i) for i, m in ppda_meta.items() if m["clip_id"] == pcid)
    assert len(ppda_clip) == DRAWS, (pcid, len(ppda_clip))

    def hml_block(idxs):
        x = int(idxs[0])
        ci = x // DRAWS
        block = [i for i in idxs if int(i) // DRAWS == ci]
        assert block == list(range(ci * DRAWS, ci * DRAWS + DRAWS))
        return block

    smoke = {
        "train": sorted(ppda_clip + [i + OFFSET for i in hml_block(hml_sp["train"])]),
        "val": [],
        "test": sorted(i + OFFSET for i in hml_block(hml_sp["test"])),
    }

    sources = {
        "offset_hml": OFFSET,
        "draws": DRAWS,
        "ppda_sim": str(PPDA_DIR / "sim"),
        "hml_sim": str(HML_DIR / "sim"),
        "ppda_meta": str(OUT_DIR / "ppda_meta.json"),
        "ppda_texts": str(CACHE_PPDA),
        "hml_texts": str(OUT_DIR / "hml_clip_texts.json"),
        "hml_ci2cid": str(OUT_DIR / "hml_ci2cid.json"),
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "sources.json").write_text(json.dumps(sources, indent=2) + "\n")
    (OUT_DIR / "ppda_meta.json").write_text(json.dumps(ppda_meta))
    (OUT_DIR / "hml_clip_texts.json").write_text(json.dumps(hml_texts, ensure_ascii=True))
    (OUT_DIR / "hml_ci2cid.json").write_text(json.dumps(ci2cid))
    (OUT_DIR / "splits_clip.json").write_text(json.dumps({
        "level": "clip",
        "source": "ppda_8_1_1 + humanml3d_official",
        "offset_hml": OFFSET,
        "counts": {k: len(v) for k, v in splits.items()},
        "train": splits["train"], "val": splits["val"], "test": splits["test"],
    }))
    (OUT_DIR / "splits_clip_smoke.json").write_text(json.dumps({
        "level": "clip", "smoke": True, "offset_hml": OFFSET,
        "counts": {k: len(v) for k, v in smoke.items()},
        "train": smoke["train"], "val": smoke["val"], "test": smoke["test"],
    }))

    print("[done] metadata joint pool", flush=True)
    print(f"  train/val/test = {len(splits['train'])}/{len(splits['val'])}/{len(splits['test'])}",
          flush=True)
    print(f"  mmfit streams={mmfit_n}  HML linecount dist={hml_nlines}", flush=True)
    print(f"  smoke train={len(smoke['train'])} test={len(smoke['test'])}", flush=True)


if __name__ == "__main__":
    main()
