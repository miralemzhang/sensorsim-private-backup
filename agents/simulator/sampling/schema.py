"""PARAMETERS.json → typed schema model.

Parses an engine's PARAMETERS.json into a structured, read-only form that
the rest of the sampling module can consume without re-parsing raw JSON.

Covers every metadata key observed across all 5 engines' PARAMETERS.json
(mgipsim, pulse, neuromotion, virtualhome, wimusim):

  type, description, agent_hint, default, range, options, unit, group,
  priority, semantic_role, depends_on, depends_on_nonzero, ignored_when,
  conflicts_with, json_only, item_schema (+ _per_type_fields), and the
  engine-level ``cohort_paths`` hint.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# Raw type strings used in PARAMETERS.json
_SCALAR_TYPES = {"int", "float", "bool", "string", "object"}
_ARRAY_TYPES = {"array[string]", "array[float]", "array[int]", "array[object]"}
ALL_TYPES = _SCALAR_TYPES | _ARRAY_TYPES


@dataclass(frozen=True)
class ParamSpec:
    """Structured view of a single parameter entry in PARAMETERS.json."""

    name: str
    type: str
    description: str = ""
    agent_hint: str = ""
    default: Any = None
    # Scalar constraints
    range: tuple[float, float] | None = None
    options: tuple[Any, ...] | None = None
    unit: str = ""
    group: str = ""
    priority: str = "advanced"           # always_set | set_if_mentioned | advanced
    semantic_role: str = ""
    # Conditional activation
    depends_on: dict[str, Any] = field(default_factory=dict)
    depends_on_nonzero: tuple[str, ...] = field(default_factory=tuple)
    ignored_when: dict[str, Any] = field(default_factory=dict)
    conflicts_with: tuple[str, ...] = field(default_factory=tuple)
    json_only: bool = False
    # When true on a 2-element array[float]/array[int] param, mechanical
    # sampling emits [v, v] (one value drawn from spec.range, duplicated)
    # instead of the usual [min_drawn, max_drawn] sorted pair. Used for
    # carb_range / time_range params where each candidate should pin the
    # meal/event to a single deterministic value rather than a sub-window.
    sample_as_point: bool = False
    # Explicit opt-in to make this param a sampler path-root regardless of the
    # automatic heuristic (e.g. enum-with-many-options + zero dependents that
    # the dependent-count rule wouldn't catch). Used by wimusim.motion_activity_id.
    path_root: bool = False
    # Compound structure for array[object]
    item_schema: dict[str, Any] = field(default_factory=dict)

    # ── Convenience flags ──────────────────────────────────────────
    @property
    def is_scalar(self) -> bool:
        return self.type in _SCALAR_TYPES

    @property
    def is_array(self) -> bool:
        return self.type in _ARRAY_TYPES

    @property
    def element_type(self) -> str | None:
        """For array types, return the inner scalar type name. None for scalars."""
        if self.type.startswith("array[") and self.type.endswith("]"):
            return self.type[len("array["):-1]
        return None


@dataclass(frozen=True)
class EngineSchema:
    """Parsed PARAMETERS.json for a single engine."""

    engine: str
    version: str
    modality: str
    description: str
    modality_description: str
    routing_hints: dict[str, Any]
    cohort_paths: dict[str, Any] | None
    parameters: dict[str, ParamSpec]

    def __post_init__(self) -> None:
        if not self.parameters:
            raise ValueError(f"EngineSchema for {self.engine} has no parameters")

    def param(self, name: str) -> ParamSpec:
        return self.parameters[name]

    def names(self) -> list[str]:
        return list(self.parameters.keys())


def _coerce_range(raw: Any) -> tuple[float, float] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        lo, hi = raw
        return (float(lo), float(hi))
    return None


def _coerce_options(raw: Any) -> tuple[Any, ...] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        return tuple(raw)
    return None


def _coerce_depends_nonzero(raw: Any) -> tuple[str, ...]:
    """Accept either ``[X, Y]`` (list) or ``{X: true}`` (dict) forms."""
    if raw is None:
        return ()
    if isinstance(raw, list):
        return tuple(str(x) for x in raw)
    if isinstance(raw, dict):
        return tuple(k for k, v in raw.items() if v)
    return ()


def _parse_param(name: str, spec: dict[str, Any]) -> ParamSpec:
    type_str = spec.get("type", "string")
    if type_str not in ALL_TYPES:
        # Don't reject — future engines may add types; just record as-is.
        pass

    return ParamSpec(
        name=name,
        type=type_str,
        description=str(spec.get("description", "")),
        agent_hint=str(spec.get("agent_hint", "")),
        default=spec.get("default", None),
        range=_coerce_range(spec.get("range")),
        options=_coerce_options(spec.get("options")),
        unit=str(spec.get("unit", "")),
        group=str(spec.get("group", "")),
        priority=str(spec.get("priority", "advanced")),
        semantic_role=str(spec.get("semantic_role", "")),
        depends_on=dict(spec.get("depends_on") or {}),
        depends_on_nonzero=_coerce_depends_nonzero(spec.get("depends_on_nonzero")),
        ignored_when=dict(spec.get("ignored_when") or {}),
        conflicts_with=tuple(spec.get("conflicts_with") or []),
        json_only=bool(spec.get("json_only", False)),
        sample_as_point=bool(spec.get("sample_as_point", False)),
        path_root=bool(spec.get("path_root", False)),
        item_schema=dict(spec.get("item_schema") or {}),
    )


def _engine_provided_schema(engine_name: str) -> dict | None:
    """The schema as the engine itself serves it, or None to fall back to disk.

    An engine may adjust its schema in memory: wimusim under
    ``PPDA_SKELETON=22lk`` swaps the body-morphology descriptions/hints to the
    22-link skeleton while PARAMETERS.json on disk stays 19-link. The LLM-facing
    schema text already goes through the engine; reading the file directly here
    left the verifier and consolidator on the 19-link text (2026-09-18). For
    every engine that does not override ``get_parameters_schema`` the result is
    the same JSON as on disk."""
    try:
        import engines  # noqa: F401  (registers the engines)
        from engines.registry import EngineRegistry
        return EngineRegistry.get_parameters_schema(engine_name)
    except Exception as exc:  # unknown / unimportable engine: read the file
        logger.debug("schema for %r from disk (engine interface unavailable: %s)", engine_name, exc)
        return None


def load_engine_schema(engine_name: str, engines_dir: Path | None = None) -> EngineSchema:
    """Load and parse an engine's parameter schema.

    Taken from the engine itself (``EngineRegistry.get_parameters_schema``) so
    in-memory adjustments such as wimusim's 22-link skeleton apply; falls back
    to ``engines/<engine_name>/PARAMETERS.json`` when the engine cannot be
    loaded, and always reads the file when ``engines_dir`` is given.

    Args:
        engine_name: e.g. "mgipsim", "pulse", "neuromotion", "virtualhome", "wimusim".
        engines_dir: override for the root engines/ directory (defaults to
            ``<repo_root>/engines``). Mainly for tests.

    Raises:
        FileNotFoundError if the PARAMETERS.json does not exist.
    """
    raw = _engine_provided_schema(engine_name) if engines_dir is None else None
    if raw is None:
        if engines_dir is None:
            # engines/ is a sibling of agents/
            engines_dir = Path(__file__).resolve().parents[3] / "engines"
        path = Path(engines_dir) / engine_name / "PARAMETERS.json"
        if not path.exists():
            raise FileNotFoundError(f"PARAMETERS.json not found for engine '{engine_name}' at {path}")

        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)

    params_raw = raw.get("parameters", {})
    parameters = {name: _parse_param(name, spec) for name, spec in params_raw.items()}

    return EngineSchema(
        engine=raw.get("engine", engine_name),
        version=str(raw.get("version", "")),
        modality=str(raw.get("modality", "")),
        description=str(raw.get("description", "")),
        modality_description=str(raw.get("modality_description", "")),
        routing_hints=dict(raw.get("routing_hints") or {}),
        cohort_paths=raw.get("cohort_paths"),
        parameters=parameters,
    )
