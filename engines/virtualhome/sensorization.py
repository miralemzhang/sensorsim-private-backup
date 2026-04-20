"""
Sensorization layer: derives ambient sensor events from execution traces.

Bridges VirtualHome-style action traces to real-world ambient sensor datasets
(e.g. CASAS Smart Home). Three observation types:

  1. Motion / PIR -- binary ON/OFF per room, with realistic cooldown
  2. Door / contact -- state transitions (OPEN/CLOSE) on doors, fridge, cabinets
  3. Device / appliance -- state transitions (ON/OFF) for switches and appliances

Each event has a sensor_id, a state value, and a timestamp -- matching the
format of real smart-home datasets.
"""

from __future__ import annotations

import logging
from collections import defaultdict

from .schema import (
    AmbientSensorTrace,
    ExecutionTrace,
    SensorConfig,
    SensorEvent,
)

logger = logging.getLogger(__name__)


DOOR_OBJECTS = {
    "door", "front_door", "fridge", "microwave", "cabinet",
    "oven", "closet", "dishwasher",
}

DEVICE_OBJECTS = {
    "light", "tv", "microwave", "faucet", "kettle", "stove",
    "oven", "washing_machine", "dishwasher", "computer", "lamp",
    "light_switch",
}

OPEN_VERBS = {"open"}
CLOSE_VERBS = {"close"}
ON_VERBS = {"switchon"}
OFF_VERBS = {"switchoff"}

NON_SENSOR_ROOMS = {"outside"}

DEFAULT_PIR_COOLDOWN_SEC = 15.0
DEFAULT_PIR_OFF_DELAY_SEC = 30.0


def _generate_motion_events(
    trace: ExecutionTrace,
    cooldown_sec: float = DEFAULT_PIR_COOLDOWN_SEC,
    off_delay_sec: float = DEFAULT_PIR_OFF_DELAY_SEC,
) -> list[SensorEvent]:
    room_intervals: dict[str, list[tuple[float, float]]] = defaultdict(list)

    for te in trace.events:
        room = te.room or te.action.room
        if not room or room in NON_SENSOR_ROOMS:
            continue
        room_intervals[room].append((te.start_time, te.end_time))

    events: list[SensorEvent] = []

    for room, intervals in room_intervals.items():
        intervals.sort()
        sensor_id = f"M_{room}"

        merged: list[tuple[float, float]] = []
        for start, end in intervals:
            if merged and start <= merged[-1][1] + cooldown_sec:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))

        for occ_start, occ_end in merged:
            events.append(SensorEvent(
                timestamp=occ_start,
                sensor_type="motion",
                sensor_id=sensor_id,
                room=room,
                event_type="ON",
                value=1,
            ))
            events.append(SensorEvent(
                timestamp=occ_end + off_delay_sec,
                sensor_type="motion",
                sensor_id=sensor_id,
                room=room,
                event_type="OFF",
                value=0,
            ))

    return events


def _generate_door_events(trace: ExecutionTrace) -> list[SensorEvent]:
    events: list[SensorEvent] = []

    for te in trace.events:
        room = te.room or te.action.room
        obj = te.action.object_name
        verb = te.action.verb

        if obj not in DOOR_OBJECTS:
            continue

        sensor_id = f"D_{obj}_{room}"

        if verb in OPEN_VERBS:
            events.append(SensorEvent(
                timestamp=te.start_time,
                sensor_type="door",
                sensor_id=sensor_id,
                room=room,
                object_name=obj,
                event_type="OPEN",
                value=1,
            ))
        elif verb in CLOSE_VERBS:
            events.append(SensorEvent(
                timestamp=te.start_time,
                sensor_type="door",
                sensor_id=sensor_id,
                room=room,
                object_name=obj,
                event_type="CLOSE",
                value=0,
            ))

    return events


def _generate_device_events(trace: ExecutionTrace) -> list[SensorEvent]:
    events: list[SensorEvent] = []

    for te in trace.events:
        room = te.room or te.action.room
        obj = te.action.object_name
        verb = te.action.verb

        if obj not in DEVICE_OBJECTS:
            continue

        sensor_id = f"A_{obj}_{room}"

        if verb in ON_VERBS:
            events.append(SensorEvent(
                timestamp=te.start_time,
                sensor_type="device",
                sensor_id=sensor_id,
                room=room,
                object_name=obj,
                event_type="ON",
                value=1,
            ))
        elif verb in OFF_VERBS:
            events.append(SensorEvent(
                timestamp=te.start_time,
                sensor_type="device",
                sensor_id=sensor_id,
                room=room,
                object_name=obj,
                event_type="OFF",
                value=0,
            ))

    return events


def sensorize(
    trace: ExecutionTrace,
    config: SensorConfig | None = None,
    pir_cooldown_sec: float = DEFAULT_PIR_COOLDOWN_SEC,
    pir_off_delay_sec: float = DEFAULT_PIR_OFF_DELAY_SEC,
) -> AmbientSensorTrace:
    """Convert an execution trace into ambient sensor observations."""
    if config is None:
        config = SensorConfig()

    events: list[SensorEvent] = []

    if config.motion:
        events.extend(_generate_motion_events(trace, pir_cooldown_sec, pir_off_delay_sec))
    if config.door:
        events.extend(_generate_door_events(trace))
    if config.device:
        events.extend(_generate_device_events(trace))

    events.sort(key=lambda e: e.timestamp)

    sensor_trace = AmbientSensorTrace(
        events=events,
        metadata={
            "source_backend": trace.metadata.get("backend", "unknown"),
            "pir_cooldown_sec": pir_cooldown_sec,
            "pir_off_delay_sec": pir_off_delay_sec,
            "modalities": {
                "motion": config.motion,
                "door": config.door,
                "device": config.device,
            },
        },
    )
    logger.info(
        "Sensorization produced %d observations (motion=%d, door=%d, device=%d).",
        len(events),
        sum(1 for e in events if e.sensor_type == "motion"),
        sum(1 for e in events if e.sensor_type == "door"),
        sum(1 for e in events if e.sensor_type == "device"),
    )
    return sensor_trace
