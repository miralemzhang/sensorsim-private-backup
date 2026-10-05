"""Tool abstract base class adapted from nanobot."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any


class Tool(ABC):
    """Abstract base for all agent tools."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def parameters(self) -> dict[str, Any]: ...

    @abstractmethod
    async def execute(self, **kwargs: Any) -> str: ...

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Schema-driven type casting for LLM-provided params."""
        schema_props = self.parameters.get("properties", {})
        casted = {}
        for key, value in params.items():
            prop_schema = schema_props.get(key, {})
            casted[key] = self._cast_value(value, prop_schema)
        return casted

    def _cast_value(self, value: Any, schema: dict) -> Any:
        target_type = schema.get("type")
        if value is None:
            return value
        if target_type == "integer":
            try:
                return int(value)
            except (ValueError, TypeError):
                return value
        if target_type == "number":
            try:
                return float(value)
            except (ValueError, TypeError):
                return value
        if target_type == "boolean":
            if isinstance(value, str):
                return value.lower() in ("true", "yes", "1")
            return bool(value)
        if target_type == "object" and isinstance(value, str):
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return value
        if target_type == "array" and isinstance(value, str):
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return value
        return value

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """Basic parameter validation. Returns list of error strings."""
        errors = []
        required = self.parameters.get("required", [])
        props = self.parameters.get("properties", {}) if isinstance(self.parameters, dict) else {}
        for r in required:
            if r not in params:
                desc = (props.get(r) or {}).get("description") if isinstance(props.get(r), dict) else None
                errors.append(f"Missing required parameter: {r}" + (f" — {desc}" if desc else ""))
        return errors

    def to_schema(self) -> dict[str, Any]:
        """Convert to OpenAI function-calling schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }
