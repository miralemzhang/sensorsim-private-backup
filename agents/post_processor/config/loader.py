"""YAML/JSON config loading with .env support."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from agents.post_processor.config.schema import Config

# Candidate paths for .env file, searched in order.
_DOTENV_CANDIDATES = [
    Path.cwd() / ".env",                     # SensorSim/.env (project root)
    Path(__file__).resolve().parents[3] / ".env",  # fallback: agents/post_processor/../../.env
]


def load_dotenv() -> None:
    """Load .env from the project root into os.environ.

    Uses python-dotenv. Variables already set in the environment are NOT
    overwritten (override=False), so real env vars take precedence.
    """
    try:
        from dotenv import load_dotenv as _load
    except ImportError:
        return  # silently skip if python-dotenv not installed

    for candidate in _DOTENV_CANDIDATES:
        if candidate.is_file():
            _load(candidate, override=False)
            return


def _resolve_env_vars(obj: Any) -> Any:
    """Recursively resolve ${ENV_VAR} references in config values."""
    if isinstance(obj, str):
        return re.sub(
            r"\$\{(\w+)\}",
            lambda m: os.environ.get(m.group(1), ""),
            obj,
        )
    if isinstance(obj, dict):
        return {k: _resolve_env_vars(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_env_vars(v) for v in obj]
    return obj


def load_config(path: str | Path) -> Config:
    """Load configuration from YAML or JSON file.

    Always loads .env first so that ${VAR} references and provider
    env-var lookups resolve correctly.
    """
    # 1. Load .env → os.environ  (idempotent, won't overwrite existing vars)
    load_dotenv()

    # 2. Read config file
    path = Path(path)
    if not path.exists():
        return Config()

    text = path.read_text(encoding="utf-8")

    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml
            data = yaml.safe_load(text) or {}
        except ImportError:
            raise ImportError("PyYAML is required for YAML config files: pip install pyyaml")
    else:
        data = json.loads(text)

    data = _resolve_env_vars(data)
    return Config.model_validate(data)
