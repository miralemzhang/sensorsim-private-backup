"""Deterministic per-step seed derivation.

The fixed pipeline must be reproducible: running the same recipe on the same
input with the same ``master_seed`` must yield bit-identical signal arrays.

Each stochastic step draws its own ``numpy`` Generator from a seed derived
from ``(master_seed, step_name, channel_name)`` via SHA-256. Keying on the
step *name* (rather than a positional index) means adding, removing, or
reordering steps does NOT reshuffle the random stream of the other steps —
each step's noise realization is stable as long as its name and the master
seed are unchanged. Keying additionally on the channel name gives every CGM
channel its own independent noise realization.
"""

from __future__ import annotations

import hashlib


def derive_seed(master_seed: int, *keys: str) -> int:
    """Return a stable 64-bit integer seed from ``master_seed`` and ``keys``.

    The same arguments always produce the same seed (within and across
    processes), so a step's random draw is fully reproducible. Different
    keys produce independent, well-distributed seeds.
    """
    payload = str(master_seed) + "|" + "|".join(keys)
    digest = hashlib.sha256(payload.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "little")
