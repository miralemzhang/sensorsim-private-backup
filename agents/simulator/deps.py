"""Typed config view + dependency bag for the simulator.

``SimulatorSettings`` parses the ``agents.simulator`` block of config.yaml
into a typed model with explicit fall-back chains:

    per-agent override  →  simulator default  →  global default

``AgentDeps`` is the bag every sub-agent receives; it exposes per-agent
model / temperature / max_tokens / max_iterations lookups without each
sub-agent having to know the config plumbing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from agents.post_processor.providers.base import LLMProvider


# ════════════════════════════════════════════════════════════════════
# Typed settings
# ════════════════════════════════════════════════════════════════════


class BatchConfig(BaseModel):
    """``agents.simulator.batch`` block — batch-sampler runtime knobs."""

    n_candidates: int = 10
    bank_pool_size: int = 15
    filter_chunk_size: int = 5
    filter_concurrency: int = 8
    max_revisions: int = 2
    finalize_concurrency: int = 2
    execute_concurrency: int = 2
    resample_on_collision: bool = False
    on_execute_failure: str = "continue"   # "continue" | "abort"


_DEFAULT_SHARED_OUTPUT_ROOT = "/work/nvme/bfsv/shared_data/SensorSim_data"

# engine_name → folder name under ``shared_output_root``.
# Falls back to the engine_name itself if not listed (see ``engine_output_dir``).
_DEFAULT_ENGINE_DIR_NAMES: dict[str, str] = {
    "mgipsim": "CGM",
    "pulse": "Pulse",
    "neuromotion": "NeuroMotion",
    "virtualhome": "Virtualhome",
    "wimusim": "WIMUSim",
    "wimusim_auto": "WIMUSim_auto",
    "wimusim_auto_addendum": "WIMUSim_auto_addendum",
}


class SimulatorSettings(BaseModel):
    """Typed view of ``agents.simulator`` in config.yaml."""

    architecture: str = "batch_sampler"
    workspace: str = "agents/simulator/workspace"
    runs_retention: int = 100

    default_model: str
    default_temperature: float = 0.3
    default_max_tokens: int = 4096
    default_max_iterations: int = 10

    models: dict[str, str] = Field(default_factory=dict)
    temperatures: dict[str, float] = Field(default_factory=dict)
    max_tokens: dict[str, int] = Field(default_factory=dict)
    max_iterations: dict[str, int] = Field(default_factory=dict)

    batch: BatchConfig = Field(default_factory=BatchConfig)

    # Where engine outputs + params_history are persisted. The actual layout
    # is ``<shared_output_root>/<engine_dir>/simulator/{raw_signal,params_history}``.
    shared_output_root: str = _DEFAULT_SHARED_OUTPUT_ROOT
    engine_dir_names: dict[str, str] = Field(
        default_factory=lambda: dict(_DEFAULT_ENGINE_DIR_NAMES)
    )

    # ``{engine: {gate_name: {value: weight}}}``
    path_split_ratios: dict[str, dict[str, dict[Any, float]]] = Field(
        default_factory=dict
    )

    def engine_output_dir(self, engine_name: str) -> Path:
        folder = self.engine_dir_names.get(engine_name, engine_name)
        return Path(self.shared_output_root) / folder / "simulator"

    def raw_signal_dir(self, engine_name: str) -> Path:
        return self.engine_output_dir(engine_name) / "raw_signal"

    def params_history_dir(self, engine_name: str) -> Path:
        return self.engine_output_dir(engine_name) / "params_history"

    @classmethod
    def from_agents_block(
        cls,
        block: dict[str, Any],
        *,
        fallback_model: str,
        fallback_temperature: float,
        fallback_max_tokens: int,
    ) -> "SimulatorSettings":
        engine_dir_names = dict(_DEFAULT_ENGINE_DIR_NAMES)
        engine_dir_names.update(block.get("engine_dir_names") or {})
        return cls(
            architecture=block.get("architecture") or "batch_sampler",
            workspace=block.get("workspace") or "agents/simulator/workspace",
            runs_retention=int(block.get("runs_retention", 100)),
            default_model=block.get("default_model") or fallback_model,
            default_temperature=float(
                block.get("default_temperature", fallback_temperature)
            ),
            default_max_tokens=int(block.get("default_max_tokens", fallback_max_tokens)),
            default_max_iterations=int(block.get("default_max_iterations", 10)),
            models=dict(block.get("models") or {}),
            temperatures=dict(block.get("temperatures") or {}),
            max_tokens=dict(block.get("max_tokens") or {}),
            max_iterations=dict(block.get("max_iterations") or {}),
            batch=BatchConfig(**(block.get("batch") or {})),
            shared_output_root=block.get("shared_output_root")
            or _DEFAULT_SHARED_OUTPUT_ROOT,
            engine_dir_names=engine_dir_names,
            path_split_ratios=dict(block.get("path_split_ratios") or {}),
        )


# ════════════════════════════════════════════════════════════════════
# Deps bag
# ════════════════════════════════════════════════════════════════════


@dataclass
class AgentDeps:
    """Dependencies every sub-agent receives."""

    provider: "LLMProvider"
    workspace: Path
    settings: SimulatorSettings

    def model_for(self, agent_name: str) -> str:
        return self.settings.models.get(agent_name, self.settings.default_model)

    def temperature_for(self, agent_name: str) -> float:
        return self.settings.temperatures.get(
            agent_name, self.settings.default_temperature
        )

    def max_tokens_for(self, agent_name: str) -> int:
        return self.settings.max_tokens.get(
            agent_name, self.settings.default_max_tokens
        )

    def max_iterations_for(self, agent_name: str) -> int:
        return self.settings.max_iterations.get(
            agent_name, self.settings.default_max_iterations
        )
