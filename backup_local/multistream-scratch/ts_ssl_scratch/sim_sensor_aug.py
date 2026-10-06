"""Online sensor-domain randomization for sim_only train windows.

Wraps ``build_multistream_loaders``; only the sim training tensor is modified.
Val/test stay untouched. Does not change WIMUSim generation or the original
dataset factory.
"""
from __future__ import annotations

from typing import Any, Dict

import numpy as np
import torch
from torch.utils.data import DataLoader, TensorDataset


def _euler_R(ax: np.ndarray, ay: np.ndarray, az: np.ndarray) -> np.ndarray:
    """Batch of intrinsic xyz Euler rotations. Angles in radians, shape [..., 3, 3]."""
    cx, sx = np.cos(ax), np.sin(ax)
    cy, sy = np.cos(ay), np.sin(ay)
    cz, sz = np.cos(az), np.sin(az)
    z = np.zeros_like(cx)
    o = np.ones_like(cx)
    rx = np.stack(
        [
            np.stack([o, z, z], -1),
            np.stack([z, cx, -sx], -1),
            np.stack([z, sx, cx], -1),
        ],
        -2,
    )
    ry = np.stack(
        [
            np.stack([cy, z, sy], -1),
            np.stack([z, o, z], -1),
            np.stack([-sy, z, cy], -1),
        ],
        -2,
    )
    rz = np.stack(
        [
            np.stack([cz, -sz, z], -1),
            np.stack([sz, cz, z], -1),
            np.stack([z, z, o], -1),
        ],
        -2,
    )
    return rz @ ry @ rx


def augment_sim_train(
    x: torch.Tensor,
    *,
    seed: int,
    max_deg: float = 25.0,
    gain_lo: float = 0.85,
    gain_hi: float = 1.15,
    bias_std: float = 0.05,
    ac_lo: float = 0.70,
    ac_hi: float = 1.00,
    lp_hi: float = 0.30,
) -> torch.Tensor:
    """x: [N, K, 3, T] in g. One draw per window×stream, constant over T."""
    if x.ndim != 4 or x.shape[2] != 3:
        raise ValueError(f"expected [N,K,3,T], got {tuple(x.shape)}")
    n, k, _, t = x.shape
    rng = np.random.default_rng(int(seed) + 17)
    arr = x.detach().cpu().numpy().astype(np.float32, copy=True)

    ang = np.deg2rad(rng.uniform(-max_deg, max_deg, size=(n, k, 3))).astype(np.float32)
    rot = _euler_R(ang[..., 0], ang[..., 1], ang[..., 2]).astype(np.float32)
    arr = np.einsum("nkij,nkjt->nkit", rot, arr)

    gain = rng.uniform(gain_lo, gain_hi, size=(n, k, 1, 1)).astype(np.float32)
    arr *= gain
    bias = rng.normal(0.0, bias_std, size=(n, k, 3, 1)).astype(np.float32)
    arr += bias

    ac = rng.uniform(ac_lo, ac_hi, size=(n, k, 1, 1)).astype(np.float32)
    mu = arr.mean(axis=-1, keepdims=True)
    arr = mu + ac * (arr - mu)

    alpha = rng.uniform(0.0, lp_hi, size=(n, k, 1)).astype(np.float32)
    # y_t = (1-a) x_t + a y_{t-1}; a=0 is identity.
    out = np.empty_like(arr)
    out[..., 0] = arr[..., 0]
    one_m = (1.0 - alpha)[..., None]
    aa = alpha[..., None]
    for ti in range(1, t):
        out[..., ti] = one_m[..., 0] * arr[..., ti] + aa[..., 0] * out[..., ti - 1]

    mean_deg = float(np.mean(np.linalg.norm(np.rad2deg(ang), axis=-1)))
    print(
        f"[sim_sensor_aug] N={n} K={k} mean|euler|_deg={mean_deg:.2f} "
        f"gain=[{gain_lo},{gain_hi}] ac=[{ac_lo},{ac_hi}] bias_std={bias_std} lp_hi={lp_hi}",
        flush=True,
    )
    return torch.from_numpy(np.ascontiguousarray(out))


def _clone_loader(loader: DataLoader, dataset) -> DataLoader:
    return DataLoader(
        dataset,
        batch_size=loader.batch_size,
        shuffle=True,
        num_workers=loader.num_workers,
        pin_memory=bool(loader.pin_memory),
        drop_last=False,
        persistent_workers=bool(loader.num_workers),
    )


def build_sim_aug_loaders(cfg: Dict[str, Any]) -> Dict[str, Any]:
    from ts_ssl.eval.multistream_datasets import build_multistream_loaders

    bundle = build_multistream_loaders(cfg)
    dc = (cfg.get("multistream", {}) or {}).get("dataset", {}) or {}
    mode = str(dc.get("mode", "")).lower()
    if mode != "sim_only":
        print(
            f"[sim_sensor_aug] mode={mode!r} != sim_only; leaving tensors unchanged",
            flush=True,
        )
        return bundle
    train = bundle["train"]
    ds = train.dataset
    if not isinstance(ds, TensorDataset) or len(ds.tensors) < 2:
        raise TypeError(f"expected TensorDataset(x,y[,d]), got {type(ds)}")
    x = ds.tensors[0]
    rest = ds.tensors[1:]
    seed = int(dc.get("seed", 0))
    x_aug = augment_sim_train(x, seed=seed)
    bundle["train"] = _clone_loader(train, TensorDataset(x_aug, *rest))
    return bundle
