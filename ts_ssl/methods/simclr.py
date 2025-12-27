from __future__ import annotations

from typing import Any, Dict

from ts_ssl.methods.common import build_datamodule
from ts_ssl.methods.simclr_module import SimCLRModule


def build_simclr_experiment(cfg: Dict[str, Any], trainer) -> Dict[str, Any]:
    datamodule = build_datamodule(cfg)
    module = SimCLRModule(cfg)
    return {"trainer": trainer, "module": module, "datamodule": datamodule}
