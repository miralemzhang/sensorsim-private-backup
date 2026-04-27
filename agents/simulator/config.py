"""Config loader for the simulator.

Reads the root ``config.yaml`` via ``post_processor.config.schema.Config``
(already handles provider credentials / env var resolution), then builds
our typed :class:`SimulatorSettings` from the ``agents.simulator`` block.
"""

from __future__ import annotations

from pathlib import Path

from agents.post_processor.config.schema import Config, WebConfig
from agents.post_processor.providers.base import LLMProvider
from agents.post_processor.providers.registry import create_provider

from agents.simulator.deps import AgentDeps, SimulatorSettings


DEFAULT_CONFIG_CANDIDATES: tuple[Path, ...] = (
    Path("config.yaml"),
    Path("agents/simulator/config.yaml"),
)


def find_config() -> Path:
    for c in DEFAULT_CONFIG_CANDIDATES:
        if c.exists():
            return c
    return DEFAULT_CONFIG_CANDIDATES[0]


def load_deps(config_path: Path | str | None = None) -> tuple[AgentDeps, Config]:
    """Load config, build provider + AgentDeps.

    Returns ``(deps, config)`` — the raw Config is also returned so the CLI
    can feed ``config.tools.web`` into the primer.
    """
    if config_path is None:
        cfg_path = find_config()
    else:
        cfg_path = Path(config_path)

    config = (
        Config.from_yaml(cfg_path) if Path(cfg_path).exists() else Config()
    )

    defaults = config.agents.defaults
    provider: LLMProvider = create_provider(config)

    # Build the simulator-specific typed settings.
    sim_block = config.agents.simulator or {}
    settings = SimulatorSettings.from_agents_block(
        sim_block,
        fallback_model=defaults.model,
        fallback_temperature=defaults.temperature,
        fallback_max_tokens=defaults.max_tokens,
    )

    workspace = Path(settings.workspace)
    workspace.mkdir(parents=True, exist_ok=True)

    deps = AgentDeps(provider=provider, workspace=workspace, settings=settings)
    return deps, config


def web_config_from(config: Config) -> WebConfig:
    return config.tools.web
