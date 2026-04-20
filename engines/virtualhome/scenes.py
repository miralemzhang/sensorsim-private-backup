"""Built-in default scene graphs.

VH's `dataset/example_graphs/` is downloaded separately via the upstream
helper_scripts/download_dataset.sh and is NOT present in our vendored clone.
We ship one minimal self-contained scene here so the engine works out of the
box. Users can pass `custom_graph` in params to override.

The graph_dict format matches what `EnvironmentGraph(graph_dict)` expects:
    nodes: [{id, class_name, category, properties, states}, ...]
    edges: [{from_id, to_id, relation_type}, ...]
"""

from __future__ import annotations

from typing import Any


def _node(nid, cls, category="", properties=None, states=None):
    return {
        "id": nid,
        "class_name": cls,
        "category": category,
        "properties": list(properties or []),
        "states": list(states or []),
    }


def _edge(src, dst, rel):
    return {"from_id": src, "to_id": dst, "relation_type": rel}


def apartment_scene() -> dict[str, Any]:
    """One-bedroom apartment: kitchen, livingroom, bedroom, bathroom.

    Includes a character (id=1) starting in the bedroom plus a small set of
    appliances/openables wired up to make smart-home-style traces interesting.
    """
    nodes = [
        # Rooms
        _node(10, "kitchen", "Rooms"),
        _node(11, "livingroom", "Rooms"),
        _node(12, "bedroom", "Rooms"),
        _node(13, "bathroom", "Rooms"),
        # Character
        _node(1, "character", ""),
        # Doors between rooms
        _node(20, "door", "", ["CAN_OPEN"], ["OPEN"]),
        _node(21, "door", "", ["CAN_OPEN"], ["OPEN"]),
        _node(22, "door", "", ["CAN_OPEN"], ["OPEN"]),
        _node(23, "front_door", "", ["CAN_OPEN"], ["OPEN"]),
        # Kitchen appliances / openables
        _node(30, "fridge",      "Appliances", ["CAN_OPEN"], ["CLOSED"]),
        _node(31, "microwave",   "Appliances", ["CAN_OPEN", "HAS_SWITCH"], ["CLOSED", "OFF"]),
        _node(32, "oven",        "Appliances", ["CAN_OPEN", "HAS_SWITCH"], ["CLOSED", "OFF"]),
        _node(33, "stove",       "Appliances", ["HAS_SWITCH"], ["OFF"]),
        _node(34, "kettle",      "Appliances", ["HAS_SWITCH", "GRABBABLE"], ["OFF"]),
        _node(35, "faucet",      "Appliances", ["HAS_SWITCH"], ["OFF"]),
        _node(36, "cabinet",     "Furniture",  ["CAN_OPEN"], ["CLOSED"]),
        _node(37, "dishwasher",  "Appliances", ["CAN_OPEN", "HAS_SWITCH"], ["CLOSED", "OFF"]),
        _node(38, "light",       "Lamps",      ["HAS_SWITCH"], ["OFF"]),
        # Livingroom devices
        _node(40, "tv",          "Electronics", ["HAS_SWITCH"], ["OFF"]),
        _node(41, "computer",    "Electronics", ["HAS_SWITCH"], ["OFF"]),
        _node(42, "lamp",        "Lamps",       ["HAS_SWITCH"], ["OFF"]),
        _node(43, "light",       "Lamps",       ["HAS_SWITCH"], ["OFF"]),
        # Bedroom
        _node(50, "light",       "Lamps",       ["HAS_SWITCH"], ["OFF"]),
        _node(51, "closet",      "Furniture",   ["CAN_OPEN"], ["CLOSED"]),
        # Bathroom
        _node(60, "light",       "Lamps",       ["HAS_SWITCH"], ["OFF"]),
        _node(61, "faucet",      "Appliances",  ["HAS_SWITCH"], ["OFF"]),
        # Grabbable items
        _node(70, "milk",        "Food", ["GRABBABLE"]),
        _node(71, "cup",         "Tableware", ["GRABBABLE"]),
        _node(72, "book",        "Misc", ["GRABBABLE", "READABLE"]),
    ]

    # Character starts in the bedroom.
    edges = [
        _edge(1, 12, "INSIDE"),
        # Doors connect rooms (BETWEEN is symmetric in VH semantics).
        _edge(20, 12, "BETWEEN"), _edge(20, 11, "BETWEEN"),  # bedroom <-> livingroom
        _edge(21, 11, "BETWEEN"), _edge(21, 10, "BETWEEN"),  # livingroom <-> kitchen
        _edge(22, 12, "BETWEEN"), _edge(22, 13, "BETWEEN"),  # bedroom <-> bathroom
        _edge(23, 11, "BETWEEN"),                            # front_door from livingroom
        # Kitchen contents
        *[_edge(n, 10, "INSIDE") for n in (30, 31, 32, 33, 34, 35, 36, 37, 38)],
        # Livingroom contents
        *[_edge(n, 11, "INSIDE") for n in (40, 41, 42, 43)],
        # Bedroom contents
        *[_edge(n, 12, "INSIDE") for n in (50, 51)],
        # Bathroom contents
        *[_edge(n, 13, "INSIDE") for n in (60, 61)],
        # Grabbable items in kitchen
        _edge(70, 30, "INSIDE"),  # milk in fridge
        _edge(71, 36, "INSIDE"),  # cup in cabinet
        _edge(72, 11, "INSIDE"),  # book in livingroom
    ]

    return {"nodes": nodes, "edges": edges}


SCENES: dict[str, dict[str, Any]] = {
    "apartment": apartment_scene(),
}


def get_scene(name: str | None) -> dict[str, Any]:
    """Return a graph_dict for the named scene. None or 'apartment' = default."""
    if name is None:
        return apartment_scene()
    if name in SCENES:
        # Return a fresh copy so callers can mutate without aliasing.
        return apartment_scene() if name == "apartment" else dict(SCENES[name])
    raise ValueError(f"Unknown scene {name!r}; available: {sorted(SCENES)}")
