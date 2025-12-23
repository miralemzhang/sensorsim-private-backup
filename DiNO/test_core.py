"""
Quick test of core DiNO components (no external packages needed)
"""

import torch

print("=" * 60)
print("DiNO Core Component Quick Test")
print("=" * 60)
print()

# Test 1: ViT Backbone
print("1. Testing ViT backbone...")
from vit1d_cls import vit_base, vit_tiny, vit_small
model = vit_base(num_leads=12, seq_len=1920, patch_size=40)
x = torch.randn(2, 12, 1920)
cls_out = model(x)
cls, patches = model.forward_encoding(x, return_sequence=True)
print(f"   ✓ ViT base: input {tuple(x.shape)} -> CLS {tuple(cls.shape)}, patches {tuple(patches.shape)}")
assert cls.shape == (2, 768) and patches.shape == (2, 48, 768)

# Test 2: Augmentations
print("2. Testing augmentations...")
from augmentations import build_simclr_augmentor
augmentor = build_simclr_augmentor({'jitter_sigma': 0.03, 'scale_sigma': 0.1})
v1, v2 = augmentor(x)
print(f"   ✓ Augmentation: generated 2 views of shape {tuple(v1.shape)}")
assert v1.shape == x.shape and v2.shape == x.shape

# Test 3: DINO Losses
print("3. Testing DINO losses...")
from dino_utils.dino_clstoken_loss import DINOLoss
from dino_utils.koleo_loss import KoLeoLoss
dino_loss = DINOLoss(out_dim=2048)
koleo_loss = KoLeoLoss()

student = [torch.randn(4, 2048)]
teacher = [torch.softmax(torch.randn(4, 2048), dim=-1)]
loss1 = dino_loss(student, teacher)
loss2 = koleo_loss(torch.randn(16, 768))
print(f"   ✓ DINO loss: {loss1.item():.3f}, KoLeo loss: {loss2.item():.3f}")

# Test 4: Encoder Wrapper
print("4. Testing encoder wrapper...")
from base_pretrain_model_cls import PSGModalityEncoderCLS
encoder = PSGModalityEncoderCLS(
    encoder_name='vit_small',
    proj_out=384,
    channel=12,
    freq=64,
    win_sec=30,
    patch_size=40,
    lead_wise=0,
    patch_size_ch=12,
    is_proj_head=0,  # No projection head
)
out = encoder(x, normalize=True, is_patch=False)
print(f"   ✓ Encoder: input {tuple(x.shape)} -> output {tuple(out.shape)}")
assert out.shape == (2, 384)

# Test 5: End-to-end simulation
print("5. Testing end-to-end flow...")
# Student encoder
student_enc = PSGModalityEncoderCLS(
    encoder_name='vit_base',
    proj_out=768,
    channel=12,
    freq=64,
    win_sec=30,
    patch_size=40,
    lead_wise=0,
    patch_size_ch=12,
    is_proj_head=0,
)

# Generate augmented views
x_batch = torch.randn(4, 12, 1920)
v1, v2 = augmentor(x_batch)

# Encode
z1 = student_enc(v1, normalize=True, is_patch=False)
z2 = student_enc(v2, normalize=True, is_patch=False)

print(f"   ✓ End-to-end: batch {tuple(x_batch.shape)} -> embeddings {tuple(z1.shape)}, {tuple(z2.shape)}")
assert z1.shape == (4, 768) and z2.shape == (4, 768)

print()
print("=" * 60)
print("✅ All core tests passed! DiNO pipeline is functional.")
print()
print("Note: Full pipeline requires:")
print("  - pytorch-lightning (for training)")
print("  - pyyaml (for config)")
print("  - Install with: pip install pytorch-lightning pyyaml")
print("=" * 60)
