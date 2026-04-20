"""Adapter: VirtualHome script execution -> backend-agnostic ExecutionTrace.

This is the only module that knows about VH's graph_state_list format. The
sensorization layer downstream consumes the resulting ExecutionTrace and is
backend-agnostic.
"""

from __future__ import annotations

import logging
from typing import Any

from .schema import Action, ExecutionTrace, TraceEvent
from .script_grammar import normalize_verb, verb_duration

logger = logging.getLogger(__name__)


def _character_room(graph_state: dict[str, Any], char_id: int = 1) -> str | None:
    """Look up the character's room in a dict-form graph snapshot."""
    nodes_by_id = {n["id"]: n for n in graph_state.get("nodes", [])}
    for edge in graph_state.get("edges", []):
        if (
            edge.get("from_id") == char_id
            and edge.get("relation_type") == "INSIDE"
            and edge.get("to_id") in nodes_by_id
            and nodes_by_id[edge["to_id"]].get("category") == "Rooms"
        ):
            return nodes_by_id[edge["to_id"]].get("class_name")
    return None


def _script_line_action(script_line, room: str | None) -> Action:
    verb = normalize_verb(script_line.action.name)
    obj = script_line.object()
    obj_name = obj.name if obj is not None else None
    return Action(verb=verb, object_name=obj_name, room=room)


def to_execution_trace(
    script,
    graph_state_list: list[dict[str, Any]],
    success: bool,
    *,
    verb_durations: dict[str, float] | None = None,
    char_id: int = 1,
    start_time_s: float = 0.0,
    backend: str = "virtualhome",
) -> ExecutionTrace:
    """Build an ExecutionTrace from VH's executor output.

    Parameters
    ----------
    script : virtualhome.simulation.evolving_graph.scripts.Script
        Parsed script (has __len__ and __getitem__ for ScriptLine).
    graph_state_list : list[dict]
        Per-step dict-form snapshots from ScriptExecutor.execute(...).
        Length is len(script) + 1 on success (one snapshot before each step
        plus a final one) or up to len(script) on early failure.
    success : bool
        Whether ScriptExecutor.execute returned success=True.
    verb_durations : dict[str, float] | None
        Per-verb duration overrides in seconds.
    char_id : int
        Node id of the character used to infer the active room.
    start_time_s : float
        Cumulative timestamp offset for the first event.
    backend : str
        Stored in trace.metadata for downstream provenance.
    """
    events: list[TraceEvent] = []
    cursor = float(start_time_s)
    n_states = len(graph_state_list)
    n_lines = len(script)

    for i in range(n_lines):
        script_line = script[i]
        verb = normalize_verb(script_line.action.name)
        duration = verb_duration(verb, verb_durations)

        # Pre-step snapshot tells us where the character was when the action
        # started; post-step tells us where it ended up. WALK changes rooms,
        # so we attribute it to the destination (post-step) room. All other
        # actions happen in the current (pre-step) room.
        pre_state = graph_state_list[i] if i < n_states else None
        post_state = graph_state_list[i + 1] if (i + 1) < n_states else pre_state

        pre_room = _character_room(pre_state, char_id) if pre_state else None
        post_room = _character_room(post_state, char_id) if post_state else pre_room

        room = post_room if verb in ("walk", "run") else (pre_room or post_room)

        # If this step failed, we still emit a trace event but mark it failed
        # and skip downstream steps (the executor stops on failure).
        step_failed = (not success) and (i + 1 >= n_states)

        events.append(TraceEvent(
            action=_script_line_action(script_line, room),
            start_time=cursor,
            end_time=cursor + duration,
            room=room,
            success=not step_failed,
            info={"line_index": i, "raw": str(script_line).rsplit(" [", 1)[0]},
        ))
        cursor += duration

        if step_failed:
            logger.info("VH executor stopped at line %d (%s); %d events emitted.",
                        i + 1, script_line, len(events))
            break

    return ExecutionTrace(
        events=events,
        metadata={
            "backend": backend,
            "script_length": n_lines,
            "executed_steps": len(events),
            "success": success,
            "duration_s": cursor - float(start_time_s),
        },
    )
