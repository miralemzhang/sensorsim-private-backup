"""Per-engine global memory store (MEMORY.md).

Each engine (mgipsim / pulse / neuromotion / virtualhome / wimusim) maintains
its own MEMORY.md under ``<workspace>/memory/<engine>/MEMORY.md``. The file
is section-oriented Markdown with a single H1 title and one H2 per topic.

The primer agent bootstraps an empty file on first run via web_search +
``append_memory``; filter / critic / reviser consume the content read-only.

Concurrency notes
-----------------
We only ever run one ``append_memory`` at a time (the primer is the only
writer, and Stage 2 is single-agent). Nonetheless we use an atomic
*write-to-tmp + rename* pattern so an interrupted run can't leave a
partially-written MEMORY.md behind.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


_H1_RE = re.compile(r"^#\s+.*$", re.MULTILINE)
_H2_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)


@dataclass
class GlobalMemory:
    """Thin wrapper around an engine-specific MEMORY.md file."""

    workspace: Path
    engine_name: str

    def __post_init__(self) -> None:
        self.workspace = Path(self.workspace)
        self._lock = threading.Lock()

    # ── Paths ──────────────────────────────────────────────────────

    @property
    def dir(self) -> Path:
        return self.workspace / "memory" / self.engine_name

    @property
    def file(self) -> Path:
        return self.dir / "MEMORY.md"

    # ── Reads ──────────────────────────────────────────────────────

    def exists(self) -> bool:
        return self.file.exists()

    def read(self) -> str:
        """Return the full MEMORY.md content, or empty string if missing."""
        if not self.file.exists():
            return ""
        return self.file.read_text(encoding="utf-8")

    def sections(self) -> dict[str, str]:
        """Parse MEMORY.md into {section_title: section_body} (H2 level)."""
        text = self.read()
        return _parse_sections(text)

    # ── Writes ─────────────────────────────────────────────────────

    def append(self, section: str, content: str, citation: str | None = None) -> None:
        """Append ``content`` to the named ``section`` (creating it if missing).

        * If a section with the same H2 title already exists, ``content`` is
          appended to its existing body (blank line between old and new text).
        * If the section does not exist, a new ``## <section>`` block is added
          at the end of the file.
        * If ``citation`` is provided, it is appended on a trailing
          ``<cite:...>`` line so downstream readers can see provenance.

        The write is atomic (tmp + rename) so interrupted writes never leave
        the memory file corrupt.
        """
        if not section or not section.strip():
            raise ValueError("section title must be non-empty")
        content = content.strip()
        if not content:
            return

        section = section.strip()
        suffix = f"\n\n<cite:{citation.strip()}>" if citation and citation.strip() else ""
        new_block = content + suffix

        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            current = self.read()
            merged = _merge_section(current, self.engine_name, section, new_block)
            _atomic_write_text(self.file, merged)
            logger.debug("Appended to memory %s::%s (%d chars)", self.engine_name, section, len(new_block))


# ════════════════════════════════════════════════════════════════════
# Helpers (pure functions, testable in isolation)
# ════════════════════════════════════════════════════════════════════


def _default_title(engine_name: str) -> str:
    return f"# {engine_name} domain knowledge"


def _parse_sections(text: str) -> dict[str, str]:
    """Return {H2 title: body} preserving content between consecutive ## markers."""
    if not text.strip():
        return {}
    # Drop the H1 title if present — it's the first H1.
    body = _H1_RE.sub("", text, count=1) if _H1_RE.match(text) else text

    positions: list[tuple[str, int, int]] = []  # (title, start_of_heading, start_of_body)
    last_end = 0
    for m in _H2_RE.finditer(body):
        positions.append((m.group(1), m.start(), m.end()))
    if not positions:
        return {}

    sections: dict[str, str] = {}
    for i, (title, hstart, hend) in enumerate(positions):
        next_start = positions[i + 1][1] if i + 1 < len(positions) else len(body)
        section_body = body[hend:next_start].strip("\n")
        sections[title] = section_body
    return sections


def _merge_section(current: str, engine_name: str, section: str, new_block: str) -> str:
    """Insert or extend ``section`` inside ``current`` MEMORY.md text."""
    if not current.strip():
        # Fresh file.
        return (
            f"{_default_title(engine_name)}\n\n"
            f"## {section}\n\n{new_block}\n"
        )

    # Check for existing section heading.
    pattern = re.compile(rf"^##\s+{re.escape(section)}\s*$", re.MULTILINE)
    m = pattern.search(current)
    if m is None:
        # Append a new section at the bottom.
        sep = "" if current.endswith("\n") else "\n"
        return f"{current}{sep}\n## {section}\n\n{new_block}\n"

    # Extend the existing section's body. Find end of section (start of next H2 or EOF).
    next_h2 = re.compile(r"^##\s+.+$", re.MULTILINE)
    after = current[m.end():]
    next_match = next_h2.search(after)
    if next_match is None:
        end_idx = len(current)
    else:
        end_idx = m.end() + next_match.start()

    head = current[: m.end()]
    body_existing = current[m.end() : end_idx].rstrip()
    tail = current[end_idx:]

    merged_body = f"{body_existing}\n\n{new_block}" if body_existing.strip() else new_block
    sep_after = "\n\n" if tail and not tail.startswith("\n") else ""
    tail_clean = tail.lstrip("\n") if tail else ""
    return f"{head}\n\n{merged_body}\n{sep_after}{tail_clean}"


def _atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` via a tmp file + rename (POSIX-atomic)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
