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

_LINE_RE = re.compile(r"^\s*\[\w+\]")


def normalize_verb(verb: str) -> str:
    """Lowercase a VH Action enum name (e.g. 'WALK' -> 'walk')."""
    return verb.lower().strip()


def verb_duration(verb: str, overrides: dict[str, float] | None = None) -> float:
    v = normalize_verb(verb)
    if overrides and v in overrides:
        return float(overrides[v])
    return DEFAULT_VERB_DURATIONS.get(v, DEFAULT_DURATION)


def validate_script(lines: list[str]) -> list[str]:
    """Return a list of human-readable problems found in the script.

    Catches obvious problems (empty list, malformed lines, unknown verbs) before
    handing the script to VH's parser, so the agent gets a clearer error.
    """
    problems: list[str] = []
    if not lines:
        return ["script is empty"]
    for i, raw in enumerate(lines, start=1):
        if not isinstance(raw, str) or not _LINE_RE.match(raw):
            problems.append(f"line {i}: malformed, expected '[VERB] <object> (id)' -- got {raw!r}")
            continue
        verb_token = raw.strip().split("]", 1)[0].lstrip("[").lower()
        if verb_token not in SUPPORTED_VERBS:
            problems.append(f"line {i}: verb '{verb_token}' is not in SUPPORTED_VERBS")
    return problems
