"""Dependency graph + path-root detection for engine PARAMETERS.json.

The sampler needs to answer two questions for each candidate:

  1. In what order should I assign parameter values so that every dependent's
     "is my gate on?" check can be resolved before I get to it?
  2. Given a particular gate assignment, which dependents are *active*
     (need sampling), which are *inactive* (left at None / default), and
     which are *forced* (nullified by conflicts_with)?

This module answers both via a dependency graph + a small rule engine.

Edge semantics
--------------
- ``depends_on: {X: v}`` on child Y         → edge X→Y, active iff X==v
- ``depends_on_nonzero: [X]`` on child Y    → edge X→Y, active iff bool(X)
- ``ignored_when: {X: v}`` on child Y       → edge X→Y, active iff X!=v
- ``conflicts_with: [A, B, ...]`` on X      → when X is set (non-None,
  non-default-falsy), A/B/... are nullified.

Path roots
----------
A *path root* is a gate parameter whose value dramatically changes which
other parameters are active, so we want to split N candidates across its
possible values to ensure diversity. Heuristic: bool/enum parameter with
≥3 dependents, OR any parameter with ``conflicts_with`` of length ≥3.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .schema import EngineSchema, ParamSpec


# Minimum number of dependents for a boolean/enum gate to qualify as a path root.
_PATH_ROOT_MIN_DEPENDENTS = 3
# Minimum conflicts_with length for a path root via the conflicts mechanism.
_PATH_ROOT_MIN_CONFLICTS = 3


@dataclass
class GateCheck:
    """Describes the condition under which a dependent is active."""

    gate_name: str
    mode: str                    # "equals" | "not_equals" | "nonzero"
    expected: Any = None         # for equals/not_equals

    def is_active(self, gate_value: Any) -> bool:
        # PARAMETERS.json uses the sentinels "not_null" / "null" for "the gate
        # has a value" / "the gate is empty" (mgipsim: demographic_override is
        # ``ignored_when: {patient_names: not_null}``). Compare set-ness, not
        # the literal string — otherwise a preset-path candidate still gets
        # its ignored demographics sampled and the critic FAILs the mix.
        if isinstance(self.expected, str) and self.expected in ("not_null", "null"):
            gate_set = _is_set(gate_value)
            expected_set = self.expected == "not_null"
            matches = gate_set == expected_set
            if self.mode == "equals":
                return matches
            if self.mode == "not_equals":
                return not matches
        if self.mode == "equals":
            return gate_value == self.expected
        if self.mode == "not_equals":
            return gate_value != self.expected
        if self.mode == "nonzero":
            return bool(gate_value)
        raise ValueError(f"Unknown gate mode: {self.mode}")


@dataclass
class DependencyGraph:
    """Parsed dependency structure for one engine's parameters."""

    # All param names in original PARAMETERS.json order.
    order: list[str]

    # param_name -> list of GateChecks that must all be active for this param to be sampled.
    gates: dict[str, list[GateCheck]] = field(default_factory=dict)

    # param_name -> list of dependent param names (edges out).
    dependents: dict[str, list[str]] = field(default_factory=dict)

    # param_name -> list of params nullified when this one is set.
    conflicts: dict[str, list[str]] = field(default_factory=dict)

    # param_name -> set of gate param names this one depends on.
    incoming_gates: dict[str, set[str]] = field(default_factory=dict)

    # Parameters flagged as "path roots" (gates we want path-split sampling across).
    path_roots: list[str] = field(default_factory=list)

    def topo_order(self) -> list[str]:
        """Kahn topological sort.

        Independent parameters keep their original PARAMETERS.json position to
        preserve agent-readable ordering.
        """
        indegree: dict[str, int] = {p: 0 for p in self.order}
        adj: dict[str, list[str]] = {p: [] for p in self.order}
        for src, deps in self.dependents.items():
            for dst in deps:
                if dst not in indegree:
                    continue
                adj[src].append(dst)
                indegree[dst] += 1

        ready = [p for p in self.order if indegree[p] == 0]
        out: list[str] = []
        while ready:
            ready.sort(key=lambda p: self.order.index(p))  # stable within ties
            node = ready.pop(0)
            out.append(node)
            for nxt in adj[node]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    ready.append(nxt)

        if len(out) != len(self.order):
            # Cycle: surface so sampler can still proceed in original order.
            missing = [p for p in self.order if p not in out]
            out.extend(missing)
        return out

    def is_active(self, param: str, assigned: dict[str, Any]) -> bool:
        """Given values already assigned to gates, is ``param`` active now?"""
        checks = self.gates.get(param, [])
        for check in checks:
            if check.gate_name not in assigned:
                # Gate not yet assigned — treat dependent as inactive for now.
                return False
            if not check.is_active(assigned[check.gate_name]):
                return False
        return True

    def conflicts_nullified_by(self, param: str, value: Any) -> list[str]:
        """If ``param`` is set to a "non-null/meaningful" value, which other
        params should be nullified?

        We treat None and empty-collection / empty-string values as "not set".
        """
        if not _is_set(value):
            return []
        return list(self.conflicts.get(param, []))


def _is_set(value: Any) -> bool:
    """Whether a value is "meaningfully set" for conflicts_with purposes."""
    if value is None:
        return False
    if isinstance(value, (list, tuple, dict, str)) and len(value) == 0:
        return False
    return True


def build_dependency_graph(schema: EngineSchema) -> DependencyGraph:
    """Build the DependencyGraph from an EngineSchema."""
    order = list(schema.parameters.keys())
    graph = DependencyGraph(order=order)

    for name, spec in schema.parameters.items():
        graph.gates.setdefault(name, [])
        graph.dependents.setdefault(name, [])
        graph.incoming_gates.setdefault(name, set())

        # depends_on: {gate: value}
        for gate_name, expected in spec.depends_on.items():
            graph.gates[name].append(
                GateCheck(gate_name=gate_name, mode="equals", expected=expected)
            )
            graph.incoming_gates[name].add(gate_name)

        # depends_on_nonzero: [gates]
        for gate_name in spec.depends_on_nonzero:
            graph.gates[name].append(
                GateCheck(gate_name=gate_name, mode="nonzero")
            )
            graph.incoming_gates[name].add(gate_name)

        # ignored_when: {gate: value}  (dependent is ACTIVE when gate != value)
        for gate_name, excluded in spec.ignored_when.items():
            graph.gates[name].append(
                GateCheck(gate_name=gate_name, mode="not_equals", expected=excluded)
            )
            graph.incoming_gates[name].add(gate_name)

        # conflicts_with: bidirectional — record both sides
        if spec.conflicts_with:
            graph.conflicts.setdefault(name, []).extend(spec.conflicts_with)
            for other in spec.conflicts_with:
                graph.conflicts.setdefault(other, []).append(name)

    # Fill dependents (inverse of incoming_gates).
    for dependent, gate_set in graph.incoming_gates.items():
        for gate in gate_set:
            if gate in graph.dependents:
                graph.dependents[gate].append(dependent)

    # Identify path roots.
    graph.path_roots = _identify_path_roots(schema, graph)

    return graph


def _identify_path_roots(schema: EngineSchema, graph: DependencyGraph) -> list[str]:
    """Heuristic selection of "path gate" params we want to split N across."""
    roots: list[str] = []

    for name, spec in schema.parameters.items():
        # 0) Explicit opt-in via PARAMETERS.json path_root: true
        if spec.path_root:
            roots.append(name)
            continue

        # 1) Bool / enum gate with many dependents
        type_ok = spec.type == "bool" or (
            spec.type in ("string", "int") and spec.options is not None
        )
        if type_ok and len(graph.dependents.get(name, [])) >= _PATH_ROOT_MIN_DEPENDENTS:
            roots.append(name)
            continue

        # 2) Heavy conflicts_with owner (e.g. mgipsim.patient_names)
        if len(spec.conflicts_with) >= _PATH_ROOT_MIN_CONFLICTS:
            roots.append(name)
            continue

    # De-dupe while preserving order.
    seen: set[str] = set()
    deduped: list[str] = []
    for r in roots:
        if r not in seen:
            deduped.append(r)
            seen.add(r)
    return deduped


def allocate_path_split(
    n: int, root_values: list[Any], ratios: dict[Any, float] | None = None
) -> list[Any]:
    """Assign one root-value to each of N candidates.

    If ``ratios`` is provided (e.g. ``{True: 0.5, False: 0.5}``), counts are
    floored and leftover slots are distributed round-robin. Otherwise the
    allocation is uniform across ``root_values``.

    Returns a list of length ``n`` whose i-th element is the root value
    assigned to candidate i.
    """
    if not root_values:
        return [None] * n

    if ratios is None:
        # Uniform split.
        counts = {v: n // len(root_values) for v in root_values}
        leftover = n - sum(counts.values())
        for i in range(leftover):
            counts[root_values[i % len(root_values)]] += 1
    else:
        total_weight = sum(ratios.get(v, 0.0) for v in root_values)
        if total_weight <= 0:
            # All-zero → fallback uniform.
            counts = {v: n // len(root_values) for v in root_values}
            leftover = n - sum(counts.values())
            for i in range(leftover):
                counts[root_values[i % len(root_values)]] += 1
        else:
            counts = {
                v: int(n * ratios.get(v, 0.0) / total_weight) for v in root_values
            }
            leftover = n - sum(counts.values())
            # Distribute leftover to highest-ratio values first.
            ordered = sorted(
                root_values, key=lambda v: ratios.get(v, 0.0), reverse=True
            )
            i = 0
            while leftover > 0:
                counts[ordered[i % len(ordered)]] += 1
                i += 1
                leftover -= 1

    assignments: list[Any] = []
    for v, c in counts.items():
        assignments.extend([v] * c)
    # Sanity: pad/trim exactly to n.
    while len(assignments) < n:
        assignments.append(root_values[0])
    return assignments[:n]
