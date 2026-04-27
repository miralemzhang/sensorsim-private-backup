"""Retention enforcement for ``workspace/runs/<run_id>/``.

Keeps the newest ``runs_retention`` directories and deletes the rest.
Runs after each simulation so directories never grow unbounded.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)


def enforce_retention(workspace: Path, *, retention: int) -> int:
    """Prune old run directories. Returns the number deleted."""
    runs_dir = Path(workspace) / "runs"
    if not runs_dir.exists() or retention <= 0:
        return 0
    run_dirs = sorted(
        (p for p in runs_dir.iterdir() if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if len(run_dirs) <= retention:
        return 0
    to_delete = run_dirs[retention:]
    deleted = 0
    for d in to_delete:
        try:
            shutil.rmtree(d)
            deleted += 1
        except Exception as exc:
            logger.warning("Failed to delete run dir %s: %s", d, exc)
    return deleted
