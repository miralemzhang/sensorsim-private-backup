"""Sim-only cap with per-class quotas. New factory; original random.sample path untouched.

For cap C and d downstream classes: try C/d per class (class-id order). A class
with fewer mapped clips than its quota contributes all of them (no replacement).
Leftover slots go to classes that still have unused clips. real_only / mix
delegate to ``build_multistream_loaders``.
"""
from __future__ import annotations

import random
from collections import Counter, defaultdict
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
import torch
from torch.utils.data import TensorDataset

SimRow = Tuple[int, int, int]  # (src_idx, sim_idx, class_idx)


def stratified_cap(
    pool: Sequence[SimRow],
    cap: int,
    n_classes: int,
) -> List[SimRow]:
    """Take ``cap`` rows. Uses the process-wide ``random`` module (caller seeds)."""
    cap = int(cap)
    n_classes = int(n_classes)
    if cap <= 0 or not pool or n_classes <= 0:
        return []
    if cap >= len(pool):
        return list(pool)

    by: Dict[int, List[SimRow]] = defaultdict(list)
    for row in pool:
        by[int(row[2])].append(row)

    quota = {c: 0 for c in range(n_classes)}
    base, _rem = divmod(cap, n_classes)
    for c in range(n_classes):
        have = len(by.get(c, ()))
        if have <= 0:
            continue
        quota[c] = min(have, base)

    leftover = cap - sum(quota.values())
    # leftover includes (a) cap % d and (b) slots unused by empty/short classes
    while leftover > 0:
        progressed = False
        for c in range(n_classes):
            if leftover <= 0:
                break
            have = len(by.get(c, ()))
            if quota[c] >= have:
                continue
            quota[c] += 1
            leftover -= 1
            progressed = True
        if not progressed:
            break

    out: List[SimRow] = []
    for c in range(n_classes):
        k = quota[c]
        if k <= 0:
            continue
        items = by[c]
        out.extend(items if k >= len(items) else random.sample(items, k))
    random.shuffle(out)
    return out


def _hist(rows: Sequence[SimRow], n_classes: int) -> List[int]:
    cnt = Counter(int(r[2]) for r in rows)
    return [int(cnt.get(c, 0)) for c in range(n_classes)]


def build_stratified_sim_loaders(cfg: Dict[str, Any]) -> Dict[str, Any]:
    from ts_ssl.eval import multistream_datasets as md

    dc = md._dcfg(cfg)
    mode = str(dc.get("mode", "real_only")).lower()
    if mode != "sim_only":
        return md.build_multistream_loaders(cfg)

    name = str(dc.get("name", "")).strip()
    if name not in md.DATASET_SPECS:
        raise ValueError(
            f"multistream.dataset.name must be one of {sorted(set(md.DATASET_SPECS))}, got {name!r}."
        )
    spec = md.DATASET_SPECS[name]
    real_root = str(dc.get("real_root", md.DEFAULT_REAL_ROOT))
    val_frac = float(dc.get("val_frac", 0.1))
    batch_size = int(dc.get("batch_size", 128))
    num_workers = int(dc.get("num_workers", 4))
    seed = int(dc.get("seed", 0))
    accel_unit = str(dc.get("accel_unit", "g")).lower()
    sim_max_train = dc.get("sim_max_train", None)
    return_domain = bool(dc.get("return_domain", False))

    sources = md._build_sim_sources(dc, spec)
    n_src = len(sources)
    n_classes = int(spec.num_classes)

    random.seed(seed)
    np.random.seed(seed)

    real_train_x, real_train_y = md._load_real_split(spec, real_root, "train", accel_unit)
    test_x, test_y = md._load_real_split(spec, real_root, "test", accel_unit)
    tr_idx, va_idx = md._stratified_val_split(real_train_y, val_frac, seed)
    real_tr_y = real_train_y[tr_idx]
    _ = va_idx  # real val unused in sim_only; test stays real

    tr_pool = md._combined_sim_pool(spec, sources, "train")
    va_pool = md._combined_sim_pool(spec, sources, "val")
    cap = int(sim_max_train) if sim_max_train is not None else len(real_tr_y)
    tr_pool = stratified_cap(tr_pool, cap, n_classes)
    va_pool = stratified_cap(va_pool, max(1, cap // 8), n_classes)
    train_x, train_y = md._load_sim_multi(spec, sources, tr_pool, accel_unit)
    val_x, val_y = md._load_sim_multi(spec, sources, va_pool, accel_unit)
    train_d = torch.ones(len(train_y), dtype=torch.long)

    ch_hist = md._pool_src_hist(tr_pool, n_src)
    cls_tr = _hist(tr_pool, n_classes)
    cls_va = _hist(va_pool, n_classes)
    print(
        f"[stratified_sim] {spec.name} mode=sim_only cap={cap} d={n_classes} "
        f"n_src={n_src} K={len(spec.streams)} classes={spec.num_classes} | "
        f"train={len(train_y)} val={len(val_y)} test={len(test_y)} "
        f"| src_hist_train={ch_hist} class_hist_train={cls_tr} class_hist_val={cls_va}",
        flush=True,
    )

    train_ds = (
        TensorDataset(train_x, train_y, train_d) if return_domain
        else TensorDataset(train_x, train_y)
    )
    return {
        "train": md._make_loader(train_ds, batch_size, True, num_workers),
        "val": md._make_loader(TensorDataset(val_x, val_y), batch_size, False, num_workers),
        "test": md._make_loader(TensorDataset(test_x, test_y), batch_size, False, num_workers),
        "stream_names": [s.name for s in spec.streams],
        "num_classes": spec.num_classes,
        "class_names": list(spec.class_names),
    }
