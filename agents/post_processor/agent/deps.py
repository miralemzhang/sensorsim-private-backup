"""Per-agent configuration access for the post-processor multi-agent architecture.

``PostProcessorSettings`` is a typed view onto ``agents.post_processor`` in the
root unified ``config.yaml``. ``AgentDeps`` is the bag of dependencies that
every sub-agent receives, and exposes per-agent overrides (model, temperature,
max_tokens, max_iterations) with clean fallback chains.

Mirrors the shape of ``agents/simulator/agent/deps.py`` so the two agents
stay symmetric; ``SignalStore`` is intentionally NOT stored here — it is
threaded into domain tools via the tool factory so sub-agents never see
raw ndarrays (see rev 3 R1 in the refactor plan).

This module is stubbed in Phase 0 and wired into the OrchestratorHarness in
Phase 4.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from agents.post_processor.agent.memory import MemoryStore
    from agents.post_processor.providers.base import LLMProvider


class StateMachineSettings(BaseModel):
    """Thresholds for the deterministic ``state_machine`` orchestrator
    (replaces the LLM ``OrchestratorAgent``). See ``agent/state_machine.py``.
    """

    in_band_threshold: float = 0.75
    diminishing_returns_lookback: int = 2
    tool_overstack_threshold: int = 2
    nan_pct_threshold: float = 0.01
    modifier_priority: Literal["severity", "fifo"] = "severity"


class PostProcessorSettings(BaseModel):
    """Typed view of ``agents.post_processor.*`` in root ``config.yaml``.

    Per-agent overrides fall back to ``default_*`` on this model, which in
    turn falls back to ``agents.defaults.*`` at construction time (handled in
    ``from_agents_block``).
    """

    max_dispatches: int = 30
    runs_retention: int = 100
    cache_long_ttl: bool = False  # use 1-hour cache_control TTL for system+tools

    default_model: str
    default_temperature: float = 0.3
    default_max_tokens: int = 4096
    default_max_iterations: int = 10

    models: dict[str, str] = Field(default_factory=dict)
    temperatures: dict[str, float] = Field(default_factory=dict)
    max_tokens: dict[str, int] = Field(default_factory=dict)
    max_iterations: dict[str, int] = Field(default_factory=dict)
    dispatch_caps: dict[str, int] = Field(default_factory=dict)
    state_machine: StateMachineSettings = Field(
        default_factory=StateMachineSettings
    )

    @classmethod
    def from_agents_block(
        cls,
        post_processor_block: dict[str, Any],
        *,
        fallback_model: str,
        fallback_temperature: float,
        fallback_max_tokens: int,
    ) -> "PostProcessorSettings":
        """Build from the raw ``agents.post_processor`` dict plus ``agents.defaults`` fallbacks.

        Unknown / missing keys use sensible defaults; ``architecture`` defaults
        to ``multi_agent`` (matching the deprecation warning emitted at load).
        """
        block = post_processor_block or {}
        return cls(
            max_dispatches=int(block.get("max_dispatches", 30)),
            runs_retention=int(block.get("runs_retention", 100)),
            cache_long_ttl=bool(block.get("cache_long_ttl", False)),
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
            dispatch_caps=dict(block.get("dispatch_caps") or {}),
            state_machine=StateMachineSettings(
                **(block.get("state_machine") or {})
            ),
        )


@dataclass
class AgentDeps:
    """Dependencies shared across every sub-agent dispatch within one run.

    ``SignalStore`` is deliberately NOT a field here — sub-agents never touch
    raw ndarrays; domain tools do. The OrchestratorHarness threads the
    ``SignalStore`` into those tools at construction time (tool factory).
    """

    provider: "LLMProvider"
    workspace: Path
    memory_store: "MemoryStore"
    settings: PostProcessorSettings
    # Pre-loaded SKILL.md contents, keyed by skill_name (e.g. "cgm_realism").
    # Populated once at run start to give sub-agents byte-stable skill text
    # across the entire run (required for prompt-cache stability).
    skills_cache: dict[str, str] = field(default_factory=dict)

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

    def dispatch_cap_for(self, agent_name: str) -> int | None:
        """Return the per-sub-agent dispatch cap, or ``None`` if unbounded."""
        return self.settings.dispatch_caps.get(agent_name)
