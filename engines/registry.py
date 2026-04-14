"""EngineRegistry for discovering and dispatching simulation engines."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .base import BaseEngine, SimulationResult


@dataclass
class SimulationRequest:
    """Unified request format -- the contract between simulation agent and engine."""

    # Routing
    engine: str  # "neuromotion" | "pulse" | "mgipsim"

    # Parameters
    params: dict[str, Any]

    # Provenance
    narrative: str = ""
    output_dir: str | None = None
    output_format: str = "json"
    run_post_processor: bool = False
    post_processor_narrative: str = ""

    def to_dict(self) -> dict:
        return {
            "engine": self.engine,
            "params": self.params,
            "narrative": self.narrative,
            "output_dir": self.output_dir,
            "output_format": self.output_format,
            "run_post_processor": self.run_post_processor,
            "post_processor_narrative": self.post_processor_narrative,
        }

    @classmethod
    def from_dict(cls, d: dict) -> SimulationRequest:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    @classmethod
    def from_json_file(cls, path: str) -> SimulationRequest:
        import json
        with open(path) as f:
            return cls.from_dict(json.load(f))


@dataclass
class MultiSimulationRequest:
    """Orchestrate multiple engines for a single scenario."""
    narrative: str
    requests: list[SimulationRequest]
    output_dir: str | None = None

    def run_all(self, registry: type[EngineRegistry]) -> list[SimulationResult]:
        results = []
        for req in self.requests:
            req.output_dir = req.output_dir or self.output_dir
            result = registry.run_request(req)
            results.append(result)
        return results


class EngineRegistry:
    """Central registry for discovering and dispatching engines."""

    _engines: dict[str, type[BaseEngine]] = {}

    @classmethod
    def register(cls, engine_cls: type[BaseEngine]) -> type[BaseEngine]:
        """Decorator to register an engine class."""
        instance = engine_cls()
        cls._engines[instance.name] = engine_cls
        return engine_cls

    @classmethod
    def get(cls, name: str) -> BaseEngine:
        """Get engine instance by name."""
        if name not in cls._engines:
            raise KeyError(f"Unknown engine: {name}. Available: {list(cls._engines)}")
        return cls._engines[name]()

    @classmethod
    def list_engines(cls) -> list[dict]:
        """List all registered engines with metadata."""
        result = []
        for name, engine_cls in cls._engines.items():
            e = engine_cls()
            result.append({
                "name": e.name,
                "modality": e.modality,
                "description": e.description,
                "version": e.version,
            })
        return result

    @classmethod
    def run(cls, engine_name: str, params: dict, **kwargs) -> SimulationResult:
        """Shortcut: get engine by name, run simulation."""
        engine = cls.get(engine_name)
        return engine.run(params, **kwargs)

    @classmethod
    def run_request(cls, request: SimulationRequest) -> SimulationResult:
        """Execute a SimulationRequest. Single entry point for agent -> engine."""
        engine = cls.get(request.engine)
        result = engine.run(
            params=request.params,
            output_dir=request.output_dir,
            output_format=request.output_format,
            extra_metadata={"narrative": request.narrative} if request.narrative else None,
        )
        return result

    @classmethod
    def get_parameters_schema(cls, engine_name: str) -> dict:
        """Return PARAMETERS.json for the given engine."""
        engine = cls.get(engine_name)
        return engine.get_parameters_schema()

    @classmethod
    def get_all_schemas(cls) -> dict[str, dict]:
        """Return all engines' PARAMETERS.json -- for agent context building."""
        return {
            name: cls.get_parameters_schema(name)
            for name in cls._engines
        }


def suggest_engines(narrative: str, registry: type[EngineRegistry] = EngineRegistry) -> list[dict]:
    """Score each engine by keyword overlap with the narrative."""
    narrative_lower = narrative.lower()
    scores = []
    for schema in registry.get_all_schemas().values():
        hints = schema.get("routing_hints", {})
        keywords = hints.get("keywords", [])
        score = sum(1 for kw in keywords if kw.lower() in narrative_lower)
        scores.append({
            "engine": schema["engine"],
            "modality": schema["modality"],
            "score": score,
            "matched": [kw for kw in keywords if kw.lower() in narrative_lower],
        })
    return sorted(scores, key=lambda x: -x["score"])


def build_simulation_agent_context(engine_name: str) -> str:
    """Build the parameter schema context for the simulation agent's prompt."""
    schema = EngineRegistry.get_parameters_schema(engine_name)

    context = f"""You are generating simulation parameters for the {schema['engine']} engine.
Modality: {schema['modality']} -- {schema.get('modality_description', '')}

You must output a JSON object with a "params" key containing ONLY parameters
listed below. Each parameter has a type, valid range, and semantic role.

PARAMETER SCHEMA:
"""
    for name, spec in schema["parameters"].items():
        priority = spec.get("priority", "advanced")
        context += f"\n  {name} ({spec['type']}, {priority}):"
        context += f"\n    {spec['description']}"
        if "range" in spec:
            context += f"\n    Range: {spec['range']} {spec.get('unit', '')}"
        if "options" in spec:
            context += f"\n    Options: {spec['options']}"
        if "default" in spec:
            context += f"\n    Default: {spec['default']}"
        if "agent_hint" in spec:
            context += f"\n    Hint: {spec['agent_hint']}"
        if "depends_on" in spec:
            context += f"\n    Active when: {spec['depends_on']}"

    context += """

RULES:
1. Set ALL "always_set" parameters explicitly.
2. Set "set_if_mentioned" parameters ONLY if the narrative implies them.
3. Leave "advanced" parameters at defaults unless the narrative specifically requires them.
4. Respect type, range, and option constraints exactly.
5. For array[object] parameters (conditions, timed_actions), follow the item_schema.
6. Output valid JSON only. No comments, no trailing commas.
"""
    return context
