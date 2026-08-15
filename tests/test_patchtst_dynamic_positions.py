from __future__ import annotations

import pytest
import torch

from ts_ssl.models.backbones.patchtst.patchTST_accel import AccelPatchTSTEncoder


def test_patchtst_uses_position_prefix_for_shorter_windows():
    encoder = AccelPatchTSTEncoder(
        num_patch=60, patch_len=10, n_layers=1, d_model=16,
        n_heads=4, d_ff=32, dropout=0.0,
    )
    output = encoder(torch.randn(2, 20, 3, 10))
    assert output.shape == (2, 20, 16)
    output = encoder(torch.randn(2, 60, 3, 10))
    assert output.shape == (2, 60, 16)


def test_patchtst_rejects_more_patches_than_checkpoint_supports():
    encoder = AccelPatchTSTEncoder(
        num_patch=20, patch_len=10, n_layers=1, d_model=16,
        n_heads=4, d_ff=32, dropout=0.0,
    )
    with pytest.raises(ValueError, match="supports at most 20"):
        encoder(torch.randn(2, 21, 3, 10))
