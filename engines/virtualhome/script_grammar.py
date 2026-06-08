"""Supported VH verbs (lowercased) + default per-verb durations + a small
script-line validator. The verb set is the intersection of (a) verbs the
sensorization layer in `sensorization.py` understands and (b) verbs that the
upstream `simulation/evolving_graph` ScriptExecutor implements."""

from __future__ import annotations

import re

# Verbs the sensorization layer reacts to, plus motion/locomotion verbs that
# only contribute to PIR motion events.
SUPPORTED_VERBS = {
    "walk", "run", "find",
    "open", "close",
    "switchon", "switchoff",
    "grab", "putback", "putin",
    "sit", "standup",
    "drink", "eat", "read",
    "lookat", "touch",
    "sleep", "wakeup",
}

DEFAULT_VERB_DURATIONS: dict[str, float] = {
    "walk": 5.0,
    "run": 3.0,
    "find": 2.0,
    "open": 1.5,
    "close": 1.5,
    "switchon": 0.5,
    "switchoff": 0.5,
    "grab": 2.0,
    "putback": 2.0,
    "putin": 2.5,
    "sit": 2.0,
    "standup": 2.0,
    "drink": 4.0,
    "eat": 60.0,
    "read": 120.0,
    "lookat": 3.0,
    "touch": 1.0,
    "sleep": 600.0,
    "wakeup": 5.0,
}

DEFAULT_DURATION = 2.0  # fallback for unknown verbs

# Required target counts per verb, mirroring evolving_graph's Action enum
# (engines/virtualhome/virtualhome/.../scripts.py). Reviser-introduced
# mistakes (stripping '(id)' from WALK kitchen, or attaching 'bed (1)'
# to SLEEP) are caught here instead of crashing the upstream parser.
_VERBS_NO_TARGET = frozenset({"standup", "sleep", "wakeup"})
_VERBS_TWO_TARGETS = frozenset({"putback", "putin"})

_LINE_RE = re.compile(r"^\s*\[\w+\]")
# Object tokens may appear with or without angle brackets — bank_synth originally
# produced "fridge (1)" (no angles), but VH's own example scripts use "<fridge> (1)".
# Accept both so the validator and the Find-prereq check work uniformly.
_OBJ_TOKEN_RE = re.compile(r"<?\s*([A-Za-z_]\w*)\s*>?\s*\(\s*\d+\s*\)")
_OBJ_ID_RE = re.compile(r"<?\s*([A-Za-z_]\w*)\s*>?\s*\(\s*(\d+)\s*\)")

# Verbs that require the character to have "found" (located/approached) the
# target object before they can be applied. Matches what evolving_graph's
# ScriptExecutor enforces: e.g. attempting [Grab] <fridge> (1) without a
# preceding [Find] <fridge> (1) raises NotInside/NotReachable at execute time.
# [Walk]/[Run] move the character to a room and don't need a Find prereq;
# [Find] itself is the establishing action.
_VERBS_REQUIRING_FIND = frozenset({
    "open", "close", "switchon", "switchoff",
    "grab", "putback", "putin",
    "sit", "drink", "eat", "read",
    "lookat", "touch",
})


def _expected_arity(verb_token: str) -> int:
    if verb_token in _VERBS_NO_TARGET:
        return 0
    if verb_token in _VERBS_TWO_TARGETS:
        return 2
    return 1


def normalize_verb(verb: str) -> str:
    """Lowercase a VH Action enum name (e.g. 'WALK' -> 'walk')."""
    return verb.lower().strip()


def verb_duration(verb: str, overrides: dict[str, float] | None = None) -> float:
    v = normalize_verb(verb)
    if overrides and v in overrides:
        return float(overrides[v])
    return DEFAULT_VERB_DURATIONS.get(v, DEFAULT_DURATION)


def class_names_from_graph(graph_dict: dict | None) -> set[str]:
    """Extract the set of object class_names (lowercase) from a VH graph_dict."""
    if not isinstance(graph_dict, dict):
        return set()
    nodes = graph_dict.get("nodes") or []
    return {
        str(n["class_name"]).lower()
        for n in nodes
        if isinstance(n, dict) and isinstance(n.get("class_name"), str)
    }


def known_class_names_for_params(params: dict) -> set[str] | None:
    """Best-effort: derive the valid class_name whitelist for a candidate's
    scene/custom_graph combo. Returns None when the scene cannot be loaded
    (callers should skip the object check rather than reject in that case).
    """
    if not isinstance(params, dict):
        return None
    custom = params.get("custom_graph")
    if isinstance(custom, dict):
        return class_names_from_graph(custom)
    try:
        from .scenes import get_scene
    except Exception:
        return None
    scene_name = params.get("scene")
    try:
        graph = get_scene(scene_name if scene_name is not None else "apartment")
    except Exception:
        return None
    return class_names_from_graph(graph)


def validate_script(
    lines: list[str],
    known_class_names: set[str] | None = None,
) -> list[str]:
    """Return a list of human-readable problems found in the script.

    Catches obvious problems (empty list, malformed lines, unknown verbs)
    before handing the script to VH's parser, so the agent gets a clearer
    error. When ``known_class_names`` is provided (e.g. derived from the
    candidate's scene), each ``<object> (id)`` token is also checked
    against the whitelist — this catches hallucinated objects (chair, bed,
    toilet, food, …) that bank_synth invents from common-sense priors.
    """
    problems: list[str] = []
    if not lines:
        return ["script is empty"]
    whitelist = (
        {c.lower() for c in known_class_names}
        if known_class_names is not None
        else None
    )
    # Track objects (class_name, id) that have been "found" so we can catch
    # Grab/Open/etc. on objects without a preceding Find. We reset the set
    # on Walk/Run since locomotion can move the character away from
    # previously-found objects (in practice evolving_graph is lenient about
    # this; we err on the strict side of the example scripts shipped with VH).
    found_objects: set[tuple[str, str]] = set()
    for i, raw in enumerate(lines, start=1):
        if not isinstance(raw, str) or not _LINE_RE.match(raw):
            problems.append(f"line {i}: malformed, expected '[VERB] <object> (id)' -- got {raw!r}")
            continue
        head, _, tail = raw.strip().partition("]")
        verb_token = head.lstrip("[").lower()
        if verb_token not in SUPPORTED_VERBS:
            problems.append(f"line {i}: verb '{verb_token}' is not in SUPPORTED_VERBS")
            continue
        obj_tokens = _OBJ_TOKEN_RE.findall(tail)
        expected = _expected_arity(verb_token)
        if len(obj_tokens) != expected:
            problems.append(
                f"line {i}: verb '{verb_token}' expects {expected} target(s) "
                f"of the form '<class_name> (id)', got {len(obj_tokens)} -- {raw!r}"
            )
            continue
        # class-name whitelist check
        if whitelist is not None:
            for obj_token in obj_tokens:
                obj_lc = obj_token.lower()
                if obj_lc not in whitelist:
                    problems.append(
                        f"line {i}: object '{obj_token}' is not in the scene's "
                        f"class_name whitelist (verb={verb_token})"
                    )
        # Find-then-ACT prereq check (mirrors evolving_graph's executor expectation).
        # Walk/Run move the character to a room and clear the "found" set since the
        # character has physically relocated. Find adds objects to the set.
        # Manipulation verbs require their primary target to already be in the set.
        obj_id_pairs = [(m.group(1).lower(), m.group(2))
                        for m in _OBJ_ID_RE.finditer(tail)]
        if verb_token in ("walk", "run"):
            found_objects.clear()
        elif verb_token == "find" and obj_id_pairs:
            found_objects.add(obj_id_pairs[0])
        elif verb_token in _VERBS_REQUIRING_FIND and obj_id_pairs:
            primary = obj_id_pairs[0]
            if primary not in found_objects:
                problems.append(
                    f"line {i}: verb '{verb_token}' on <{primary[0]}> ({primary[1]}) "
                    f"requires a preceding '[Find] <{primary[0]}> ({primary[1]})' "
                    f"(VH executor needs the character to locate the object first)"
                )
            # After a manipulation, the object remains "found" for subsequent ops
            # on the same object (e.g. [Open] <fridge> (1) then [PutIn] ... <fridge> (1))
    return problems
