"""VirtualHomeEngine -- BaseEngine wrapper for the VH evolving_graph simulator
plus an ambient-sensor sensorization layer."""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

from .adapter import to_execution_trace
from .scenes import get_scene
from .schema import AmbientSensorTrace, SensorConfig
from .script_grammar import validate_script
from .sensorization import (
    DEFAULT_PIR_COOLDOWN_SEC,
    DEFAULT_PIR_OFF_DELAY_SEC,
    sensorize,
)

logger = logging.getLogger(__name__)

ENGINE_DIR = Path(__file__).resolve().parent
# We import `evolving_graph` directly rather than going through the upstream
# `virtualhome` package, because that package's __init__.py hard-codes
# sys.path[5] and eagerly imports the Unity-side module (which we don't have
# and don't need for the symbolic graph path). This is also how upstream's
# own demo/example.py imports it.
VENDORED_VH_SIMULATION = ENGINE_DIR / "virtualhome" / "virtualhome" / "simulation"


def _ensure_virtualhome_imports() -> None:
    """Expose the vendored upstream `evolving_graph` subpackage on sys.path.

    Mirrors `engines/wimusim/engine.py:18` -- we don't install upstream as a
    pip package because its setup.py pins (tqdm==4.66.3, plotly==3.10.0,
    networkx==2.3) collide with SensorSim's existing pins. The evolving_graph
    code only needs networkx (already in our deps) at runtime.
    """
    p = str(VENDORED_VH_SIMULATION)
    if p not in sys.path:
        sys.path.insert(0, p)


def _resample_to_grid(
    sensor_trace: AmbientSensorTrace,
    duration_s: float,
    sample_hz: float,
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Convert an AmbientSensorTrace (sparse events) to per-sensor binary
    time series sampled at sample_hz over [0, duration_s].

    For each sensor_id, we walk the events in time order, holding the last
    state value across samples until the next event flips it. Initial state
    is 0 (sensor inactive at t=0).
    """
    if duration_s <= 0:
        duration_s = 1.0
    n_samples = max(2, int(round(duration_s * sample_hz)) + 1)
    time_grid = np.linspace(0.0, duration_s, n_samples)

    sensor_ids = sorted({e.sensor_id for e in sensor_trace.events})
    signals: dict[str, np.ndarray] = {
        sid: np.zeros(n_samples, dtype=np.uint8) for sid in sensor_ids
    }

    # Group events by sensor_id; within each, iterate in timestamp order and
    # write the held value into the appropriate slice of the grid.
    by_sensor: dict[str, list] = {sid: [] for sid in sensor_ids}
    for ev in sensor_trace.events:
        by_sensor[ev.sensor_id].append(ev)
    for sid in sensor_ids:
        by_sensor[sid].sort(key=lambda e: e.timestamp)

    dt = duration_s / (n_samples - 1) if n_samples > 1 else 1.0

    for sid, evs in by_sensor.items():
        cur = 0
        cursor_idx = 0
        for ev in evs:
            target_idx = int(round(ev.timestamp / dt))
            target_idx = max(0, min(n_samples, target_idx))
            if target_idx > cursor_idx:
                signals[sid][cursor_idx:target_idx] = cur
            cur = int(ev.value)
            cursor_idx = target_idx
        if cursor_idx < n_samples:
            signals[sid][cursor_idx:] = cur

    return time_grid, signals


# Accepts both legacy '<class> (k)' and the bare 'class (k)' form that
# LLM agents tend to emit. Always rewrites to the '<class> (resolved_id)'
# form expected by upstream evolving_graph's parse_script_line, whose
# patt_params regex requires the angle brackets.
_SCRIPT_LINE_RE = re.compile(r"<?\s*([A-Za-z_]\w*)\s*>?\s*\(\s*(\d+)\s*\)")


def _resolve_script_ids(script_lines: list[str], graph_dict: dict[str, Any]) -> list[str]:
    """Rewrite '<fridge> (1)' -> '<fridge> (30)' using actual node IDs.

    VH's ScriptExecutor.execute() uses instance_selection=True, which treats
    the (k) as a literal node id rather than a per-class instance counter.
    Requiring the agent to know real node IDs is awful UX, so we accept the
    natural (1)=first-instance convention and resolve here.
    """
    name_to_ids: dict[str, list[int]] = {}
    for n in graph_dict.get("nodes", []):
        name_to_ids.setdefault(n["class_name"], []).append(n["id"])

    resolved: list[str] = []
    for raw in script_lines:
        def _repl(m: re.Match) -> str:
            cls = m.group(1).strip().lower().replace(" ", "_")
            k = int(m.group(2))
            ids = name_to_ids.get(cls, [])
            if not ids:
                raise ValueError(
                    f"Object class {cls!r} referenced in script is not in the scene "
                    f"(line: {raw!r}). Available classes: {sorted(name_to_ids)}"
                )
            if k < 1 or k > len(ids):
                raise ValueError(
                    f"Instance index ({k}) out of range for class {cls!r} "
                    f"(only {len(ids)} present in scene; line: {raw!r})"
                )
            return f"<{cls}> ({ids[k - 1]})"

        resolved.append(_SCRIPT_LINE_RE.sub(_repl, raw))
    return resolved


def _events_to_jsonable(sensor_trace: AmbientSensorTrace) -> list[dict]:
    return [
        {
            "timestamp": e.timestamp,
            "sensor_type": e.sensor_type,
            "sensor_id": e.sensor_id,
            "event_type": e.event_type,
            "value": e.value,
            "room": e.room,
            "object_name": e.object_name,
        }
        for e in sensor_trace.events
    ]


@EngineRegistry.register
class VirtualHomeEngine(BaseEngine):
    """Symbolic VirtualHome scene + ambient-sensor sensorization."""

    @property
    def name(self) -> str:
        return "virtualhome"

    @property
    def version(self) -> str:
        return "0.1.0"

    @property
    def modality(self) -> str:
        return "household_activity"

    @property
    def description(self) -> str:
        return (
            "VirtualHome evolving_graph simulator + smart-home sensorization "
            "(PIR motion, door/contact, appliance state)."
        )

    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        _ensure_virtualhome_imports()

        # ---- Imports deferred until simulate() runs (see _ensure_*).
        from evolving_graph import utils as vh_utils
        from evolving_graph.environment import EnvironmentGraph
        from evolving_graph.execution import ScriptExecutor
        from evolving_graph.scripts import read_script_from_list_string

        # ---- Pull params with defaults.
        scene_name: str | None = params.get("scene", "apartment")
        custom_graph: dict | None = params.get("custom_graph")
        script_lines: list[str] = list(params.get("script") or [])
        verb_durations: dict[str, float] = params.get("verb_durations") or {}
        sample_hz: float = float(params.get("signal_sample_hz", 1.0))
        pir_cooldown: float = float(params.get("pir_cooldown_sec", DEFAULT_PIR_COOLDOWN_SEC))
        pir_off_delay: float = float(params.get("pir_off_delay_sec", DEFAULT_PIR_OFF_DELAY_SEC))
        enabled = set(params.get("enabled_sensor_types") or ["motion", "door", "device"])
        total_duration_cap: float | None = params.get("total_duration_s")
        instrumented_rooms = set(params.get("instrumented_rooms") or [])
        instrumented_objects = set(params.get("instrumented_objects") or [])

        # ---- Build initial graph, resolve <class>(k) -> <class>(node_id), execute.
        graph_dict = custom_graph if custom_graph is not None else get_scene(scene_name)

        # ---- Validate the script up-front for clearer agent feedback. Pass
        # the resolved graph's class_names so hallucinated objects (chair,
        # bed, toilet, food, …) are flagged here rather than failing later
        # inside VH's ScriptExecutor with a less actionable error.
        from .script_grammar import class_names_from_graph
        whitelist = class_names_from_graph(graph_dict)
        problems = validate_script(script_lines, known_class_names=whitelist)
        if problems:
            raise ValueError("Script validation failed:\n  - " + "\n  - ".join(problems))
        resolved_lines = _resolve_script_ids(script_lines, graph_dict)
        graph = EnvironmentGraph(graph_dict)
        name_equivalence = vh_utils.load_name_equivalence()
        executor = ScriptExecutor(graph, name_equivalence)
        script = read_script_from_list_string(resolved_lines)
        success, _final_state, graph_state_list = executor.execute(script)

        if not success:
            logger.warning(
                "VH executor reported failure: %s", executor.info.get_error_string()
            )

        # ---- Adapt -> sensorize -> resample.
        trace = to_execution_trace(
            script,
            graph_state_list,
            success=success,
            verb_durations=verb_durations,
        )

        # Optionally restrict which rooms/objects produce sensor events.
        if instrumented_rooms or instrumented_objects:
            filtered_events = []
            for te in trace.events:
                room_ok = (not instrumented_rooms) or (te.room in instrumented_rooms)
                obj_ok = (not instrumented_objects) or (te.action.object_name in instrumented_objects)
                if room_ok and obj_ok:
                    filtered_events.append(te)
            trace.events = filtered_events

        sensor_config = SensorConfig(
            motion="motion" in enabled,
            door="door" in enabled,
            device="device" in enabled,
        )
        sensor_trace = sensorize(
            trace,
            config=sensor_config,
            pir_cooldown_sec=pir_cooldown,
            pir_off_delay_sec=pir_off_delay,
        )

        duration_s = trace.metadata.get("duration_s", 0.0)
        if total_duration_cap is not None:
            duration_s = min(float(total_duration_cap), duration_s) if duration_s > 0 else float(total_duration_cap)
        # Always extend a bit so PIR OFF events at the end are captured.
        duration_s = max(duration_s, max((e.timestamp for e in sensor_trace.events), default=0.0))
        # Defense-in-depth: clamp to a minimum of 5 s so a sub-second sim doesn't
        # produce a single-sample useless trace if it slipped past pre-sample
        # validation (cf. _validate_virtualhome_consistency in pipeline/sample.py).
        duration_s = max(duration_s, 5.0)
        time_grid, signals = _resample_to_grid(sensor_trace, duration_s, sample_hz)

        return SimulationResult(
            signals=signals,
            time=time_grid,
            metadata={
                "scene": scene_name,
                "executor_success": success,
                "executor_error": executor.info.get_error_string(),
                "sensor_events": _events_to_jsonable(sensor_trace),
                "execution_trace": [
                    {
                        "verb": te.action.verb,
                        "object_name": te.action.object_name,
                        "room": te.room,
                        "start_time": te.start_time,
                        "end_time": te.end_time,
                        "success": te.success,
                    }
                    for te in trace.events
                ],
                "sensor_modalities": sensor_trace.metadata.get("modalities", {}),
            },
            simulation_config={
                "signal_sample_hz": sample_hz,
                "pir_cooldown_sec": pir_cooldown,
                "pir_off_delay_sec": pir_off_delay,
                "duration_s": duration_s,
            },
            parameters_used=params,
            engine_name=self.name,
            engine_version=self.version,
        )
