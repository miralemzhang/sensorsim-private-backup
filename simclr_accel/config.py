"""
Configuration dataclass for SimCLR training
Alternative to command-line arguments for those who prefer config files
"""

from dataclasses import dataclass, field
from typing import Optional, List, Tuple


@dataclass
class DataConfig:
    """Data-related configuration"""
    data_root: str
    file_extension: str = '.npy'
    normalize: Optional[str] = 'sample'  # 'dataset', 'sample', or None
    input_format: str = 'CT'  # 'CT' or 'TC'
    val_split: float = 0.1
    batch_size: int = 128
    num_workers: int = 4
    max_samples: Optional[int] = None
    seed: int = 42


@dataclass
class ModelConfig:
    """Model architecture configuration"""
    input_channels: int = 3
    encoder_dim: int = 256
    proj_dim: int = 128
    proj_hidden_dim: Optional[int] = None
    conv_layers: List[Tuple[int, int, int]] = field(
        default_factory=lambda: [(256, 10, 5), (256, 3, 2), (128, 3, 2)]
    )
    dropout: float = 0.1


@dataclass
class AugmentationConfig:
    """Augmentation configuration"""
    aug_policy: str = 'default'
    channel_mask_prob: float = 0.3
    timestamp_mask_prob: float = 0.5
    timestamp_mask_ratio: float = 0.15


@dataclass
class LossConfig:
    """Loss function configuration"""
    temperature: float = 0.5


@dataclass
class OptimConfig:
    """Optimizer configuration"""
    lr: float = 1e-3
    weight_decay: float = 1e-4
    warmup_epochs: int = 10
    betas: Tuple[float, float] = (0.9, 0.999)


@dataclass
class TrainingConfig:
    """Training configuration"""
    max_epochs: int = 100
    devices: int = 1
    strategy: str = 'auto'
    precision: str = '32'
    gradient_clip_val: float = 1.0
    log_every_n_steps: int = 50
    

@dataclass
class CheckpointConfig:
    """Checkpoint and logging configuration"""
    checkpoint_dir: str = './checkpoints/simclr'
    save_every_n_epochs: int = 10
    save_top_k: int = 3
    wandb_project: str = 'simclr_accel_pretrain'
    wandb_name: Optional[str] = None
    log_stats: bool = True


@dataclass
class SimCLRConfig:
    """Complete SimCLR configuration"""
    data: DataConfig
    model: ModelConfig
    augmentation: AugmentationConfig
    loss: LossConfig
    optimizer: OptimConfig
    training: TrainingConfig
    checkpoint: CheckpointConfig


# Example usage:
def get_default_config() -> SimCLRConfig:
    """Get default configuration"""
    return SimCLRConfig(
        data=DataConfig(
            data_root='/path/to/data',  # TODO: Update this
            batch_size=256,
            num_workers=8,
        ),
        model=ModelConfig(
            encoder_dim=256,
            proj_dim=128,
        ),
        augmentation=AugmentationConfig(),
        loss=LossConfig(),
        optimizer=OptimConfig(),
        training=TrainingConfig(
            max_epochs=100,
            devices=8,
            strategy='ddp',
            precision='16-mixed',
        ),
        checkpoint=CheckpointConfig(),
    )


def get_debug_config() -> SimCLRConfig:
    """Get configuration for debugging (small scale)"""
    config = get_default_config()
    config.data.max_samples = 1000
    config.data.batch_size = 32
    config.training.max_epochs = 5
    config.training.devices = 1
    config.training.precision = '32'
    return config


if __name__ == '__main__':
    # Print example config
    config = get_default_config()
    print("Default SimCLR Configuration:")
    print(f"  Batch size: {config.data.batch_size}")
    print(f"  Encoder dim: {config.model.encoder_dim}")
    print(f"  Projection dim: {config.model.proj_dim}")
    print(f"  Learning rate: {config.optimizer.lr}")
    print(f"  Max epochs: {config.training.max_epochs}")
    print(f"  Devices: {config.training.devices}")
