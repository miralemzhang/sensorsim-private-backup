"""Per-agent configuration access for the simulator multi-agent architecture.

``SimulatorSettings`` is a typed view onto ``agents.simulator`` in the root
unified ``config.yaml``. ``AgentDeps`` is the bag of dependencies that every
sub-agent receives, and exposes per-agent overrides (model, temperature,
max_tokens, max_iterations) with clean fallback chains.

This module is stubbed in Phase 0 and wired into the Orchestrator in Phase 4.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from agents.post_processor.agent.memory import MemoryStore
    from agents.post_processor.providers.base import LLMProvider


class SimulatorSettings(BaseModel):
    """Typed view of ``agents.simulator.*`` in root ``config.yaml``.

    Per-agent overrides fall back to ``default_*`` on this model, which in
    turn falls back to ``agents.defaults.*`` at construction time (handled in
    ``from_agents_block``).
    """

    architecture: str = "multi_agent"
    max_revisions: int = 2
    runs_retention: int = 100

    default_model: str
    default_temperature: float = 0.3
    default_max_tokens: int = 4096
    default_max_iterations: int = 10

    models: dict[str, str] = Field(default_factory=dict)
    temperatures: dict[str, float] = Field(default_factory=dict)
    max_tokens: dict[str, int] = Field(default_factory=dict)
    max_iterations: dict[str, int] = Field(default_factory=dict)

    @classmethod
    def from_agents_block(
        cls,
        simulator_block: dict[str, Any],
        *,
        fallback_model: str,
        fallback_temperature: float,
        fallback_max_tokens: int,
    ) -> "SimulatorSettings":
        """Build from the raw ``agents.simulator`` dict plus ``agents.defaults`` fallbacks.

        Unknown / missing keys use sensible defaults; ``architecture`` defaults
        to ``multi_agent`` (matching the deprecation warning emitted at load).
        """
        return cls(
            architecture=simulator_block.get("architecture") or "multi_agent",
            max_revisions=int(simulator_block.get("max_revisions", 2)),
            runs_retention=int(simulator_block.get("runs_retention", 100)),
            default_model=simulator_block.get("default_model") or fallback_model,
            default_temperature=float(
                simulator_block.get("default_temperature", fallback_temperature)
            ),
            default_max_tokens=int(
                simulator_block.get("default_max_tokens", fallback_max_tokens)
            ),
            default_max_iterations=int(simulator_block.get("default_max_iterations", 10)),
            models=dict(simulator_block.get("models") or {}),
            temperatures=dict(simulator_block.get("temperatures") or {}),
            max_tokens=dict(simulator_block.get("max_tokens") or {}),
            max_iterations=dict(simulator_block.get("max_iterations") or {}),
        )


@dataclass
class AgentDeps:
    """Dependencies shared across every sub-agent dispatch within one run."""

    provider: "LLMProvider"
    workspace: Path
    memory_store: "MemoryStore"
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
