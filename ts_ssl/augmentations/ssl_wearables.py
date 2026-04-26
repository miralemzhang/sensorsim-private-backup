from __future__ import annotations

import numpy as np
import torch


def _time_flip_np(sample_ct: np.ndarray) -> np.ndarray:
    return np.flip(sample_ct, axis=1).copy()


def _permute_segments_np(sample_ct: np.ndarray, *, n_segments: int = 4, min_seg_len: int = 10) -> np.ndarray:
    """Permutation adapted from the upstream ssl-wearables implementation."""
    x = sample_ct.transpose(1, 0)  # [T, C]
    x_new = np.zeros_like(x)
    idx = np.random.permutation(n_segments)
    while True:
        segs = np.zeros(n_segments + 1, dtype=int)
        segs[1:-1] = np.sort(
            np.random.randint(min_seg_len, x.shape[0] - min_seg_len, n_segments - 1)
        )
        segs[-1] = x.shape[0]
        if np.min(segs[1:] - segs[:-1]) > min_seg_len:
            break
    pp = 0
    for ii in range(n_segments):
        x_temp = x[segs[idx[ii]] : segs[idx[ii] + 1], :]
        x_new[pp : pp + len(x_temp), :] = x_temp
        pp += len(x_temp)
    return x_new.transpose(1, 0).copy()


def _generate_random_curves(x: np.ndarray, sigma: float = 0.2, knot: int = 4) -> np.ndarray:
    steps = x.shape[0]
    xx = np.linspace(0, steps - 1, knot + 2, dtype=np.float32)
    yy = np.random.normal(loc=1.0, scale=sigma, size=(knot + 2, x.shape[1]))
    x_range = np.arange(steps, dtype=np.float32)
    curves = []
    for ch in range(x.shape[1]):
        curves.append(np.interp(x_range, xx, yy[:, ch]))
    return np.stack(curves, axis=1)


def _time_warp_np(sample_ct: np.ndarray, *, sigma: float = 0.2) -> np.ndarray:
    x = sample_ct.transpose(1, 0)  # [T, C]
    tt = _generate_random_curves(x, sigma=sigma)
    tt_cum = np.cumsum(tt, axis=0)
    for ch in range(tt_cum.shape[1]):
        tt_cum[:, ch] = tt_cum[:, ch] * ((x.shape[0] - 1) / tt_cum[-1, ch])
    x_new = np.zeros_like(x)
    x_range = np.arange(x.shape[0], dtype=np.float32)
    for ch in range(x.shape[1]):
        x_new[:, ch] = np.interp(x_range, tt_cum[:, ch], x[:, ch])
    return x_new.transpose(1, 0).copy()


def _sample_binary_labels(batch_size: int, *, positive_ratio: float, device: torch.device) -> torch.Tensor:
    labels = torch.bernoulli(
        torch.full((batch_size,), float(positive_ratio), device=device, dtype=torch.float32)
    ).long()
    return labels


def make_ssl_wearables_tasks(
    batch_ct: torch.Tensor,
    *,
    positive_ratio: float = 0.5,
    n_perm_segments: int = 4,
    min_perm_segment_len: int = 10,
    time_warp_sigma: float = 0.2,
) -> tuple[dict[str, torch.Tensor], dict[str, torch.Tensor]]:
    """Generate 3 pretext-task views and binary labels from `[B, C, T]` input."""
    batch_np = batch_ct.detach().cpu().float().numpy()
    device = batch_ct.device
    batch_size = batch_ct.shape[0]

    aot_labels = _sample_binary_labels(batch_size, positive_ratio=positive_ratio, device=device)
    perm_labels = _sample_binary_labels(batch_size, positive_ratio=positive_ratio, device=device)
    time_warp_labels = _sample_binary_labels(batch_size, positive_ratio=positive_ratio, device=device)

    aot_view = batch_np.copy()
    perm_view = batch_np.copy()
    time_warp_view = batch_np.copy()

    for idx in range(batch_size):
        if int(aot_labels[idx]) == 1:
            aot_view[idx] = _time_flip_np(aot_view[idx])
        if int(perm_labels[idx]) == 1:
            perm_view[idx] = _permute_segments_np(
                perm_view[idx],
                n_segments=n_perm_segments,
                min_seg_len=min_perm_segment_len,
            )
        if int(time_warp_labels[idx]) == 1:
            time_warp_view[idx] = _time_warp_np(time_warp_view[idx], sigma=time_warp_sigma)

    views = {
        "aot": torch.from_numpy(aot_view).to(device=device, dtype=torch.float32),
        "permute": torch.from_numpy(perm_view).to(device=device, dtype=torch.float32),
        "time_warp": torch.from_numpy(time_warp_view).to(device=device, dtype=torch.float32),
    }
    labels = {
        "aot": aot_labels,
        "permute": perm_labels,
        "time_warp": time_warp_labels,
    }
    return views, labels
