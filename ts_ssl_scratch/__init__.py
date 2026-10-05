"""From-scratch HAR encoders + early-fusion classifier for the multi-stream eval.

Lives outside the ts_ssl repo (inode-quota constraint on /projects) and is put
on PYTHONPATH by the submit script. The repo only imports from here.
"""
from .classifier import EarlyFusionScratchClassifier
from .registry import SCRATCH_MODELS, build_scratch_encoder
from .probe_hooks import install_from_env

install_from_env()

__all__ = [
    "EarlyFusionScratchClassifier",
    "SCRATCH_MODELS",
    "build_scratch_encoder",
]
