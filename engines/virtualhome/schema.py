"""Backend-agnostic dataclasses shared by adapter + sensorization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Action:
    verb: str
    object_name: str | None = None
    room: str | None = None


@dataclass
class TraceEvent:
    action: Action
    start_time: float
    end_time: float
    room: str | None = None
    success: bool = True
    info: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionTrace:
    events: list[TraceEvent] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SensorEvent:
    timestamp: float
    sensor_type: str       # "motion" | "door" | "device"
    sensor_id: str
    event_type: str        # "ON" | "OFF" | "OPEN" | "CLOSE"
    value: int             # 0 or 1
    room: str | None = None
    object_name: str | None = None


@dataclass
class AmbientSensorTrace:
    events: list[SensorEvent] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SensorConfig:
    motion: bool = True
    door: bool = True
    device: bool = True
