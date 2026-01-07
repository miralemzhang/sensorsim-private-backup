"""
Builder for SelfPAB legacy experiments (loading SelfPAB_2 checkpoints).
"""

from __future__ import annotations

from typing import Any, Dict

from ts_ssl.methods.common import build_datamodule
from ts_ssl.methods.selfpab_legacy_module import SelfPABLegacyModule


def build_selfpab_legacy_experiment(cfg: Dict[str, Any], trainer) -> Dict[str, Any]:
    """
    Build experiment for evaluating legacy SelfPAB checkpoints.

    This is typically used with run.stage=finetune to load a pretrained
    checkpoint and run linear probe evaluation on downstream datasets.
    """
    datamodule = build_datamodule(cfg)
    module = SelfPABLegacyModule(cfg)
    return {"trainer": trainer, "module": module, "datamodule": datamodule}
