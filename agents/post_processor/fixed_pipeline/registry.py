"""Registry mapping virtual-engine names to their fixed pipelines.

Adding a new engine is a two-line change here plus a new package under
``engines/``. ``detect_engine`` lets the CLI auto-route a file when the user
does not pass ``--engine`` explicitly.
"""

from __future__ import annotations

from typing import Any, Callable

from agents.post_processor.fixed_pipeline.core.base import FixedPipeline
from agents.post_processor.fixed_pipeline.engines.mgipsim import MgipsimCGMPipeline

# engine name → zero-arg factory returning a FixedPipeline instance.
# Future engines: add a line here, e.g.
#   "pulse": PulseVitalsPipeline,
ENGINE_PIPELINES: dict[str, Callable[[], FixedPipeline]] = {
    "mgipsim": MgipsimCGMPipeline,
}


def available_engines() -> list[str]:
    return sorted(ENGINE_PIPELINES)


def get_pipeline(engine: str) -> FixedPipeline:
    """Return a fresh pipeline instance for *engine*, or raise."""
    try:
        return ENGINE_PIPELINES[engine]()
    except KeyError:
        raise KeyError(
            f"No fixed pipeline registered for engine {engine!r}. "
            f"Available: {available_engines()}"
        ) from None


def detect_engine(store: dict[str, Any]) -> str | None:
    """Best-effort engine detection from a loaded store.

    Returns an engine name registered in ``ENGINE_PIPELINES`` or None.
    """
    meta = store.get("metadata", {}) or {}
    sim_cfg = meta.get("simulation_config", {}) or {}
    model = str(sim_cfg.get("model_name", "")).lower()
    signals = store.get("signals", {}) or {}

    # py-mgipsim signatures: ExtHovorka/IVP T1DM models, blood_glucose channel.
    if "hovorka" in model or "t1dm" in model or "blood_glucose" in signals:
        return "mgipsim"
    return None
