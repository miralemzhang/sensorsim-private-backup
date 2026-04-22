"""``commit_profile`` tool — Profiler's exit.

The LLM passes only the top-level fields it knows: ``simulation_path``,
``output_format``, optional ``metadata`` override, and optional
``scenario_narrative``. The ``signals_summary`` dict and the
``internal_channels`` list are computed **deterministically** from the
``SignalStore`` at commit time via ``classify_signal()`` — LLM inference
has no role in the signal-type decision (rev 3 R2 + R4).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import numpy as np
from pydantic import ValidationError

from agents.post_processor.agent.signal_type_resolver import classify_signal
from agents.post_processor.agent.slot_schemas import (
    BINARY_SIGNAL_TYPES,
    CONTINUOUS_SIGNAL_TYPES,
    DataProfile,
    SignalSummary,
)
from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard
    from agents.post_processor.agent.signal_store import SignalStore

logger = logging.getLogger(__name__)

_MAX_NARRATIVE_CHARS = 2_000


class CommitProfileTool(Tool):
    """Profiler's commit tool.

    The tool is constructed with a live Blackboard and SignalStore reference;
    the LLM-facing schema only exposes the fields it needs to provide.
    """

    name = "commit_profile"
    description = (
        "Commit the DataProfile for the loaded simulation file. The tool "
        "computes signals_summary deterministically from the SignalStore — "
        "the LLM must NOT pass it. Required: simulation_path, output_format."
    )

    def __init__(self, bb: "Blackboard", signal_store: "SignalStore") -> None:
        self._bb = bb
        self._store = signal_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "simulation_path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative path that was loaded.",
                },
                "output_format": {
                    "type": "string",
                    "enum": ["npz", "json"],
                    "description": "File format of the input simulation.",
                },
                "metadata": {
                    "type": "object",
                    "description": (
                        "Optional metadata override. If omitted, the tool reuses "
                        "SignalStore.metadata populated by load_simulation."
                    ),
                },
                "scenario_narrative": {
                    "type": "string",
                    "description": (
                        "Short human-readable scenario description. If omitted "
                        "or empty, auto-filled from bb.request['narrative'] "
                        "(truncated to 2000 chars)."
                    ),
                },
            },
            "required": ["simulation_path", "output_format"],
        }

    async def execute(
        self,
        simulation_path: str,
        output_format: str,
        metadata: dict | None = None,
        scenario_narrative: str = "",
        **_: Any,
    ) -> str:
        store_dict = self._store.as_dict()
        signals = store_dict.get("signals") or {}
        if not signals:
            return (
                "Error: commit_profile called before load_simulation populated "
                "SignalStore. Call load_simulation first."
            )

        fs = self._sampling_rate(store_dict)
        signals_summary: dict[str, SignalSummary] = {}
        internal_channels: list[str] = []

        for name, arr in signals.items():
            if not isinstance(arr, np.ndarray) or arr.size == 0:
                logger.warning(
                    "commit_profile: skipping empty / non-array channel %s", name
                )
                continue
            # Skip non-numeric payloads (metadata strings sometimes leak into
            # ``signals`` via LoadSimulationTool for keys like simulation_config).
            if not np.issubdtype(arr.dtype, np.number):
                logger.debug(
                    "commit_profile: skipping non-numeric channel %s (dtype=%s)",
                    name, arr.dtype,
                )
                continue
            signal_type = classify_signal(name)
            if signal_type == "internal_state":
                # Never surfaced to Diagnostician / Modifier / Validator. Name
                # kept for audit; raw array stays in SignalStore.
                internal_channels.append(name)
                continue
            try:
                summary = _summary_for(arr, fs, signal_type)
            except Exception as exc:  # pragma: no cover — defensive
                logger.exception("commit_profile: summary failed for %s", name)
                return f"Error: summary computation failed for '{name}': {exc}"
            signals_summary[name] = summary

        # Mirror internal_channels into the store so downstream tools can see it.
        store_dict["internal_channels"] = list(internal_channels)

        # Narrative handling (review finding #19 / R in plan §8.1).
        resolved_narrative = (scenario_narrative or "").strip()
        request_narrative = str(self._bb.request.get("narrative", "") or "")
        if not resolved_narrative and request_narrative:
            resolved_narrative = request_narrative
        if len(resolved_narrative) > _MAX_NARRATIVE_CHARS:
            # Stash the full text for optional reference; truncate what lands
            # in the Blackboard.
            store_dict.setdefault("metadata", {})["full_narrative"] = resolved_narrative
            resolved_narrative = resolved_narrative[:_MAX_NARRATIVE_CHARS]
        elif request_narrative and len(request_narrative) > _MAX_NARRATIVE_CHARS:
            store_dict.setdefault("metadata", {})["full_narrative"] = request_narrative

        merged_metadata = dict(store_dict.get("metadata") or {})
        if metadata:
            merged_metadata.update(metadata)

        try:
            artifact = DataProfile(
                simulation_path=simulation_path,
                output_format=output_format,  # type: ignore[arg-type]
                signals_summary=signals_summary,
                internal_channels=internal_channels,
                metadata=merged_metadata,
                scenario_narrative=resolved_narrative,
            )
        except ValidationError as e:
            return f"Error: DataProfile validation failed:\n{e}"

        self._bb.commit("profile", artifact, agent="profiler")
        return (
            f"Committed profile (revision={self._bb.profile.revision}, "
            f"{len(signals_summary)} real-sensor channel(s) summarised, "
            f"{len(internal_channels)} internal channel(s) filtered)."
        )

    @staticmethod
    def _sampling_rate(store: dict[str, Any]) -> float:
        meta = store.get("metadata") or {}
        fs = meta.get("sampling_rate") or 0.0
        if fs:
            return float(fs)
        time = store.get("time")
        if isinstance(time, np.ndarray) and len(time) > 1:
            dt = float(np.median(np.diff(time)))
            if dt > 0:
                return 1.0 / dt
        return 1.0


def _summary_for(
    arr: np.ndarray,
    fs: float,
    signal_type: str,
) -> SignalSummary:
    """Compute per-channel baseline stats (continuous or binary)."""
    flat = arr.flatten()
    # NaN-safe aggregates for floats; uint8 binary has no NaN concern.
    use_nan = np.issubdtype(flat.dtype, np.floating) and np.isnan(flat).any()
    if use_nan:
        clean = flat[~np.isnan(flat)]
        stats_src = clean if clean.size else flat
    else:
        stats_src = flat

    mean = float(stats_src.mean()) if stats_src.size else 0.0
    sd = float(stats_src.std()) if stats_src.size else 0.0
    mn = float(stats_src.min()) if stats_src.size else 0.0
    mx = float(stats_src.max()) if stats_src.size else 0.0
    p5, p50, p95 = (
        (float(x) for x in np.percentile(stats_src, [5, 50, 95]))
        if stats_src.size
        else (0.0, 0.0, 0.0)
    )

    base: dict[str, Any] = {
        "shape": tuple(int(d) for d in arr.shape),
        "dtype": str(arr.dtype),
        "fs": float(fs),
        "signal_type": signal_type,
        "mean": mean,
        "sd": sd,
        "min": mn,
        "max": mx,
        "p5": p5,
        "p50": p50,
        "p95": p95,
    }

    if signal_type in BINARY_SIGNAL_TYPES:
        # Binary metrics — import locally to avoid circular imports at module load.
        from agents.post_processor.agent.tools.signal_analysis import _binary_stats

        bstats = _binary_stats(arr, fs)
        base.update(
            cv_pct=None,
            duty_cycle_pct=float(bstats["duty_cycle_pct"]),
            events_per_hour=float(bstats["events_per_hour"]),
            mean_active_duration_s=float(bstats["mean_active_duration_s"]),
        )
    else:
        # Continuous — CV% only meaningful for non-zero mean.
        if abs(mean) > 1e-10:
            cv_pct = sd / abs(mean) * 100.0
        else:
            cv_pct = None
        base.update(
            cv_pct=float(cv_pct) if cv_pct is not None else None,
            duty_cycle_pct=None,
            events_per_hour=None,
            mean_active_duration_s=None,
        )
        # Signal type ∈ CONTINUOUS_SIGNAL_TYPES ∪ {"other"} — nothing to do.
        _ = CONTINUOUS_SIGNAL_TYPES  # silence unused-import warning

    return SignalSummary(**base)
