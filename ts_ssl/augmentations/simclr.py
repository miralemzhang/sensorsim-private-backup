"""SimCLR-style augmentations for time-series data.

Canonical input: x of shape (B, C, T).
"""

from __future__ import annotations

import torch
import torch.nn.functional as F

def time_mask(
    x: torch.Tensor, 
    p: float = 1.0, 
    max_len: int | None = None
) -> torch.Tensor:
    """
    Contiguous time-window masking (zero-out) per sample. Operates on time axis only.
    Args:
        x: (B, C, T)
        p: probability to apply masking for each sample
        max_len: max masked length (in samples). Default = T // 10
    """
    assert x.dim() == 3
    B, C, T = x.shape
    if max_len is None:
        max_len = max(1, T // 10)
    out = x.clone()
    for b in range(B):
        if torch.rand(()) < p and max_len > 0:
            L = int(torch.randint(1, min(max_len, T) + 1, (1,)))
            s = int(torch.randint(0, max(1, T - L + 1), (1,)))
            out[b, :, s:s+L] = 0
    return out


def time_mask_ratio(
    x: torch.Tensor,
    ratio: float | tuple[float, float] | list[float],
    p: float = 1.0,
) -> torch.Tensor:
    """
    Contiguous time-window masking with a per-sample masked ratio.
    If `ratio` is a two-value range, each sample draws its own ratio uniformly.
    """
    assert x.dim() == 3
    B, C, T = x.shape
    out = x.clone()

    if isinstance(ratio, (tuple, list)):
        if len(ratio) != 2:
            raise ValueError("time_mask_ratio range must have exactly two values")
        lo, hi = float(ratio[0]), float(ratio[1])
    else:
        lo = hi = float(ratio)

    lo = max(0.0, min(1.0, lo))
    hi = max(0.0, min(1.0, hi))
    if hi < lo:
        lo, hi = hi, lo

    for b in range(B):
        if torch.rand((), device=x.device) >= p:
            continue
        r = torch.empty((), device=x.device).uniform_(lo, hi).item() if hi > lo else lo
        L = int(round(T * r))
        if L <= 0:
            continue
        L = min(T, max(1, L))
        s = int(torch.randint(0, max(1, T - L + 1), (1,), device=x.device))
        out[b, :, s:s+L] = 0
    return out


@torch.no_grad()
def scale(x: torch.Tensor, sigma: float = 0.1) -> torch.Tensor:
    """
    Per-sample, per-channel multiplicative scaling with factors ~ N(1, sigma^2).
    Args:
        x: (B, C, T)
    """
    assert x.dim() == 3
    B, C, T = x.shape
    factors = 1.0 + torch.randn(B, C, 1, device=x.device, dtype=x.dtype) * sigma
    return x * factors


@torch.no_grad()
def jitter(x: torch.Tensor, sigma: float = 0.02, eps: float = 1e-6) -> torch.Tensor:
    """
    Additive Gaussian noise scaled by per-sample, per-channel std.
    Args:
        x: (B, C, T)
    """
    assert x.dim() == 3
    ch_std = x.std(dim=-1, keepdim=True, unbiased=False)
    noise = torch.randn_like(x) * (sigma * (ch_std + eps))
    return x + noise


@torch.no_grad()
def time_warp_smooth(
    x: torch.Tensor, 
    max_warp: float = 0.05, 
    knots: int = 4
) -> torch.Tensor:
    """
    Smooth time warping using grid_sample; same warp applied to all channels of a sample.
    Args:
        x: (B, C, T)
        max_warp: maximum relative displacement in normalized grid units (~ +/- max_warp)
        knots: number of control points to define a smooth displacement curve
    """
    assert x.dim() == 3
    if max_warp <= 0 or knots < 2:
        return x
    B, C, T = x.shape
    dev, dt = x.device, x.dtype

    # base grid in [-1, 1]
    base = torch.linspace(-1, 1, T, device=dev, dtype=dt).view(1, 1, T, 1).expand(B, 1, T, 1)
    # random displacement on coarse grid per sample
    disp_ctrl = torch.empty(B, 1, knots, 1, device=dev, dtype=dt).uniform_(-max_warp, max_warp)
    disp = F.interpolate(disp_ctrl, size=T, mode="linear", align_corners=True)  # (B,1,T,1)
    grid_t = (base + disp).clamp(-1, 1)  # (B,1,T,1)

    # build 2D grid (T,1,2) for grid_sample
    grid2d = torch.cat([grid_t, torch.zeros_like(grid_t)], dim=-1)  # (B,1,T,2)
    grid2d = grid2d.squeeze(1).view(B, T, 1, 2)
    x2d = x.unsqueeze(-1)  # (B, C, T, 1)
    out = F.grid_sample(x2d, grid2d, mode='bilinear', padding_mode='border', align_corners=True)
    return out.squeeze(-1)


@torch.no_grad()
def permute_segments(x: torch.Tensor, K: int = 4, p: float = 0.8) -> torch.Tensor:
    """
    Split time into K segments and randomly permute them per sample with prob p.
    Args:
        x: (B, C, T)
    """
    assert x.dim() == 3
    if K <= 1:
        return x
    B, C, T = x.shape
    seg = T // K
    splits = [seg] * (K - 1) + [T - seg * (K - 1)]
    outs = []
    for b in range(B):
        if torch.rand(()) >= p:
            outs.append(x[b])
            continue
        xs = torch.split(x[b], splits, dim=-1)
        order = torch.randperm(K, device=x.device)
        outs.append(torch.cat([xs[i] for i in order], dim=-1))
    return torch.stack(outs, dim=0)


@torch.no_grad()
def bandpass_perturb(
    x: torch.Tensor, 
    p: float = 0.5, 
    delta_hz: float = 0.6, 
    fs: float = 128.0,
    bumps: int = 2,
    amp: float = 0.05
) -> torch.Tensor:
    """
    Light frequency response perturbation by multiplying rFFT spectrum with a smooth random envelope.
    Args:
        x: (B, C, T)
        p: probability to apply per sample
        delta_hz: width of gaussian bumps in Hz
        fs: sampling rate
        bumps: number of random bumps in the envelope
        amp: max amplitude of envelope deviations (±amp)
    """
    assert x.dim() == 3
    B, C, T = x.shape
    dev, dt = x.device, x.dtype
    freqs = torch.fft.rfftfreq(T, d=1.0 / fs).to(dev)
    out = []
    for b in range(B):
        xb = x[b]
        if torch.rand(()) < p:
            X = torch.fft.rfft(xb, dim=-1)
            env = torch.ones_like(freqs)
            for _ in range(max(1, bumps)):
                f0 = freqs[torch.randint(0, len(freqs), (1,))].item()
                width = max(1e-6, delta_hz)
                bump = torch.exp(-0.5 * ((freqs - f0) / width) ** 2)
                env = env * (1.0 + (torch.rand((), device=dev) * 2 - 1) * amp * bump)
            env = env.clamp(1.0 - amp, 1.0 + amp)
            X = X * env.view(1, -1)  # (C, F)
            xb2 = torch.fft.irfft(X, n=T, dim=-1)
            out.append(xb2.to(dtype=dt))
        else:
            out.append(xb)
    return torch.stack(out, dim=0)


@torch.no_grad()
def spec_time_freq_mask(
    x: torch.Tensor,
    fs: float = 128.0,
    win: int = 256,
    hop: int = 128,
    time_mask_p: float = 0.6,
    freq_mask_p: float = 0.6,
    t_max: int = 8,
    f_max: int = 6
) -> torch.Tensor:
    """
    SpecAugment-style masking on STFT magnitude, then iSTFT back to time domain.
    Args:
        x: (B, C, T)
    """
    assert x.dim() == 3
    B, C, T = x.shape
    X = torch.stft(
        x.view(B * C, T),
        n_fft=win, hop_length=hop, win_length=win,
        return_complex=True, center=True
    )  # (B*C, F, TT)
    mag, ph = X.abs(), X.angle()
    # time mask
    if torch.rand(()) < time_mask_p:
        t_len = mag.shape[-1]
        L = int(torch.randint(1, min(t_max, t_len) + 1, (1,)))
        s = int(torch.randint(0, max(1, t_len - L + 1), (1,)))
        mag[..., s:s+L] = 0
    # freq mask
    if torch.rand(()) < freq_mask_p:
        f_len = mag.shape[-2]
        L = int(torch.randint(1, min(f_max, f_len) + 1, (1,)))
        s = int(torch.randint(0, max(1, f_len - L + 1), (1,)))
        mag[..., s:s+L, :] = 0
    X2 = torch.polar(mag, ph)
    y = torch.istft(
        X2, n_fft=win, hop_length=hop, win_length=win, length=T, center=True
    )
    return y.view(B, C, T)


@torch.no_grad()
def channel_dropout(
    x: torch.Tensor, 
    drop_prob: float = 0.2, 
    min_keep: int = 1
) -> torch.Tensor:
    """
    Drop entire channels to zero with probability drop_prob (per sample, per channel).
    Ensures at least `min_keep` channels remain active in each sample.
    Args:
        x: (B, C, T)
    """
    assert x.dim() == 3
    B, C, T = x.shape
    mask = (torch.rand(B, C, 1, device=x.device, dtype=x.dtype) > drop_prob).to(x.dtype)
    # ensure at least min_keep channels kept
    keep = mask.sum(dim=1, keepdim=True)  # (B,1,1)
    need = (keep < min_keep).squeeze(-1).squeeze(-1)  # (B,)
    if need.any():
        for b in torch.where(need)[0]:
            idx = torch.randperm(C, device=x.device)[:min_keep]
            mask[b, idx, 0] = 1.0
    return x * mask


@torch.no_grad()
def channel_drop_count(
    x: torch.Tensor,
    drop_counts: int | tuple[int, ...] | list[int],
    min_keep: int = 1,
) -> torch.Tensor:
    """Drop exactly K whole channels per sample, with K sampled from `drop_counts`."""
    assert x.dim() == 3
    B, C, T = x.shape
    if isinstance(drop_counts, int):
        choices = [drop_counts]
    else:
        choices = [int(v) for v in drop_counts]
    if not choices:
        return x

    out = x.clone()
    max_drop = max(0, C - min_keep)
    for b in range(B):
        choice_idx = int(torch.randint(0, len(choices), (1,), device=x.device))
        k = max(0, min(max_drop, choices[choice_idx]))
        if k == 0:
            continue
        idx = torch.randperm(C, device=x.device)[:k]
        out[b, idx, :] = 0
    return out
# ===== ContraWR-style augmentations (time-domain; FFT helpers) =====
import torch
import torch.nn.functional as F
from typing import Dict, List, Tuple, Optional

def _rfft_band_mask(T: int, fs: float, lo: float, hi: float, device) -> torch.Tensor:
    # returns [F] mask (0/1) for rfft bins
    freqs = torch.fft.rfftfreq(T, d=1.0/fs, device=device)  # [F]
    return ((freqs >= lo) & (freqs <= hi)).to(torch.float32)

@torch.no_grad()
def bandpass_fft(
    x: torch.Tensor,                   # (B,C,T)
    fs: float,
    per_channel_bands: Optional[Dict[int, Tuple[float, float]]] = None,
    default_band: Optional[Tuple[float, float]] = None,
    jitter_pct: float = 0.0
) -> torch.Tensor:
    """
    Simple FFT masking bandpass. For each channel c, keep lo..hi and zero the rest.
    per_channel_bands: {c_idx: (lo,hi)}; channels not in dict use default_band if provided.
    jitter_pct: random jitter on (lo, hi): lo*=U(1±jitter), hi*=U(1±jitter)
    """
    B, C, T = x.shape
    X = torch.fft.rfft(x, dim=-1)                  # (B,C,F)
    device = x.device
    for c in range(C):
        if per_channel_bands and c in per_channel_bands:
            lo, hi = per_channel_bands[c]
        elif default_band is not None:
            lo, hi = default_band
        else:
            continue
        if jitter_pct > 0:
            j = 1.0 + (torch.rand(2, device=device) * 2 - 1.0) * jitter_pct
            lo, hi = lo * float(j[0]), hi * float(j[1])
            if lo > hi:
                lo, hi = hi, lo
            lo = max(lo, 0.0)
        m = _rfft_band_mask(T, fs, lo, hi, device) # (F,)
        X[:, c, :] = X[:, c, :] * m                # broadcast
    y = torch.fft.irfft(X, n=T, dim=-1)            # (B,C,T)
    return y.to(x.dtype)

@torch.no_grad()
def colored_noise(
    x: torch.Tensor,        # (B,C,T)
    fs: float,
    kind: str = "high",     # "high" or "low"
    cutoff_hz: float = 15.0,
    snr_scale: float = 0.05 # noise amplitude = snr_scale * per-channel std
) -> torch.Tensor:
    B, C, T = x.shape
    device = x.device
    # make white noise then filter in freq domain
    eps = torch.randn_like(x)
    E = torch.fft.rfft(eps, dim=-1)                # (B,C,F)
    freqs = torch.fft.rfftfreq(T, d=1.0/fs, device=device) # (F,)
    if kind == "high":
        mask = (freqs >= cutoff_hz).to(torch.float32)
    else:
        mask = (freqs <= cutoff_hz).to(torch.float32)
    E = E * mask                                   # (broadcast on last dim)
    n = torch.fft.irfft(E, n=T, dim=-1)
    # scale per-channel
    std = x.float().std(dim=-1, keepdim=True).clamp_min(1e-6)
    y = x + n * (snr_scale * std)
    return y.to(x.dtype)

@torch.no_grad()
def lr_channel_swap(
    x: torch.Tensor,                  # (B,C,T)
    pairs: List[Tuple[int, int]],     # e.g., [(c3_idx,c4_idx), (f3_idx,f4_idx)]
    p: float = 0.5
) -> torch.Tensor:
    if torch.rand(1).item() > p:
        return x
    y = x.clone()
    for (l, r) in pairs:
        y[:, l, :], y[:, r, :] = x[:, r, :], x[:, l, :]
    return y

@torch.no_grad()
def time_shift_roll(
    x: torch.Tensor,        # (B,C,T)
    max_shift_samples: int  # e.g., int(0.5 * fs)
) -> torch.Tensor:
    if max_shift_samples <= 0:
        return x
    B, C, T = x.shape
    shift = torch.randint(low=-max_shift_samples, high=max_shift_samples+1, size=(B,), device=x.device)
    # per-batch-item circular shift (same shift for all channels)
    idx = torch.arange(T, device=x.device).unsqueeze(0) - shift.view(-1,1)
    idx = idx % T
    y = x.gather(dim=-1, index=idx[:, None, :].expand(B, C, T))
    return y
# ==== MAE-style 2D token masking over (lead x time) for (B,C,T) ====
import torch
try:
    from einops import rearrange
    EINOPS_AVAILABLE = True
except ImportError:
    EINOPS_AVAILABLE = False
    # Fallback rearrange implementation
    def rearrange(x, pattern, **kwargs):
        raise ImportError("einops not installed. Install with: pip install einops")

@torch.no_grad()
def patchify2d(x: torch.Tensor, pL: int, pT: int) -> torch.Tensor:
    """
    x: [B, C, T]; pL: patch size along channels (leads); pT: patch size along time
    returns tokens: [B, N, P] where N = (C/pL)*(T/pT), P = pL*pT
    """
    B, C, T = x.shape
    assert C % pL == 0 and T % pT == 0, f"shape {(C,T)} not divisible by {(pL,pT)}"
    tokens = rearrange(x, 'b (h pL) (w pT) -> b (h w) (pL pT)', pL=pL, pT=pT)
    return tokens

@torch.no_grad()
def unpatchify2d(tokens: torch.Tensor, pL: int, pT: int, C: int, T: int) -> torch.Tensor:
    """
    tokens: [B, N, P]; return y: [B, C, T]
    """
    H, W = C // pL, T // pT
    y = rearrange(tokens, 'b (h w) (pL pT) -> b (h pL) (w pT)', h=H, w=W, pL=pL, pT=pT)
    return y

@torch.no_grad()
def random_token_mask2d(
    x: torch.Tensor,                # [B,C,T]
    pL: int, pT: int,
    mask_ratio: float = 0.5,        # fraction of patches to mask
    mode: str = "zero",             # {"zero","noise","mean"}
    noise_scale: float = 0.0,       # std = noise_scale * per-channel std (used when mode="noise")
    same_mask_for_batch: bool = False
) -> torch.Tensor:
    """
    MAE-like: random subset of tokens is masked, then unpatchify back to time-domain.
    Each sample gets its own mask (unless same_mask_for_batch=True).
    """
    B, C, T = x.shape
    tokens = patchify2d(x, pL, pT)          # [B, N, P]
    B, N, P = tokens.shape
    K = int(round(mask_ratio * N))
    if K <= 0:
        return x

    # choose mask indices
    if same_mask_for_batch:
        idx = torch.randperm(N, device=x.device)[:K]
        mask = torch.zeros(N, device=x.device, dtype=torch.bool)
        mask[idx] = True
        mask = mask.unsqueeze(0).expand(B, -1)     # [B,N]
    else:
        idx = torch.argsort(torch.rand(B, N, device=x.device), dim=1)[:, :K]
        mask = torch.zeros(B, N, device=x.device, dtype=torch.bool).scatter_(1, idx, True)  # [B,N]

    # apply replacement
    toks = tokens.clone()
    if mode == "zero":
        toks[mask] = 0
    elif mode == "mean":
        # replace with per-sample per-token mean (stable)
        mean_tok = tokens.mean(dim=1, keepdim=True)               # [B,1,P]
        toks[mask] = mean_tok.expand_as(tokens)[mask]
    elif mode == "noise":
        # gaussian noise scaled by channel std in original space
        # compute per-channel std, broadcast to tokens
        std_c = x.float().std(dim=-1, keepdim=True).mean(dim=1, keepdim=True).clamp_min(1e-6)  # [B,1,1]
        noise = torch.randn_like(tokens) * (noise_scale * std_c)
        toks[mask] = noise[mask]
    else:
        raise ValueError(f"unknown mode {mode}")

    y = unpatchify2d(toks, pL, pT, C, T)
    return y.to(x.dtype)
def random_token_mask2d_fill(
    x: torch.Tensor,                # [B,C,T]
    pL: int, pT: int,
    mask_ratio: float,              # 0~1
    fill: str | torch.Tensor,       # "zero" | "mean" | learnable tensor of shape [P]
    same_mask_for_batch: bool = False,
) -> torch.Tensor:

    B, C, T = x.shape
    toks = patchify2d(x, pL, pT)                 # [B,N,P]
    B, N, P = toks.shape
    K = int(round(mask_ratio * N))
    if K <= 0:  
        return x


    if same_mask_for_batch:
        idx = torch.randperm(N, device=x.device)[:K]
        mask = torch.zeros(N, device=x.device, dtype=torch.bool)
        mask[idx] = True
        mask = mask.unsqueeze(0).expand(B, -1)   # [B,N]
    else:
        idx = torch.argsort(torch.rand(B, N, device=x.device), dim=1)[:, :K]
        mask = torch.zeros(B, N, device=x.device, dtype=torch.bool).scatter_(1, idx, True)

    if isinstance(fill, torch.Tensor):
        assert fill.numel() == P, f"mask token dim {fill.numel()} != P={P}"
        fill_tok = fill.view(1, 1, P).expand(B, N, P)
    elif fill == "zero":
        fill_tok = torch.zeros_like(toks)
    elif fill == "mean":
        fill_tok = toks.mean(dim=1, keepdim=True).expand(B, N, P)
    else:
        raise ValueError(f"Unknown fill={fill}")


    mask3 = mask.unsqueeze(-1)                   # [B,N,1]
    toks = torch.where(mask3, fill_tok, toks)    

    y = unpatchify2d(toks, pL, pT, C, T)         
    return y


# ============================================================================
# SimCLR Augmentor Builder for DiNO
# ============================================================================

class SimCLRAugmentor:
    """
    Wrapper class for SimCLR-style augmentation.
    Returns two augmented views of the input.
    
    Args:
        jitter_sigma: Standard deviation for Gaussian jitter noise
        scale_sigma: Standard deviation for scaling factor
        time_mask_ratio: Fraction of time steps to mask
        channel_dropout_prob: Probability of dropping each channel
        use_time_warp: Whether to apply time warping
        use_permute: Whether to apply segment permutation
    """
    
    def __init__(
        self,
        jitter_sigma: float = 0.02,
        scale_sigma: float = 0.1,
        time_mask_ratio: float | tuple[float, float] | list[float] = 0.1,
        channel_dropout_prob: float = 0.0,
        channel_dropout_channels: int | tuple[int, ...] | list[int] | None = None,
        use_time_warp: bool = False,
        use_permute: bool = False,
    ):
        self.jitter_sigma = jitter_sigma
        self.scale_sigma = scale_sigma
        self.time_mask_ratio = time_mask_ratio
        self.channel_dropout_prob = channel_dropout_prob
        self.channel_dropout_channels = channel_dropout_channels
        self.use_time_warp = use_time_warp
        self.use_permute = use_permute
    
    def __call__(self, x: torch.Tensor):
        """
        Generate two augmented views of input.
        
        Args:
            x: (B, C, T) input tensor
        
        Returns:
            Tuple of (view1, view2), each (B, C, T)
        """
        view1 = self._augment(x)
        view2 = self._augment(x)
        return view1, view2
    
    def _augment(self, x: torch.Tensor) -> torch.Tensor:
        """Apply augmentation pipeline to create one view"""
        x_aug = x.clone()
        
        # Apply jitter (Gaussian noise)
        if self.jitter_sigma > 0:
            x_aug = jitter(x_aug, sigma=self.jitter_sigma)
        
        # Apply scaling
        if self.scale_sigma > 0:
            x_aug = scale(x_aug, sigma=self.scale_sigma)
        
        # Apply time masking
        if self.time_mask_ratio:
            x_aug = time_mask_ratio(x_aug, ratio=self.time_mask_ratio, p=1.0)
        
        # Apply channel dropout
        if self.channel_dropout_channels is not None:
            x_aug = channel_drop_count(x_aug, drop_counts=self.channel_dropout_channels)
        elif self.channel_dropout_prob > 0:
            x_aug = channel_dropout(x_aug, drop_prob=self.channel_dropout_prob)
        
        # Optional: time warping
        if self.use_time_warp:
            x_aug = time_warp_smooth(x_aug, K=4, sigma=0.2)
        
        # Optional: segment permutation
        if self.use_permute:
            x_aug = permute_segments(x_aug, K=4, p=0.8)
        
        return x_aug


def build_simclr_augmentor(config=None):
    """
    Build SimCLR augmentor from configuration dictionary.
    
    Args:
        config: Dictionary with augmentation parameters:
            - jitter_sigma: float (default: 0.02)
            - scale_sigma: float (default: 0.1)
            - time_mask_ratio: float or [min, max] (default: 0.1)
            - channel_dropout_prob: float (default: 0.0)
            - channel_dropout_channels: int or list of ints (optional)
            - use_time_warp: bool (default: False)
            - use_permute: bool (default: False)
    
    Returns:
        SimCLRAugmentor instance that returns (view1, view2) when called
    
    Example:
        >>> augmentor = build_simclr_augmentor({'jitter_sigma': 0.03})
        >>> view1, view2 = augmentor(x)  # x is (B, C, T)
    """
    if config is None:
        config = {}
    
    return SimCLRAugmentor(
        jitter_sigma=config.get('jitter_sigma', 0.02),
        scale_sigma=config.get('scale_sigma', 0.1),
        time_mask_ratio=config.get('time_mask_ratio', 0.1),
        channel_dropout_prob=config.get('channel_dropout_prob', 0.0),
        channel_dropout_channels=config.get('channel_dropout_channels', None),
        use_time_warp=config.get('use_time_warp', False),
        use_permute=config.get('use_permute', False),
    )
