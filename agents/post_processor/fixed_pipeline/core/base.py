"""Framework for deterministic, engine-specific post-processing pipelines.

A :class:`FixedPipeline` is an ordered list of :class:`Step` objects applied
to a simulator output store with no LLM in the loop. Each step names a
transform (from :mod:`fixed_pipeline.core.transforms`), the signal type it
targets, and its fixed parameters. The :meth:`FixedPipeline.run` loop is the
single place where signals get mutated, originals get backed up, randomness
gets seeded, physiological clamping gets applied, and provenance gets logged
— so every concrete engine pipeline gets identical, reproducible mechanics.

To add a new virtual engine, subclass :class:`FixedPipeline`, set ``engine``
/ ``description`` / ``target_signal_types``, and return an ordered list of
``Step`` from :meth:`build_steps`. See ``engines/_template``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import numpy as np

from agents.post_processor.agent.signal_type_resolver import classify_signal
from agents.post_processor.fixed_pipeline.core import io as _io
from agents.post_processor.fixed_pipeline.core.metrics import summarize
from agents.post_processor.fixed_pipeline.core.seeding import derive_seed
from agents.post_processor.fixed_pipeline.core.transforms import (
    PROVENANCE,
    get_fs,
    physiological_clip,
    physiological_warnings,
    resolve_transform,
)


@dataclass
class Step:
    """One deterministic modification in a pipeline.

    Attributes:
        name:        Transform name (key in ``transforms.TRANSFORMS``).
        signal_type: Signal type this step applies to (e.g. ``"cgm"``); only
                     channels whose ``classify_signal`` matches are touched.
        params:      Fixed keyword parameters passed to the transform.
        enabled:     If False the step is declared but skipped (kept in the
                     recipe so the catalog of available methods is visible).
        stochastic:  If True the step draws a seeded RNG; if False it is
                     purely deterministic and gets no RNG seed logged.
        label:       Optional human label; defaults to ``name``.
    """

    name: str
    signal_type: str
    params: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    stochastic: bool = True
    label: str = ""

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.name


@dataclass
class StepRecord:
    """Provenance of one applied (step, channel) pair."""

    step: str
    channel: str
    seed: int | None
    params: dict[str, Any]
    summary: str


@dataclass
class ChannelReport:
    """Before/after metrics and warnings for one processed channel."""

    channel: str
    signal_type: str
    before: dict[str, Any]
    after: dict[str, Any]
    warnings: list[str]


@dataclass
class PipelineResult:
    engine: str
    source_path: str
    output_path: str | None
    master_seed: int
    steps_applied: list[StepRecord]
    reports: list[ChannelReport]
    store: dict[str, Any]

    def text_report(self) -> str:
        """Render a compact human-readable summary."""
        lines = [
            f"Fixed pipeline: {self.engine}",
            f"Source: {self.source_path}",
            f"Master seed: {self.master_seed}",
            f"Steps applied: {len(self.steps_applied)}",
        ]
        if self.output_path:
            lines.append(f"Output: {self.output_path}")
        for rep in self.reports:
            lines.append("")
            lines.append(f"[{rep.channel}] ({rep.signal_type})")
            if rep.signal_type == "cgm":
                b, a = rep.before, rep.after
                lines.append(
                    "  mean {bm} -> {am} mg/dL | CV {bc} -> {ac}% | "
                    "TIR {bt} -> {at}% | MAGE {bg} -> {ag}".format(
                        bm=b.get("mean_mgdl"), am=a.get("mean_mgdl"),
                        bc=b.get("cv_pct"), ac=a.get("cv_pct"),
                        bt=b.get("tir_pct"), at=a.get("tir_pct"),
                        bg=b.get("mage_mgdl"), ag=a.get("mage_mgdl"),
                    )
                )
            else:
                lines.append(f"  before={rep.before}  after={rep.after}")
            for w in rep.warnings:
                lines.append(f"  ! {w}")
        return "\n".join(lines)


class FixedPipeline:
    """Base class for deterministic per-engine pipelines."""

    #: Engine identifier, e.g. ``"mgipsim"``. Set in subclasses.
    engine: str = "base"
    #: Short human description.
    description: str = ""
    #: Signal types this pipeline knows how to process.
    target_signal_types: tuple[str, ...] = ()

    def build_steps(self) -> list[Step]:  # pragma: no cover - abstract
        """Return the ordered recipe. Override in subclasses."""
        raise NotImplementedError

    # ── execution ────────────────────────────────────────────────────

    def run(
        self,
        store: dict[str, Any],
        master_seed: int = 42,
        output_path: str | None = None,
        save_format: str = "npz",
        include_original: bool = True,
    ) -> PipelineResult:
        """Apply the recipe to *store* in place and optionally save.

        Determinism contract: same ``store`` + same ``master_seed`` + same
        recipe ⇒ bit-identical signal arrays in the result.
        """
        steps = self.build_steps()
        signals = store.setdefault("signals", {})
        originals = store.setdefault("original_signals", {})
        store.setdefault("modification_log", [])
        fs = get_fs(store)

        target_channels = [
            name for name, arr in signals.items()
            if isinstance(arr, np.ndarray)
            and arr.ndim == 1
            and arr.size > 0
            and classify_signal(name) in self.target_signal_types
        ]

        # Snapshot originals + before-metrics for every target channel.
        before: dict[str, dict] = {}
        for name in target_channels:
            if name not in originals:
                originals[name] = signals[name].copy()
            before[name] = summarize(signals[name], classify_signal(name))

        applied: list[StepRecord] = []
        for step in steps:
            if not step.enabled:
                continue
            for name in target_channels:
                sig_type = classify_signal(name)
                if sig_type != step.signal_type:
                    continue
                arr = signals[name]
                if not (isinstance(arr, np.ndarray) and arr.ndim == 1 and arr.size > 0):
                    continue
                seed = derive_seed(master_seed, step.name, name) if step.stochastic else None
                rng = np.random.default_rng(seed)
                func = resolve_transform(step.name)
                modified = func(arr, fs, rng, dict(step.params), store)
                modified = physiological_clip(np.asarray(modified, dtype=float), sig_type)
                signals[name] = modified

                summary = f"{step.label} -> '{name}' ({PROVENANCE.get(step.name, '')})"
                applied.append(StepRecord(
                    step=step.name, channel=name, seed=seed,
                    params=dict(step.params), summary=summary,
                ))
                store["modification_log"].append({
                    "tool": "fixed_pipeline",
                    "step": step.name,
                    "signal_name": name,
                    "parameters": dict(step.params),
                    "summary": summary,
                    "random_seed": seed,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })

        reports: list[ChannelReport] = []
        for name in target_channels:
            sig_type = classify_signal(name)
            reports.append(ChannelReport(
                channel=name,
                signal_type=sig_type,
                before=before[name],
                after=summarize(signals[name], sig_type),
                warnings=physiological_warnings(signals[name], sig_type, fs),
            ))

        written: str | None = None
        if output_path:
            written = _io.save_processed(
                store, output_path, fmt=save_format,
                include_original=include_original,
                extra_provenance={
                    "engine": self.engine,
                    "master_seed": master_seed,
                    "recipe": [
                        {"step": s.name, "signal_type": s.signal_type,
                         "params": s.params, "enabled": s.enabled}
                        for s in steps
                    ],
                },
            )

        return PipelineResult(
            engine=self.engine,
            source_path=str(store.get("source_path", "unknown")),
            output_path=written,
            master_seed=master_seed,
            steps_applied=applied,
            reports=reports,
            store=store,
        )

    # ── convenience ──────────────────────────────────────────────────

    def process_file(
        self,
        input_path: str,
        output_path: str | None = None,
        master_seed: int = 42,
        save_format: str = "npz",
        include_original: bool = True,
    ) -> PipelineResult:
        """Load *input_path*, run the recipe, and (optionally) save."""
        store = _io.load_simulation(input_path)
        return self.run(
            store, master_seed=master_seed, output_path=output_path,
            save_format=save_format, include_original=include_original,
        )

    def recipe_catalog(self) -> str:
        """Return a human-readable listing of the recipe (all steps)."""
        lines = [f"{self.engine} recipe (targets: {', '.join(self.target_signal_types)})"]
        for i, s in enumerate(self.build_steps(), 1):
            flag = "on " if s.enabled else "off"
            lines.append(
                f"  {i:2d}. [{flag}] {s.name} ({s.signal_type}) "
                f"params={s.params}"
            )
            note = PROVENANCE.get(s.name)
            if note:
                lines.append(f"        {note}")
        return "\n".join(lines)
