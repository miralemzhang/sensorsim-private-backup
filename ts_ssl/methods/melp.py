
from __future__ import annotations

from typing import Any, Dict

from ts_ssl.methods.common import build_datamodule
from ts_ssl.methods.melp_module import MELPModule


def build_melp_experiment(cfg: Dict[str, Any], trainer) -> Dict[str, Any]:
    datamodule = build_datamodule(cfg)
    module = MELPModule(cfg)
    return {"trainer": trainer, "module": module, "datamodule": datamodule}
