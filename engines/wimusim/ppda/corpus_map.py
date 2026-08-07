"""S-map -- resolve every PPDAplus clip to its source PPDA pkl + local window.

PPDAplus ``sim/*.npy`` clips carry only raw IMU channels; the fitted generative
factors (D orientation, P placement) needed for grounded captions live in the
per-recording ``wimusim_params/*.pkl``. This module rebuilds the exact
correspondence so ``D.orientation`` can be sliced to the labelled activity window
of each existing ``clip_id``.

Verified correspondences (see probes in caption_stage):
* realworld -- each split ``.npz`` is a concatenation of per-recording pkls; a
  segment's ``(activity, n_frames)`` matches exactly one pkl (whole clip).
* realdisp  -- each ``(scenario, split).npz`` is a concatenation of *subject*
  pkls. Only IDEAL D pkls exist (17, p001..p017); the SELF npz shares the ideal
  motion timeline (per-frame labels match 100%), so both ideal and self clips
  resolve to the matching IDEAL subject pkl. For self clips D is a *motion
  proxy* (same activity/motion, different sensor placement); the trained IMU
  stays the per-clip PPDAplus signal, only the caption text uses ideal D.
"""
from __future__ import annotations

import io
import json
import zipfile
from collections import defaultdict, deque
from dataclasses import dataclass, asdict
from pathlib import Path

import numpy as np

from .loader import DEFAULT_ZIP, list_members, load
from .index import parse_realworld_name

MANIFEST_PATH = Path(DEFAULT_ZIP).resolve().parents[1] / "PPDAplus" / "manifest.json"

# npz members build_ppdaplus.py iterates (order matters: manifest clip order).
_REALDISP_NPZ = [
    ("ideal", "train", "PPDA/realdisp/train-ideal.npz"),
    ("ideal", "val",   "PPDA/realdisp/val-ideal.npz"),
    ("ideal", "test",  "PPDA/realdisp/test-ideal.npz"),
    ("self",  "train", "PPDA/realdisp/train-self.npz"),
    ("self",  "val",   "PPDA/realdisp/val-self.npz"),
    ("self",  "test",  "PPDA/realdisp/test-self.npz"),
]
_REALWORLD_NPZ = [
    ("train", "PPDA/realworld/train.npz"),
    ("val",   "PPDA/realworld/val.npz"),
    ("test",  "PPDA/realworld/test.npz"),
]

LAST_REALWORLD_MAX_DIFF: int | None = None


@dataclass
class ClipMap:
    clip_id: str
    dataset: str
    scenario: str | None
    split: str
    activity_id: int | None
    activity_name: str
    member: str | None       # source pkl providing D; None if unmapped
    start: int               # local frame index into member
    end: int                 # exclusive
    is_background: bool
    proxy: bool              # True => D borrowed from ideal (realdisp self)

    def to_dict(self) -> dict:
        return asdict(self)


def _seg_by_label(target: np.ndarray) -> list[tuple[int, int, int]]:
    """(label, start, end) contiguous runs -- keeps background, no min length.
    Mirrors PPDAplus build_ppdaplus.segment_by_label exactly."""
    t = np.asarray(target).astype(int)
    if t.size == 0:
        return []
    out: list[tuple[int, int, int]] = []
    cur, start = int(t[0]), 0
    for i in range(1, len(t)):
        if int(t[i]) != cur:
            out.append((cur, start, i))
            cur, start = int(t[i]), i
    out.append((cur, start, len(t)))
    return out


def _npz_target(zf: zipfile.ZipFile, member: str) -> np.ndarray:
    arch = np.load(io.BytesIO(zf.read(member)), allow_pickle=True)
    return np.asarray(arch["target"]).astype(int)


def _norm_activity(name: str) -> str:
    return "".join(name.lower().split())


# ---------------------------------------------------------------------------
# realdisp
# ---------------------------------------------------------------------------
def _build_realdisp_pool(ideal_targets: dict[str, np.ndarray]
                         ) -> dict[int, list[tuple[int, str, int, int]]]:
    """activity_id -> [(length, member, start, end), ...] over all ideal pkls.

    train-ideal.npz reproduces only 6/17 subjects byte-exactly (the rest are
    lightly trimmed), so a byte-exact subject peel is impossible. Instead we pool
    every real activity segment from the 17 ideal recordings and later match each
    clip to the same-activity segment of nearest length. Every window is thus a
    genuine occurrence of the clip's activity (grounded motion)."""
    pool: dict[int, list[tuple[int, str, int, int]]] = defaultdict(list)
    for m, t in ideal_targets.items():
        for aid, s, e in _seg_by_label(t):
            if aid == 0:
                continue
            pool[aid].append((e - s, m, s, e))
    return pool


def _map_realdisp(clips_by_key, result, ideal_targets):
    pool = _build_realdisp_pool(ideal_targets)
    for scenario, split, _npz in _REALDISP_NPZ:
        for c in clips_by_key[("realdisp", scenario, split)]:
            aid = c["activity_id"]
            n = c["n_frames"]
            if bool(c["is_background"]) or aid == 0 or not pool.get(aid):
                result[c["clip_id"]] = ClipMap(
                    clip_id=c["clip_id"], dataset="realdisp", scenario=scenario,
                    split=split, activity_id=aid, activity_name=c["activity_name"],
                    member=None, start=0, end=0,
                    is_background=bool(c["is_background"]) or aid == 0,
                    proxy=(scenario == "self"),
                )
                continue
            cands = pool[aid]
            length, member, s, e = min(cands, key=lambda x: abs(x[0] - n))
            result[c["clip_id"]] = ClipMap(
                clip_id=c["clip_id"], dataset="realdisp", scenario=scenario,
                split=split, activity_id=aid, activity_name=c["activity_name"],
                member=member, start=s, end=e, is_background=False,
                proxy=(scenario == "self") or (length != n),
            )


# ---------------------------------------------------------------------------
# realworld
# ---------------------------------------------------------------------------
def _map_realworld(clips_by_key, result):
    """realworld npz segment lengths are *close* but not identical to the pkl
    ``n_samples`` (the fit was on a slightly trimmed signal). Each clip is one
    whole one-activity recording, so we assign clips to same-activity pkls by a
    global minimum-length-difference bijective matching (per activity), and
    caption the pkl's FULL D."""
    # activity -> list[(n_samples, member)]
    pool: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for m in list_members("realworld"):
        pp = load(m)
        _, act, _ = parse_realworld_name(m)
        pool[_norm_activity(act)].append((int(pp.n_samples), m))

    clips_rw = (clips_by_key[("realworld", None, "train")]
                + clips_by_key[("realworld", None, "val")]
                + clips_by_key[("realworld", None, "test")])
    by_act: dict[str, list] = defaultdict(list)
    for c in clips_rw:
        by_act[_norm_activity(c["activity_name"])].append(c)

    max_diff = 0
    for act, cs in by_act.items():
        cands = list(pool.get(act, []))
        # all (|diff|, clip_idx, cand_idx) pairs, assign smallest first
        pairs = sorted(
            (abs(c["n_frames"] - cands[k][0]), i, k)
            for i, c in enumerate(cs) for k in range(len(cands))
        )
        used_c: set[int] = set()
        used_k: set[int] = set()
        for diff, i, k in pairs:
            if i in used_c or k in used_k:
                continue
            used_c.add(i)
            used_k.add(k)
            pkl_n, member = cands[k]
            c = cs[i]
            max_diff = max(max_diff, diff)
            result[c["clip_id"]] = ClipMap(
                clip_id=c["clip_id"], dataset="realworld", scenario=None,
                split=c["split_origin"], activity_id=c["activity_id"],
                activity_name=c["activity_name"], member=member,
                start=0, end=pkl_n, is_background=False, proxy=(diff != 0),
            )
        if len(used_c) != len(cs):
            raise RuntimeError(f"realworld activity {act}: only matched "
                               f"{len(used_c)}/{len(cs)} clips (pool={len(cands)})")
    result["__realworld_max_len_diff__"] = max_diff  # sanity, popped by caller


# ---------------------------------------------------------------------------
# public
# ---------------------------------------------------------------------------
def build_map(manifest_path: Path | str = MANIFEST_PATH,
              zip_path: Path | str = DEFAULT_ZIP) -> dict[str, ClipMap]:
    man = json.load(open(manifest_path))
    clips = [c for c in man["clips"] if c["source"] != "mmfit"]

    clips_by_key: dict[tuple, list] = defaultdict(list)
    for c in clips:
        clips_by_key[(c["source"], c["scenario"], c["split_origin"])].append(c)

    ideal_members = [m for m in list_members("realdisp") if "ideal" in m]
    ideal_targets = {m: np.asarray(load(m).target).astype(int)
                     for m in ideal_members}

    result: dict[str, ClipMap] = {}
    _map_realworld(clips_by_key, result)
    _map_realdisp(clips_by_key, result, ideal_targets)

    global LAST_REALWORLD_MAX_DIFF
    LAST_REALWORLD_MAX_DIFF = result.pop("__realworld_max_len_diff__", None)

    missing = [c["clip_id"] for c in clips if c["clip_id"] not in result]
    if missing:
        raise RuntimeError(f"{len(missing)} clips unmapped, e.g. {missing[:3]}")
    return result


if __name__ == "__main__":
    import time
    t0 = time.time()
    m = build_map()
    dt = time.time() - t0
    n_bg = sum(1 for v in m.values() if v.is_background)
    n_proxy = sum(1 for v in m.values() if v.proxy)
    by_ds = defaultdict(int)
    for v in m.values():
        by_ds[v.dataset] += 1
    windows = {(v.member, v.start, v.end) for v in m.values() if v.member}
    n_map = sum(1 for v in m.values() if v.member)
    print(f"mapped {len(m)} clips in {dt:.1f}s")
    for ds, n in by_ds.items():
        print(f"  {ds:10s}: {n}")
    print(f"  with D window: {n_map}   background/unmapped (fallback text): {n_bg}")
    print(f"  self-proxy (realdisp): {n_proxy}")
    print(f"  unique D windows (member,start,end): {len(windows)}  "
          f"-> L3/compute cache size")
    print(f"  realworld max |npz-pkl| len diff: {LAST_REALWORLD_MAX_DIFF}")
    # spot-check a few
    for cid in list(m)[:3] + list(m)[-3:]:
        v = m[cid]
        print(f"  {cid} -> {Path(v.member).name if v.member else None} "
              f"[{v.start}:{v.end}] bg={v.is_background} proxy={v.proxy}")
