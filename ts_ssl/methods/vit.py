from __future__ import annotations

from typing import Any, Dict

from ts_ssl.methods.common import build_datamodule
from ts_ssl.methods.vit_module import ViTModule


def build_vit_experiment(cfg: Dict[str, Any], trainer) -> Dict[str, Any]:
    datamodule = build_datamodule(cfg)
    module = ViTModule(cfg)
    return {"trainer": trainer, "module": module, "datamodule": datamodule}
