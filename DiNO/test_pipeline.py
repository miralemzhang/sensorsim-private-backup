"""
Test script to verify DiNO pipeline components work correctly
"""

import torch
import sys

def test_vit_backbone():
    """Test ViT backbone"""
    print("Testing ViT backbone...")
    from vit1d_cls import vit_base, vit_tiny
    
    # Create model
    model = vit_base(num_leads=12, seq_len=1920, patch_size=40)
    
    # Test forward pass
    x = torch.randn(2, 12, 1920)
    cls_out = model(x)
    print(f"  ✓ ViT forward: {x.shape} -> {cls_out.shape}")
    assert cls_out.shape == (2, 768), f"Expected (2, 768), got {cls_out.shape}"
    
    # Test forward_encoding
    cls, patches = model.forward_encoding(x, return_sequence=True)
    print(f"  ✓ forward_encoding: CLS {cls.shape}, patches {patches.shape}")
    assert cls.shape == (2, 768)
    assert patches.shape[0] == 2 and patches.shape[2] == 768
    
    # Test different sizes
    tiny = vit_tiny(num_leads=12, seq_len=1920, patch_size=40)
    out = tiny(x)
    print(f"  ✓ ViT tiny: {out.shape}")
    assert out.shape == (2, 192)
    
    print("✓ ViT backbone tests passed!\n")

def test_augmentations():
    """Test augmentation pipeline"""
    print("Testing augmentations...")
    from augmentations import build_simclr_augmentor
    
    # Build augmentor
    config = {
        'jitter_sigma': 0.02,
        'scale_sigma': 0.1,
        'time_mask_ratio': 0.1,
    }
    augmentor = build_simclr_augmentor(config)
    
    # Test augmentation
    x = torch.randn(4, 12, 1920)
    v1, v2 = augmentor(x)
    print(f"  ✓ Augmentor: {x.shape} -> {v1.shape}, {v2.shape}")
    assert v1.shape == x.shape
    assert v2.shape == x.shape
    assert not torch.equal(v1, v2), "Views should be different"
    
    print("✓ Augmentation tests passed!\n")

def test_losses():
    """Test DINO losses"""
    print("Testing DINO losses...")
    from dino_utils.dino_clstoken_loss import DINOLoss
    from dino_utils.ibot_patch_loss import iBOTPatchLoss
    from dino_utils.koleo_loss import KoLeoLoss
    
    # Test DINO loss
    dino_loss = DINOLoss(out_dim=2048, student_temp=0.1)
    student_out = [torch.randn(4, 2048), torch.randn(4, 2048)]
    teacher_out = [torch.softmax(torch.randn(4, 2048), dim=-1)]
    loss = dino_loss(student_out, teacher_out)
    print(f"  ✓ DINO loss: {loss.item():.4f}")
    assert loss.dim() == 0, "Loss should be scalar"
    
    # Test iBOT loss
    ibot_loss = iBOTPatchLoss(patch_out_dim=2048, student_temp=0.1)
    student_masked = torch.randn(10, 2048)
    teacher_masked = torch.softmax(torch.randn(10, 2048), dim=-1)
    masks = torch.zeros(4, 48, dtype=torch.bool)
    masks[:, :10] = True
    loss = ibot_loss.forward_masked(student_masked, teacher_masked, masks)
    print(f"  ✓ iBOT loss: {loss.item():.4f}")
    
    # Test KoLeo loss
    koleo = KoLeoLoss()
    features = torch.randn(16, 768)
    loss = koleo(features)
    print(f"  ✓ KoLeo loss: {loss.item():.4f}")
    
    print("✓ Loss tests passed!\n")

def test_encoder_wrapper():
    """Test PSGModalityEncoderCLS"""
    print("Testing encoder wrapper...")
    from base_pretrain_model_cls import PSGModalityEncoderCLS
    
    encoder = PSGModalityEncoderCLS(
        encoder_name='vit_base',
        proj_out=768,
        proj_hidden=256,
        freq=64,
        win_sec=30,
        channel=12,
        patch_size=40,
        lead_wise=0,
        patch_size_ch=12,
        is_proj_head=0,
    )
    
    x = torch.randn(2, 12, 1920)
    
    # Test forward (CLS only)
    out = encoder(x, normalize=True, is_patch=False)
    print(f"  ✓ Encoder CLS: {x.shape} -> {out.shape}")
    assert out.shape == (2, 768)
    
    # Test patch output
    patches = encoder(x, normalize=True, is_patch=True)
    print(f"  ✓ Encoder patches: {x.shape} -> {patches.shape}")
    assert patches.shape[0] == 2 and patches.shape[2] == 768
    
    print("✓ Encoder wrapper tests passed!\n")

def test_dataloader():
    """Test dataloader"""
    print("Testing dataloader...")
    from dataloader import AccelDataset
    import numpy as np
    import tempfile
    import os
    
    # Create temporary test data
    with tempfile.NamedTemporaryFile(suffix='.npy', delete=False) as f:
        temp_file = f.name
        data = np.random.randn(10, 12, 1920).astype(np.float32)
        np.save(temp_file, data)
    
    try:
        # Test dataset
        dataset = AccelDataset(temp_file, normalize=True)
        print(f"  ✓ Dataset loaded: {len(dataset)} samples")
        assert len(dataset) == 10
        
        # Test getitem
        sample = dataset[0]
        print(f"  ✓ Sample shape: {sample['psg'].shape}")
        assert 'psg' in sample
        assert sample['psg'].shape == (12, 1920)
        
    finally:
        os.unlink(temp_file)
    
    print("✓ Dataloader tests passed!\n")

def test_dino_head():
    """Test DINO projection head"""
    print("Testing DINO head...")
    # Import from dino_model_cls
    import sys
    import importlib.util
    spec = importlib.util.spec_from_file_location("dino_model_cls", "dino_model_cls.py")
    dino_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dino_module)
    
    DINOHead = dino_module.DINOHead
    
    head = DINOHead(in_dim=768, out_dim=2048, hidden_dim=2048, bottleneck_dim=256, nlayers=3)
    
    # Test forward
    x = torch.randn(4, 768)
    out = head(x)
    print(f"  ✓ DINO head: {x.shape} -> {out.shape}")
    assert out.shape == (4, 2048)
    
    # Test with patches
    patches = torch.randn(4, 48, 768)
    out = head(patches)
    print(f"  ✓ DINO head (patches): {patches.shape} -> {out.shape}")
    assert out.shape == (4, 48, 2048)
    
    print("✓ DINO head tests passed!\n")

def test_integration():
    """Test basic integration"""
    print("Testing integration...")
    from vit1d_cls import vit_base
    from augmentations import build_simclr_augmentor
    from base_pretrain_model_cls import PSGModalityEncoderCLS
    
    # Create components
    encoder = PSGModalityEncoderCLS(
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
    
    augmentor = build_simclr_augmentor({'jitter_sigma': 0.02})
    
    # Simulate DINO forward pass
    x = torch.randn(2, 12, 1920)
    
    # Generate two views
    v1, v2 = augmentor(x)
    print(f"  ✓ Generated views: {v1.shape}, {v2.shape}")
    
    # Encode views
    z1 = encoder(v1, normalize=True, is_patch=False)
    z2 = encoder(v2, normalize=True, is_patch=False)
    print(f"  ✓ Encoded views: {z1.shape}, {z2.shape}")
    
    print("✓ Integration test passed!\n")

def main():
    print("=" * 60)
    print("DiNO Pipeline Component Tests")
    print("=" * 60)
    print()
    
    tests = [
        ("ViT Backbone", test_vit_backbone),
        ("Augmentations", test_augmentations),
        ("Losses", test_losses),
        ("Encoder Wrapper", test_encoder_wrapper),
        ("Dataloader", test_dataloader),
        ("DINO Head", test_dino_head),
        ("Integration", test_integration),
    ]
    
    passed = 0
    failed = []
    
    for name, test_fn in tests:
        try:
            test_fn()
            passed += 1
        except Exception as e:
            print(f"✗ {name} failed: {type(e).__name__}: {e}\n")
            failed.append((name, e))
    
    print("=" * 60)
    print(f"Results: {passed}/{len(tests)} tests passed")
    
    if failed:
        print("\nFailed tests:")
        for name, error in failed:
            print(f"  ✗ {name}: {error}")
        sys.exit(1)
    else:
        print("\n🎉 All tests passed! DiNO pipeline is ready to use.")
        sys.exit(0)

if __name__ == "__main__":
    main()
