from __future__ import annotations

from typing import Any, Dict

from ts_ssl.methods.common import build_datamodule
from ts_ssl.methods.dino_module import DINOModule


def build_dino_experiment(cfg: Dict[str, Any], trainer) -> Dict[str, Any]:
    datamodule = build_datamodule(cfg)
    module = DINOModule(cfg)
    return {"trainer": trainer, "module": module, "datamodule": datamodule}
