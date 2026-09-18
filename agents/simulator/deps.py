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
    # Evaluate executable HARD memory constraints in Python at Stage 5 and
    # after every reviser patch.
    enforce_constraints: bool = True

    n_candidates: int = 10
    bank_pool_size: int = 15
    # Stage 3: one LLM call per group of bank targets (targets tied by a
    # constraint or referencing each other share a group), run in parallel
    # and merged — output tokens per call drop ~N-fold, wall time with them.
    bank_synth_parallel: bool = True
    bank_synth_concurrency: int = 8
    filter_chunk_size: int = 5
    filter_concurrency: int = 16
    max_revisions: int = 2
    finalize_concurrency: int = 32
    execute_concurrency: int = 2
    # Run engines that declare ``execute_in_process_pool`` in a persistent
    # spawned process pool (``execute_concurrency`` workers, started at the
    # beginning of the batch so its ~9 s import overlaps bank_synth / filter).
    execute_process_pool: bool = True
    resample_on_collision: bool = False
    on_execute_failure: str = "continue"   # "continue" | "abort"

    # Stage 7b — optional batched narration (off by default).
    narrator_enabled: bool = False
    narrator_chunk_size: int = 10

    # Memory injection: character budget of the per-batch memory block
    # injected into filter / critic / reviser system prompts (~4 chars per
    # token; 120k chars ≈ 30k tokens, cached after the first call).
    memory_max_chars: int = 200_000
    # `prime` consolidates MEMORY.md -> MEMORY.compiled.md (LLM, once per
    # job, per-group cached). Off = read raw MEMORY.md.
    memory_consolidation: bool = True
    # `prime` verifies every primer bullet against the source it cites
    # (verifier agent + mechanical quote check) and consolidation reads the
    # verified view instead of raw MEMORY.md. Off = trust the primer.
    memory_verification: bool = True
    consolidation_concurrency: int = 4
    consolidation_group_max_chars: int = 24_000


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
    "utu_biosignal": "UTU_biosignal",
    "utu_biosignal_auto": "UTU_biosignal_auto",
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

    # Primer research budgets (enforced in Python by the research tools).
    primer_search_budget: int = 40
    primer_fetch_budget: int = 100
    # Model used by the primer's `web_research` tool (Anthropic server-side
    # web search; called directly, not through litellm).
    web_research_model: str = "claude-sonnet-5"
    # Server-side web_fetch: cap on document tokens read per fetch (a
    # 15-page paper is ~45k). Used by fetch_source's fallback, web_research
    # and the verifier's web_fetch.
    web_fetch_max_content_tokens: int = 60_000
    # Unpaywall (open-access PDF lookup for DOIs) needs a contact e-mail;
    # empty disables the lookup.
    unpaywall_email: str = ""
    # Let the verifier open the cited source itself (server web_fetch, PDFs
    # included) when the passages it was given do not settle the bullet.
    verifier_web_fetch: bool = True
    # Constraint planner before the primer: how many planned constraints
    # the primer is handed (highest priority first); 0 disables the planner.
    primer_plan_max: int = 12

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
            primer_search_budget=int(block.get("primer_search_budget", 40)),
            primer_fetch_budget=int(block.get("primer_fetch_budget", 100)),
            web_research_model=str(block.get("web_research_model") or "claude-sonnet-5"),
            web_fetch_max_content_tokens=int(block.get("web_fetch_max_content_tokens", 60_000)),
            unpaywall_email=str(block.get("unpaywall_email") or ""),
            verifier_web_fetch=bool(block.get("verifier_web_fetch", True)),
            primer_plan_max=int(block.get("primer_plan_max", 12)),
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
