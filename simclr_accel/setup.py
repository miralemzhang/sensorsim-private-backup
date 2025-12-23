from setuptools import setup, find_packages

setup(
    name="simclr_accel",
    version="0.1.0",
    description="SimCLR contrastive learning for accelerometer time-series",
    author="Motion Benchmark Team",
    packages=find_packages(),
    install_requires=[
        "torch>=2.0.0",
        "pytorch-lightning>=2.0.0",
        "numpy>=1.20.0",
        "wandb>=0.15.0",
        "omegaconf>=2.3.0",
    ],
    python_requires=">=3.8",
)
