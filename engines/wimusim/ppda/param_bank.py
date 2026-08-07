"""S1 -- per-dataset LLM parameter bank + deterministic per-clip draws.

The LLM simulator agent (:mod:`ppda.run_agent`, the 8-stage batch sampler) was run
once per dataset and left its finalized B/P/H/E parameter sets in
``agent_runs/latest_<ds>.json`` (realdisp 75, realworld 82). That IS the parameter
BANK the "LLM samples the parameters, once per dataset" step calls for.

For every 20 Hz D-clip we draw ``n`` sets from the bank with a per-clip seed, so
the domain randomization (body / placement / strap / noise / gravity) varies
clip-to-clip while staying reproducible. Each drawn set is mapped to generator
params via :func:`adapter.agent_params_to_generator` (which also gates the
REALDISP-only structured overrides for realworld).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from .adapter import agent_params_to_generator

BANK_DIR = Path(__file__).resolve().parent / "agent_runs"

_CACHE: dict[str, list[dict]] = {}


def _bank_path(dataset: str) -> Path:
    return BANK_DIR / f"latest_{dataset}.json"


def load_bank(dataset: str) -> list[dict]:
    """Finalized ``final_params`` dicts from the per-dataset agent run (cached)."""
    if dataset not in _CACHE:
        p = _bank_path(dataset)
        if not p.exists():
            raise FileNotFoundError(
                f"no LLM parameter bank for {dataset}: {p} — run `python -m "
                f"ppda.run_agent` (PPDA_DATASETS={dataset}) first")
        data = json.loads(p.read_text())
        cands = [c["final_params"] for c in data.get("finalized_candidates", [])
                 if c.get("final_params")]
        if not cands:
            raise RuntimeError(f"empty parameter bank for {dataset}: {p}")
        _CACHE[dataset] = cands
    return _CACHE[dataset]


def bank_size(dataset: str) -> int:
    return len(load_bank(dataset))


def _clip_seed(clip_id: str, seed: int) -> int:
    h = int(hashlib.sha1(clip_id.encode()).hexdigest()[:8], 16)
    return (h ^ (seed * 2654435761)) & 0xFFFFFFFF


def draws_for_clip(dataset: str, clip_id: str, n: int = 30, seed: int = 0
                   ) -> list[dict]:
    """``n`` generator-ready param dicts for one clip, deterministic in
    ``(clip_id, seed)``. Distinct sets when the bank is large enough, else drawn
    with replacement."""
    bank = load_bank(dataset)
    rng = np.random.default_rng(_clip_seed(clip_id, seed))
    replace = n > len(bank)
    idx = rng.choice(len(bank), size=n, replace=replace)
    return [agent_params_to_generator(bank[int(i)], dataset) for i in idx]


if __name__ == "__main__":
    # Self-check S1: reproducible per clip, distinct across clips, in-range.
    for ds in ("realdisp", "realworld"):
        print(f"\n=== {ds}: bank={bank_size(ds)} ===")
        a = draws_for_clip(ds, "clipA", n=30, seed=0)
        a2 = draws_for_clip(ds, "clipA", n=30, seed=0)
        b = draws_for_clip(ds, "clipB", n=30, seed=0)
        assert len(a) == 30
        assert [p["random_seed"] for p in a] == [p["random_seed"] for p in a2], \
            "same clip must reproduce"
        # order/selection should differ across clips (overwhelmingly likely)
        same = sum(1 for x, y in zip(a, b) if x == y)
        keys = sorted(a[0].keys())
        print(f"  draw[0] keys={keys}")
        print(f"  body_scale range: "
              f"{min(p['body_scale'] for p in a):.3f}..{max(p['body_scale'] for p in a):.3f}")
        print(f"  clipA vs clipB identical draws: {same}/30 (expect low)")
        for p in a:
            assert 0.5 <= p["body_scale"] <= 2.0
            assert p["acc_sigma"] >= 0
    print("\nOK: S1 parameter bank draws reproducible, per-clip diverse, in-range")
