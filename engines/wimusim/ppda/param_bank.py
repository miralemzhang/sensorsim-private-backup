"""S1 -- ONE unified LLM parameter bank + deterministic per-clip draws.

The LLM simulator agent (:mod:`ppda.run_agent`, the 8-stage batch sampler) is run
ONCE (``PPDA_DATASETS=unified``) and leaves its finalized B/P/H/E parameter sets
in ``agent_runs/latest_unified.json``. Because all three PPDA datasets now render
on realdisp's unified 19-link skeleton + 19-sensor placement, the bank is
motion-agnostic and shared across realdisp / realworld / mmfit (the ``custom_B_overrides``
'PARENT__CHILD' keys and the RUA loose_strap sensor apply to every dataset).

For every 20 Hz D-clip we draw ``n`` sets from the bank with a per-clip seed, so
the domain randomization (body / placement / strap / noise / gravity) varies
clip-to-clip while staying reproducible. Each drawn set is mapped to generator
params via :func:`adapter.agent_params_to_generator` (which applies the structured
overrides for all datasets under the unified skeleton).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from .adapter import agent_params_to_generator

BANK_DIR = Path(__file__).resolve().parent / "agent_runs"

_CACHE: dict[str, list[dict]] = {}

# One unified bank shared by all datasets (see module docstring). Set
# PPDA_BANK_NAME to override (e.g. back to a per-dataset file for A/B tests).
_BANK_NAME = "unified"


def _bank_path(dataset: str) -> Path:
    import os
    name = os.environ.get("PPDA_BANK_NAME", _BANK_NAME)
    return BANK_DIR / f"latest_{name}.json"


def load_bank(dataset: str) -> list[dict]:
    """Finalized ``final_params`` dicts from the unified agent run (cached).

    ``dataset`` is accepted for call-site symmetry but every dataset reads the
    same unified bank."""
    p = _bank_path(dataset)
    key = str(p)
    if key not in _CACHE:
        if not p.exists():
            raise FileNotFoundError(
                f"no unified LLM parameter bank: {p} — run `PPDA_DATASETS=unified "
                f"N_CANDIDATES=100 BANK_POOL_SIZE=30 python -m ppda.run_agent` first")
        data = json.loads(p.read_text())
        cands = [c["final_params"] for c in data.get("finalized_candidates", [])
                 if c.get("final_params")]
        if not cands:
            raise RuntimeError(f"empty parameter bank: {p}")
        _CACHE[key] = cands
    return _CACHE[key]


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
