from __future__ import annotations

from typing import Any, Dict

from ts_ssl.methods.common import build_datamodule
from ts_ssl.methods.ssl_wearables_module import SSLWearablesModule


def build_ssl_wearables_experiment(cfg: Dict[str, Any], trainer) -> Dict[str, Any]:
    datamodule = build_datamodule(cfg)
    module = SSLWearablesModule(cfg)
    return {"trainer": trainer, "module": module, "datamodule": datamodule}
