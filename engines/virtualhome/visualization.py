"""Visualization for ambient sensor traces.

Produces an event-timeline plot and a text summary of sensor activity.
Events are rendered as sensor observations: PIR ON/OFF spans, contact-state
changes, and device activations.
"""

from __future__ import annotations

import logging
from pathlib import Path

import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

from .schema import AmbientSensorTrace

logger = logging.getLogger(__name__)


def generate_summary(trace: AmbientSensorTrace, label: str | None = None) -> dict[str, object]:
    """Compute summary statistics from an ambient sensor trace."""
    events = trace.events
    if not events:
        return {"label": label, "total_events": 0}

    motion_events = [e for e in events if e.sensor_type == "motion"]
    door_events = [e for e in events if e.sensor_type == "door"]
    device_events = [e for e in events if e.sensor_type == "device"]

    motion_on = [e for e in motion_events if e.event_type == "ON"]
    device_on = [e for e in device_events if e.event_type == "ON"]
    device_off = [e for e in device_events if e.event_type == "OFF"]

    kitchen_duration = _pir_on_duration(motion_events, room="kitchen")

    t_min = events[0].timestamp
    t_max = events[-1].timestamp
    total_span = t_max - t_min

    all_on_duration = _total_pir_on_duration(motion_events)
    total_inactivity = max(0.0, total_span - all_on_duration)

    rooms_visited = sorted({e.room for e in motion_on if e.room})

    return {
        "label": label,
        "total_events": len(events),
        "motion_observations": len(motion_events),
        "door_observations": len(door_events),
        "device_observations": len(device_events),
        "room_activations": len(motion_on),
        "rooms_visited": rooms_visited,
        "device_activations": len(device_on),
        "device_deactivations": len(device_off),
        "kitchen_activity_sec": round(kitchen_duration, 1),
        "total_inactivity_sec": round(total_inactivity, 1),
        "scenario_span_sec": round(total_span, 1),
    }


def _pir_on_duration(motion_events: list, room: str) -> float:
    room_events = sorted(
        [e for e in motion_events if e.room == room],
        key=lambda e: e.timestamp,
    )
    total = 0.0
    on_time = None
    for e in room_events:
        if e.event_type == "ON":
            on_time = e.timestamp
        elif e.event_type == "OFF" and on_time is not None:
            total += e.timestamp - on_time
            on_time = None
    return total


def _total_pir_on_duration(motion_events: list) -> float:
    intervals: list[tuple[float, float]] = []
    by_sensor: dict[str, list] = {}
    for e in motion_events:
        by_sensor.setdefault(e.sensor_id, []).append(e)

    for evts in by_sensor.values():
        evts_sorted = sorted(evts, key=lambda e: e.timestamp)
        on_time = None
        for e in evts_sorted:
            if e.event_type == "ON":
                on_time = e.timestamp
            elif e.event_type == "OFF" and on_time is not None:
                intervals.append((on_time, e.timestamp))
                on_time = None

    if not intervals:
        return 0.0

    intervals.sort()
    merged = [intervals[0]]
    for start, end in intervals[1:]:
        if start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return sum(end - start for start, end in merged)


def print_summary(summary: dict[str, object]) -> str:
    label = summary.get("label") or "ambient sensor trace"
    lines = [
        f"=== Ambient Sensor Summary: {label} ===",
        f"  Total observations:     {summary.get('total_events', 0)}",
        f"  Motion (PIR):           {summary.get('motion_observations', 0)}",
        f"  Door / contact:         {summary.get('door_observations', 0)}",
        f"  Device / appliance:     {summary.get('device_observations', 0)}",
        f"  Room activations (ON):  {summary.get('room_activations', 0)}",
        f"  Rooms visited:          {', '.join(summary.get('rooms_visited', []))}",
        f"  Device activations:     {summary.get('device_activations', 0)}",
        f"  Kitchen activity:       {summary.get('kitchen_activity_sec', 0):.0f}s",
        f"  Total inactivity:       {summary.get('total_inactivity_sec', 0):.0f}s",
        f"  Scenario span:          {summary.get('scenario_span_sec', 0):.0f}s",
    ]
    text = "\n".join(lines)
    print(text)
    return text


# Row definitions: (sensor_type, match_key, label).
# For motion rows match_key is the room; for door/device rows it's object_name.
DEFAULT_ROWS = [
    ("motion", "bedroom",     "PIR Bedroom"),
    ("motion", "bathroom",    "PIR Bathroom"),
    ("motion", "kitchen",     "PIR Kitchen"),
    ("motion", "living_room", "PIR Living room"),
    ("motion", "livingroom",  "PIR Living room"),
    ("motion", "hallway",     "PIR Hallway"),
    ("motion", "entrance",    "PIR Entrance"),
    ("door",   "front_door",  "Contact: Front door"),
    ("door",   "door",        "Contact: Door"),
    ("door",   "fridge",      "Contact: Fridge"),
    ("door",   "cabinet",     "Contact: Cabinet"),
    ("door",   "microwave",   "Contact: Microwave"),
    ("door",   "oven",        "Contact: Oven"),
    ("door",   "closet",      "Contact: Closet"),
    ("door",   "dishwasher",  "Contact: Dishwasher"),
    ("device", "light",       "Appliance: Light"),
    ("device", "lamp",        "Appliance: Lamp"),
    ("device", "tv",          "Appliance: TV"),
    ("device", "computer",    "Appliance: Computer"),
    ("device", "faucet",      "Appliance: Faucet"),
    ("device", "kettle",      "Appliance: Kettle"),
    ("device", "stove",       "Appliance: Stove"),
    ("device", "microwave",   "Appliance: Microwave"),
    ("device", "oven",        "Appliance: Oven"),
    ("device", "dishwasher",  "Appliance: Dishwasher"),
]

COLORS = {
    "motion": "#4CAF50",
    "door":   "#FF9800",
    "device": "#2196F3",
}


def _fmt_time(t: float, _pos: object = None) -> str:
    """Format seconds-since-midnight as HH:MM (wraps at 24h)."""
    t = t % 86400
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    return f"{h:02d}:{m:02d}"


def plot_timeline(
    trace: AmbientSensorTrace,
    output_path: str | Path | None = None,
    title: str | None = None,
    figsize: tuple[float, float] = (16, 8),
    time_offset_s: float = 0.0,
) -> None:
    """Plot a sensor-observation timeline.

    Motion rows show ON/OFF spans (shaded bars).
    Door and device rows show state-change markers.

    Args:
        trace: Sensor trace to plot.
        output_path: If given, save figure to this path.
        title: Plot title override.
        figsize: Figure size.
        time_offset_s: Add this many seconds to every timestamp before plotting.
            Use to map a script that starts at t=0 into a wall-clock time of
            day (e.g. 8 * 3600 = 28800 to start the activity at 08:00).
    """
    raw_events = trace.events
    if not raw_events:
        logger.warning("No events to plot.")
        return

    # Apply offset for time-of-day formatting; keep original objects untouched.
    events = [
        type(e)(
            timestamp=e.timestamp + time_offset_s,
            sensor_type=e.sensor_type,
            sensor_id=e.sensor_id,
            event_type=e.event_type,
            value=e.value,
            room=e.room,
            object_name=e.object_name,
        )
        for e in raw_events
    ]

    t_min = min(e.timestamp for e in events)
    t_max = max(e.timestamp for e in events)

    row_labels: list[str] = []
    row_data: list[list[tuple[float, str]]] = []
    row_types: list[str] = []
    seen_labels: set[str] = set()

    for sensor_type, match_key, label in DEFAULT_ROWS:
        if sensor_type == "motion":
            matching = [
                (e.timestamp, e.event_type)
                for e in events
                if e.sensor_type == "motion" and e.room == match_key
            ]
        else:
            matching = [
                (e.timestamp, e.event_type)
                for e in events
                if e.sensor_type == sensor_type and e.object_name == match_key
            ]
        if matching and label not in seen_labels:
            row_labels.append(label)
            row_data.append(matching)
            row_types.append(sensor_type)
            seen_labels.add(label)

    if not row_labels:
        logger.warning("No events matched the default row definitions.")
        return

    n_rows = len(row_labels)
    fig, ax = plt.subplots(figsize=figsize)

    for i, (label, evts, stype) in enumerate(zip(row_labels, row_data, row_types)):
        y = n_rows - 1 - i
        color = COLORS.get(stype, "#999")
        if stype == "motion":
            on_time = None
            for t, et in sorted(evts):
                if et == "ON":
                    on_time = t
                elif et == "OFF" and on_time is not None:
                    ax.barh(y, t - on_time, left=on_time, height=0.6,
                            color=color, alpha=0.5, zorder=2,
                            edgecolor=color, linewidth=0.5)
                    on_time = None
        else:
            for t, et in evts:
                marker = "^" if et in ("ON", "OPEN") else "v"
                ax.scatter([t], [y], marker=marker, s=80, color=color, zorder=3,
                           edgecolors="black", linewidths=0.5)

    ax.set_yticks(range(n_rows))
    ax.set_yticklabels(list(reversed(row_labels)), fontsize=9)
    ax.xaxis.set_major_formatter(FuncFormatter(_fmt_time))
    span = max(60.0, t_max - t_min)
    ax.set_xlim(t_min - span * 0.03, t_max + span * 0.03)
    ax.set_xlabel("Time of day", fontsize=11)
    ax.set_title(title or "Ambient Sensor Observations", fontsize=13)
    ax.grid(axis="x", alpha=0.3)

    patches = [
        mpatches.Patch(color=COLORS["motion"], alpha=0.5, label="PIR Motion (ON span)"),
        mpatches.Patch(color=COLORS["door"], label="Door / Contact"),
        mpatches.Patch(color=COLORS["device"], label="Device / Appliance"),
    ]
    ax.legend(handles=patches, loc="upper right", fontsize=9)

    plt.tight_layout()

    if output_path:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, dpi=150, bbox_inches="tight")
        logger.info("Timeline saved to %s", output_path)
        print(f"Timeline saved to {output_path}")

    plt.close(fig)


def trace_from_json(path: str | Path) -> AmbientSensorTrace:
    """Reconstruct an AmbientSensorTrace from a SimulationResult JSON written
    by VirtualHomeEngine. The original event list is stored under
    metadata.sensor_events."""
    import json

    from .schema import SensorEvent

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    raw_events = data.get("metadata", {}).get("sensor_events", [])
    events = [
        SensorEvent(
            timestamp=float(ev["timestamp"]),
            sensor_type=ev["sensor_type"],
            sensor_id=ev["sensor_id"],
            event_type=ev["event_type"],
            value=int(ev.get("value", 0)),
            room=ev.get("room"),
            object_name=ev.get("object_name"),
        )
        for ev in raw_events
    ]
    return AmbientSensorTrace(
        events=events,
        metadata=data.get("metadata", {}),
    )
