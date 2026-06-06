"""Deterministic, LLM-free post-processing pipelines for simulator output.

This is the fixed counterpart to the LLM-orchestrated ``post_processor``
agent: instead of an orchestrator deciding which modifications to apply, each
virtual engine has a hand-authored, reproducible recipe of the same
literature-grounded transforms.

Quick start (programmatic)::

    from agents.post_processor.fixed_pipeline import process_file
    result = process_file(
        "test/e2e_output/mgipsim/engine_output.json",
        output_path="processed/mgipsim_cgm.npz",
        engine="mgipsim",        # or omit to auto-detect
        master_seed=42,
    )
    print(result.text_report())

CLI::

    python -m agents.post_processor.fixed_pipeline run \
        --input  test/e2e_output/mgipsim/engine_output.json \
        --output processed/mgipsim_cgm.npz --seed 42
"""

from __future__ import annotations

from agents.post_processor.fixed_pipeline.core.base import (
    ChannelReport,
    FixedPipeline,
    PipelineResult,
    Step,
    StepRecord,
)
from agents.post_processor.fixed_pipeline.core import io
from agents.post_processor.fixed_pipeline.registry import (
    available_engines,
    detect_engine,
    get_pipeline,
)

__all__ = [
    "FixedPipeline",
    "Step",
    "StepRecord",
    "ChannelReport",
    "PipelineResult",
    "process_file",
    "get_pipeline",
    "available_engines",
    "detect_engine",
]


def process_file(
    input_path: str,
    output_path: str | None = None,
    engine: str | None = None,
    master_seed: int = 42,
    save_format: str = "npz",
    include_original: bool = True,
) -> PipelineResult:
    """Load a simulator file, route to the right engine pipeline, run it.

    If *engine* is None the engine is auto-detected from the file metadata
    (raising if detection fails). Returns a :class:`PipelineResult`.
    """
    store = io.load_simulation(input_path)
    resolved = engine or detect_engine(store)
    if resolved is None:
        raise ValueError(
            f"Could not auto-detect the engine for {input_path!r}. "
            f"Pass engine=... explicitly (available: {available_engines()})."
        )
    pipeline = get_pipeline(resolved)
    return pipeline.run(
        store, master_seed=master_seed, output_path=output_path,
        save_format=save_format, include_original=include_original,
    )
