#!/usr/bin/env python
"""Standalone post-processor wrapper for batch-simulator manifests.

Reads a manifest JSON file produced by ``demo_batch_simulator.py`` (or any
script that follows the same shape — a top-level dict with a ``candidates``
list whose entries carry ``output_path``, ``narrative``, ``final_params``,
``status``), and runs the PostProcessorAgent on every executed candidate in
parallel. Each candidate's processed signal lands in a sibling directory and
the manifest is augmented with a ``pp_*`` block per candidate.

Usage::

    # Auto-discover most-recent manifest under outputs/
    python demo_post_process_manifest.py

    # Or point at a specific manifest
    python demo_post_process_manifest.py outputs/ecg_batch/ecg_run_*.json

    # Or specify a separate output dir
    python demo_post_process_manifest.py path/to/manifest.json --output-dir my_outputs/

The PostProcessorAgent is modality-agnostic — it dispatches on signal_type
internally (cgm → cgm_realism skill, others → generic). One script handles
ECG, CGM, EMG batches alike.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

# Ensure repo root is importable.
REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agents.post_processor.agent.loop import PostProcessorAgent
from agents.post_processor.config.loader import load_dotenv
from agents.post_processor.config.schema import Config


def _find_latest_manifest() -> Path | None:
    """Walk outputs/ for the most recent *_run_*.json manifest."""
    outputs = REPO_ROOT / "outputs"
    if not outputs.exists():
        return None
    candidates = sorted(
        outputs.rglob("*_run_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _load_manifest(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _executed_candidates(manifest: dict) -> list[dict]:
    return [
        c for c in manifest.get("candidates", [])
        if c.get("status") == "executed" and c.get("output_path")
    ]


async def _process_one(
    pp_agent: PostProcessorAgent,
    cand: dict,
    output_dir: Path,
    modality: str,
    semaphore: asyncio.Semaphore,
) -> dict:
    """Run PostProcessorAgent on one candidate. Returns a result dict.

    Acquires ``semaphore`` for the duration of the agent call so the
    caller can fan out N tasks without overwhelming the LLM provider.
    """
    index = cand.get("index", -1)
    src_stem = Path(cand["output_path"]).stem
    out_path = str(output_dir / f"{src_stem}_post_processed.json")
    try:
        async with semaphore:
            result = await pp_agent.process(
                simulation_path=cand["output_path"],
                narrative=cand.get("narrative") or "",
                parameters=cand.get("final_params") or cand.get("sampled_params") or {},
                session_key=f"manifest:{modality}:{index}",
                output_path=out_path,
            )
        return {
            "index": index,
            "pp_status": "ok",
            "pp_output_path": result.output_path,
            "pp_modifications": result.modifications,
            "pp_realism_report": result.realism_report,
            "pp_run_id": result.run_id,
        }
    except Exception as exc:
        return {
            "index": index,
            "pp_status": "exception",
            "pp_error": f"{type(exc).__name__}: {exc}",
        }


def _augment_manifest(manifest: dict, results_by_index: dict[int, dict]) -> dict:
    """Merge pp_* fields onto each candidate; add a top-level pp_summary."""
    for cand in manifest.get("candidates", []):
        idx = cand.get("index")
        if idx in results_by_index:
            cand.update(results_by_index[idx])
    n_ok = sum(1 for r in results_by_index.values() if r.get("pp_status") == "ok")
    manifest["pp_summary"] = {
        "post_processed_at": datetime.now(timezone.utc).isoformat(),
        "n_attempted": len(results_by_index),
        "n_succeeded": n_ok,
        "n_failed": len(results_by_index) - n_ok,
    }
    return manifest


async def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    load_dotenv()

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "manifest", nargs="?",
        help="Path to a manifest JSON written by demo_batch_simulator.py (or "
             "compatible). If omitted, auto-discovers the most-recent under outputs/.",
    )
    parser.add_argument(
        "--output-dir", default=None,
        help="Where to write processed signals (default: <manifest_dir>/post_processed/).",
    )
    parser.add_argument(
        "--max-candidates", type=int, default=None,
        help="Cap how many candidates to process (default: all executed).",
    )
    parser.add_argument(
        "--concurrency", type=int, default=8,
        help="Max parallel PostProcessorAgent runs (default: 8).",
    )
    # NOTE: `--max-tool-iterations` is a no-op since the LLM Orchestrator was
    # replaced by ``agent/state_machine.py`` (no LLM iteration loop). Per-
    # sub-agent iteration caps live in ``config.yaml`` under
    # ``agents.post_processor.max_iterations``. Kept here (commented) for
    # historical reference / CLI back-compat awareness.
    # parser.add_argument(
    #     "--max-tool-iterations", type=int, default=20,
    #     help="Per-run tool-iteration cap for the agent (default: 20).",
    # )
    args = parser.parse_args()

    if args.manifest:
        manifest_path = Path(args.manifest).resolve()
    else:
        found = _find_latest_manifest()
        if not found:
            print("No manifest found under outputs/ — pass one explicitly.")
            return 1
        manifest_path = found
        print(f"Auto-discovered manifest: {manifest_path}")

    if not manifest_path.exists():
        print(f"Manifest not found: {manifest_path}")
        return 1

    manifest = _load_manifest(manifest_path)
    modality = manifest.get("modality", "signal")
    executed = _executed_candidates(manifest)
    if args.max_candidates is not None:
        executed = executed[: args.max_candidates]

    if not executed:
        print(f"No executed candidates in {manifest_path} — nothing to post-process.")
        return 1

    output_dir = (
        Path(args.output_dir).resolve() if args.output_dir
        else manifest_path.parent / "post_processed"
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Manifest:      {manifest_path}")
    print(f"Modality:      {modality}")
    print(f"Engine:        {manifest.get('engine_name')}")
    print(f"Candidates:    {len(executed)} executed → post-processing in parallel")
    print(f"Output dir:    {output_dir}")
    print()

    # Spin up the post-processor and fan out.
    config_path = REPO_ROOT / "config.yaml"
    pp_root_config = (
        Config.from_yaml(config_path) if config_path.exists() else Config()
    )
    pp_agent = PostProcessorAgent(pp_root_config.for_agent("post_processor"))
    # NOTE: dead-store after state-machine migration — see argparse comment above.
    # pp_agent.max_iterations = args.max_tool_iterations

    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    print(f"Concurrency:   {args.concurrency}")

    try:
        results = await asyncio.gather(*[
            _process_one(pp_agent, cand, output_dir, modality, semaphore)
            for cand in executed
        ])
    finally:
        await pp_agent.close()

    # Augment the manifest with pp_* fields and write a *_with_pp.json next to it.
    by_index = {r["index"]: r for r in results}
    manifest = _augment_manifest(manifest, by_index)
    augmented_path = manifest_path.with_name(manifest_path.stem + "_with_pp.json")
    augmented_path.write_text(
        json.dumps(manifest, indent=2, default=str), encoding="utf-8",
    )

    # ── Summary ────────────────────────────────────────────────────
    print("\n" + "═" * 72)
    print("  Post-processing summary")
    print("═" * 72)
    for r in results:
        idx = r.get("index")
        if r.get("pp_status") == "ok":
            n_mods = len(r.get("pp_modifications", []))
            print(f"  [{idx:2d}] OK     {n_mods} mods → {r.get('pp_output_path') or '(no output — verdict FAIL)'}")
        else:
            print(f"  [{idx:2d}] FAILED {r.get('pp_error', '?')}")
    print(f"\nAugmented manifest: {augmented_path}")
    return 0 if any(r.get("pp_status") == "ok" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
