
from __future__ import annotations

"""Masking utilities ported from legacy SelfPAB.

These implement:
- Liu et al. 2021 style swap+mask augmentation
- contiguous masking along an axis

We operate on tensors shaped like legacy SelfPAB uses for STFT:
    x: [T, C, F, P] or any rank with a chosen axis.

Functions return:
    x_aug, mask  where mask is 1 where values are kept (before inversion).
"""

import torch
import random
from collections.abc import Iterable

def gen_contiguous_mask(length, starts, width=1, dtype=torch.float32, device=None):
    """Generates a binary mask with contiguous sets of zeros

    Example:
        length = 10         # Length of mask vector
        starts = [1, 5, 6]  # Start of zero-segments
        width = 2           # Size of zero-segments
    Will result in:
        mask = [1, 0, 0, 1, 1, 0, 0, 0, 1, 1]

    Note that the zero-segments [5, 6] and [6, 7] overlaps

    Parameters
    ----------
    length: int
        Length of resulting mask vector
    starts: torch.Tensor[int]
        Start indices of zero-segments
    width: int
        Size of the zero-segments
    dtype: torch datatype
        Datatype of output mask
    device: torch.device or None
        Device to create mask on (if None, uses starts.device)

    Returns
    -------
    mask : torch.Tensor<length>
    """
    # FIXED: Ensure all tensors are on the same device
    if device is None:
        device = starts.device
    
    # Generate indices for the positions that will be masked
    indices = torch.reshape(
        starts[:, None] + torch.arange(0, width, device=device)[None],
        (-1, 1)
    ).to(torch.int64)
    updates = torch.ones(starts.shape[0] * width, device=device)
    hits = torch.zeros([length], device=device)
    # "Paint" in the updates in an empty (zero) array
    hits = hits.scatter_(0, indices[:,0], updates)
    # The mask should be True/1 wherever nothing was "painted"
    return (hits==0).to(dtype)

def mask_tensor(x, mask, axis=0):
    """Masks out a tensor with a provided mask along a given axis

    Example:
        x = [[0, 1, 2, 3],  # Mask this tensor
             [4, 5, 6, 7]]
        mask = [0, 1]       # Using this mask
        axis = 1            # Along this axis (columns)
    Will result in:
        y = [[0, 0, 0, 0],
             [1, 1, 1, 1]]

    Parameters
    ---------
    x : torch.Tensor<...>
        The tensor to mask (must have rank > 0)
    mask : torch.Tensor<?>
        Multiplicative mask vector (must match x along masking axis)
    axis : int
        The axis to apply the mask along

    Returns
    -------
    torch.Tensor<...>
    """
    # FIXED: Ensure mask is on same device as x
    mask = mask.to(x.device)
    
    shape = x.shape
    length = shape[axis]
    rank = len(shape)
    new_shape = [length if i==axis else 1 for i in range(rank)]
    mask = torch.reshape(mask, new_shape)
    return x * mask

def swap_tensor(x, idx_src, idx_dst, axis=0):
    """
    Swaps tensor elements along a specified axis

    Example:
        x = [[0, 1, 2, 3, 4],  # Given this tensor
             [5, 6, 7, 8, 9]]
        idx_src = [0, 2]       # Copy positions (0, 2)
        idx_dst = [4, 0]       # Into positions (4, 2)
        axis = 1               # Along second axis (columns)
    Will result in
        y = [[2, 1, 2, 3, 0],
             [7, 6, 7, 8, 1]]

    Note that this is not a permutation, as column 2
    is duplicated and column 5 is completely lost in
    the example above.

    If multiple "src" indices point to the same "dst" index,
    then the contents of the last conflicting "src" index will
    be present into the end result.

    Parameters
    ----------
    x : torch.Tensor<...>
        Input tensor
    idx_src : torch.Tensor<length>
        Indices of values to copy (along given axis)
    idx_dst : torch.Tensor<length>
        Indices of location to paste value (along given axis)
    axis : int
        Axis to apply swapping

    Returns
    -------
    torch.Tensor<...>
    torch.Tensor<length>
    """
    # FIXED: Ensure indices are on same device as x
    idx_src = idx_src.to(x.device)
    idx_dst = idx_dst.to(x.device)
    
    # Transpose x so that the target axis is at position 0
    x = swap_axes(x, axis_a=0, axis_b=axis)
    x[idx_dst] = x[idx_src]
    # Transpose the swapped axis back to its original position
    x = swap_axes(x, axis_a=axis, axis_b=0)
    # Compute mask that is zero on all dst indices
    mask = gen_contiguous_mask(length=x.shape[axis], starts=idx_dst, device=x.device)
    return x, mask

def liu_et_al_mask_swap(x, p, width=1, axis=0, limit_range=None):
    """Randomly swaps and masks a tensor

    See: [Liu et al. 2021]

    Swap random tensor elements along a specified axis

    See `swap_tensor`, except with random `idx_src` and `idx_dst`

    Parameters
    ----------
    x : torch.Tensor<...>
        Input tensor
    p : float
        Fraction of values to swap
    width: int
        Number of contiguous value to swap
    axis: int
        Tensor axis to swap along
    limit_range: tuple(int, int) or None
        Range allowed to be masked. None means:
        limit_range=x.shape[axis]-width (default is None)

    Returns
    -------
    torch.Tensor<...>
    torch.Tensor<length>
    """
    v = torch.rand(())
    # FIXED: Create mask on same device as x
    total_mask = torch.ones(x.shape[axis], device=x.device)
    if v < 0.8:
        x, mask = randomly_mask_tensor(x=x, p=p, width=width, axis=axis,
                                       limit_range=limit_range)
        total_mask *= mask
    elif v < 0.9:
        x, mask = randomly_swap_tensor(x=x, p=p, width=width, axis=axis,
                                       limit_range=limit_range)
        total_mask *= mask
    return x, total_mask

def randomly_mask_tensor(x, p, width=1, axis=0, prob=1.0, limit_range=None, flip_prob=0.0):
    """Zero out random slices along an axis

    See `mask_tensor` except with a randomized mask
    See also `gen_contiguous_mask`

    Parameters
    ----------
    x : torch.Tensor<...>
        Input tensor
    p : float
        Fraction of values to zero out
    width: int
        Number of contiguous zeros in the mask
    axis: int
        Tensor axis to swap along
    prob: float
        Probability of masking. 1.0 means:
        always masking applied (default=1.0)
    limit_range: tuple(int, int) or None
        Range allowed to be masked. None means:
        limit_range=x.shape[axis]-width (default is None)
    flip_prob: float
        Probability of flipping the mask with torch.flip (default is 0.0)

    Returns
    -------
    torch.Tensor<...>
    torch.Tensor<length>
    """
    v = torch.rand(())
    # FIXED: Create mask on same device as x
    total_mask = torch.ones(x.shape[axis], device=x.device)
    if v < prob:
        shape = x.shape
        if limit_range is None:
            length = shape[axis]
            n = length - width
        else:
            n = limit_range.copy()
            n[1] = n[1] - width
            length = n[1] - n[0]
        ratio = length / width
        num_starts = int(p * ratio)
        starts = sample_n_choose_k(n=n, k=num_starts, device=x.device)
        mask = gen_contiguous_mask(shape[axis], starts, width, device=x.device)
        if torch.rand(()) < flip_prob:
            mask = torch.flip(mask, dims=(0,))
        x = mask_tensor(x, mask=mask, axis=axis)
        total_mask *= mask
    return x, total_mask

def sample_n_choose_k(n, k, device=None):
    """Samples k elements from [0...n) or range without replacement

    Parameters
    ----------
    n : int or tuple(int, int)
        Either max value to sample or start and end index to sample from
    k : int
    device : torch.device or None
        Device to create tensor on

    Returns
    -------
    torch.Tensor<k>
    """
    # FIXED: Create tensor on specified device
    if isinstance(n, Iterable):
        return torch.tensor(random.sample(range(*n), k), device=device)
    return torch.tensor(random.sample(range(n), k), device=device)

def swap_axes(x, axis_a, axis_b):
    """Transposes a tensor so that two axes are swapped (np.swapaxes)

    Parameters
    ----------
    x : torch.Tensor<...>
        Tensor to swap on (swap will not h)
    axis_a : int
        Tensor axis to swap from/to
    axis_b : int
        Tensor axis to swap to/form

    Returns
    -------
    torch.Tensor<...>
        The input tensor, except with axis_a and axis_b swapped
    """
    transpose = list(range(len(x.shape)))
    transpose[axis_a], transpose[axis_b] = transpose[axis_b], transpose[axis_a]
    return torch.permute(x, transpose)

def randomly_swap_tensor(x, p, width=1, axis=0, limit_range=None):
    """
    Swap random tensor elements along a specified axis

    See `swap_tensor`, except with random `idx_src` and `idx_dst`

    Parameters
    ----------
    x : torch.Tensor<...>
        Input tensor
    p : float
        Fraction of values to swap
    width: int
        Number of contiguous value to swap
    axis: int
        Tensor axis to swap along
    limit_range: tuple(int, int) or None
        Range allowed to be swapped. None means:
        limit_range=x.shape[axis]-width (default is None)

    Returns
    -------
    torch.Tensor<...>
    """
    # Grab tensor dimensions
    shape = x.shape
    # Generate source and destination start indices
    if limit_range is None:
        length = shape[axis]
        n = length - width
    else:
        n = limit_range.copy()
        n[1] = n[1] - width
        length = n[1] - n[0]
    ratio = length / width
    num_starts = int(p * ratio)
    # FIXED: Create tensors on same device as x
    starts_src = sample_n_choose_k(n=n, k=num_starts, device=x.device)
    starts_dst = sample_n_choose_k(n=n, k=num_starts, device=x.device)
    # Add extra, contiguous indices from each start
    contiguous = torch.arange(width, dtype=torch.long, device=x.device)
    idx_src = torch.reshape(starts_src[:, None] + contiguous[None], (-1,)).long()
    idx_dst = torch.reshape(starts_dst[:, None] + contiguous[None], (-1,)).long()
    # Perform swap src->dst for elements along the specified axis
    return swap_tensor(x, idx_src=idx_src, idx_dst=idx_dst, axis=axis)