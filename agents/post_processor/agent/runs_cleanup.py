"""Keeps ``workspace/runs/`` bounded to the most recent N entries.

The OrchestratorHarness calls ``sweep()`` at the top of every ``run()`` so
directory growth is self-limiting. Retention count comes from
``post_processor.runs_retention`` (default 100).

Mirrors ``agents/simulator/agent/runs_cleanup.py`` near-verbatim.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)


class RunsCleanup:
    def __init__(self, workspace: Path, *, keep: int = 100) -> None:
        self._workspace = Path(workspace)
        self._keep = max(int(keep), 0)

    def sweep(self) -> int:
        """Delete oldest run directories until only ``keep`` remain.

        Returns the number of directories removed.
        """
        runs_dir = self._workspace / "runs"
        if not runs_dir.is_dir():
            return 0

        entries = [p for p in runs_dir.iterdir() if p.is_dir()]
        if len(entries) <= self._keep:
            return 0

        entries.sort(key=lambda p: p.stat().st_mtime)  # oldest first
        to_delete = entries[: len(entries) - self._keep]
        removed = 0
        for path in to_delete:
            try:
                shutil.rmtree(path)
                removed += 1
            except OSError as exc:  # noqa: PERF203
                logger.warning("Failed to remove old run dir %s: %s", path, exc)
        logger.info(
            "runs_cleanup: removed %d old run dirs (kept most-recent %d)",
            removed,
            self._keep,
        )
        return removed
