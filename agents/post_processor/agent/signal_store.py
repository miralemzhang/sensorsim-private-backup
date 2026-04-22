"""Run-scoped sidecar for numpy signal payloads.

The ``Blackboard`` is JSON-serialised; numpy arrays cannot live there. The
``SignalStore`` is a sibling whose lifetime matches the Blackboard, holding
the heavy payload and persisting to ``{run_dir}/signals.npz`` +
``{run_dir}/signals_original.npz`` as sidecar files.

Passed **by reference** (as ``.as_dict()``) to domain tools — the same dict
shape they already expect (see legacy ``PostProcessorAgent._loaded_data``).
Sub-agents never read signal arrays directly; only domain tools do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np


class SignalStore:
    """Numpy-only sibling store for signals, backups, metadata and logs.

    Construction is lightweight (no I/O). ``persist()`` is called once per
    run — by the OrchestratorHarness's ``finally`` block — so the raw
    payload is always on disk even on budget-exhausted / errored runs.
    """

    def __init__(self, run_dir: Path | str) -> None:
        self._run_dir = Path(run_dir)
        self._data: dict[str, Any] = {
            "signals":           {},      # name → ndarray (mutated by tools)
            "original_signals":  {},      # name → ndarray (backup on first modify)
            "metadata":          {},      # fs, channels, file provenance, …
            "time":              None,    # optional time axis ndarray
            "modification_log":  [],      # list[dict] written by modifier tools
            "output_path":       None,    # pre-set by caller (CLI --output)
            "last_saved_path":   None,    # set by save_processed
            # Rev 3 R1: internal_channels list (mirrors DataProfile field) is
            # stored here so domain tools can inspect it without reading the
            # Blackboard.
            "internal_channels": [],
        }

    # ── Dict-like view for existing tools ──────────────────────────

    def as_dict(self) -> dict[str, Any]:
        """Return the mutable backing dict used by domain tools (by-reference)."""
        return self._data

    @property
    def run_dir(self) -> Path:
        return self._run_dir

    # ── Persistence ────────────────────────────────────────────────

    def persist(self) -> None:
        """Dump current signals + backups to disk (compressed ``.npz``).

        Called **unconditionally** in ``OrchestratorHarness.run()``'s
        ``finally`` block so users never lose data on abort.
        """
        self._run_dir.mkdir(parents=True, exist_ok=True)
        signals = self._data.get("signals") or {}
        if signals:
            _save_npz(self._run_dir / "signals.npz", signals)
        originals = self._data.get("original_signals") or {}
        if originals:
            _save_npz(self._run_dir / "signals_original.npz", originals)

    @classmethod
    def load_signals(cls, run_dir: Path | str) -> dict[str, np.ndarray]:
        """Return a dict of the raw signals persisted for *run_dir*."""
        path = Path(run_dir) / "signals.npz"
        if not path.exists():
            return {}
        with np.load(path, allow_pickle=False) as npz:
            return {k: npz[k] for k in npz.files}


def _save_npz(path: Path, arrays: dict[str, Any]) -> None:
    """Save ``arrays`` to ``path`` via ``np.savez_compressed`` with keyword kwargs."""
    if not arrays:
        return
    np.savez_compressed(path, **{k: np.asarray(v) for k, v in arrays.items()})
