"""Stratified sim cap, then the existing sensor augmentation on train only.

Used for Opportunity cnn cells whose blue line is stratified sampling.
Val and test are left untouched. Does not change either original factory.
"""
from __future__ import annotations

from typing import Any, Dict

import torch
from torch.utils.data import DataLoader, TensorDataset


def build_stratified_sim_aug_loaders(cfg: Dict[str, Any]) -> Dict[str, Any]:
    from ts_ssl.eval.multistream_datasets import _dcfg
    from ts_ssl_scratch.sim_sensor_aug import augment_sim_train
    from ts_ssl_scratch.stratified_sim import build_stratified_sim_loaders

    bundle = build_stratified_sim_loaders(cfg)
    dc = _dcfg(cfg)
    mode = str(dc.get("mode", "")).lower()
    if mode != "sim_only":
        print(
            f"[strat_senaug] mode={mode!r} != sim_only; leaving tensors unchanged",
            flush=True,
        )
        return bundle

    train = bundle["train"]
    ds = train.dataset
    if not isinstance(ds, TensorDataset) or len(ds.tensors) < 2:
        raise TypeError(f"expected TensorDataset(x,y[,d]), got {type(ds)}")
    y = ds.tensors[1]
    cap = dc.get("sim_max_train", None)
    n_classes = int(bundle["num_classes"])
    counts = torch.bincount(y.long(), minlength=n_classes)
    print(
        f"[strat_senaug] train={int(y.shape[0])} cap={cap} class_hist={counts.tolist()}",
        flush=True,
    )
    if cap is not None and int(y.shape[0]) != int(cap):
        raise RuntimeError(f"stratified train {int(y.shape[0])} != cap {cap}")
    positive = counts[counts > 0]
    if positive.numel() == 0 or int(positive.max() - positive.min()) > 1:
        raise RuntimeError(f"stratified cap is not balanced: {counts.tolist()}")

    seed = int(dc.get("seed", 0))
    x_aug = augment_sim_train(ds.tensors[0], seed=seed)
    bundle["train"] = DataLoader(
        TensorDataset(x_aug, *ds.tensors[1:]),
        batch_size=train.batch_size,
        shuffle=True,
        num_workers=train.num_workers,
        pin_memory=bool(train.pin_memory),
        drop_last=False,
        persistent_workers=bool(train.num_workers),
    )
    return bundle
