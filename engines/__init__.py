"""Unified simulation engine interface.

Usage:
    from engines import EngineRegistry

    # List available engines
    for e in EngineRegistry.list_engines():
        print(f"{e['name']} ({e['modality']}): {e['description']}")

    # Run any engine uniformly
    result = EngineRegistry.run("pulse", {"duration_s": 60.0, "channels": ["ecg_lead3"]})
"""

from .base import BaseEngine, SimulationResult, DEFAULT_OUTPUT_DIR
from .registry import (
    EngineRegistry,
    SimulationRequest,
    MultiSimulationRequest,
    suggest_engines,
    build_simulation_agent_context,
)

# Auto-register all engine submodules
from . import neuromotion  # noqa: F401
from . import pulse  # noqa: F401
from . import mgipsim  # noqa: F401
from . import wimusim  # noqa: F401
from . import wimusim_auto  # noqa: F401
from . import wimusim_auto_addendum  # noqa: F401
from . import virtualhome  # noqa: F401
from . import utu_biosignal  # noqa: F401
from . import utu_biosignal_auto  # noqa: F401

__all__ = [
    "BaseEngine",
    "SimulationResult",
    "EngineRegistry",
    "SimulationRequest",
    "MultiSimulationRequest",
    "suggest_engines",
    "build_simulation_agent_context",
    "DEFAULT_OUTPUT_DIR",
]
