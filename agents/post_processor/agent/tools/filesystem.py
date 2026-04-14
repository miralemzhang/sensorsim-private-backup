"""Filesystem tools adapted from nanobot."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from agents.post_processor.agent.tools.base import Tool

_MAX_OUTPUT_CHARS = 128_000
_IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache", ".pytest_cache"}


class ReadFileTool(Tool):
    name = "read_file"
    description = "Read a file from the workspace. Returns numbered lines."

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path (relative to workspace or absolute)"},
                "offset": {"type": "integer", "description": "Line number to start reading from (1-indexed, default 1)"},
                "limit": {"type": "integer", "description": "Max lines to read (default 2000)"},
            },
            "required": ["path"],
        }

    def _resolve(self, path: str) -> Path:
        p = Path(path)
        if not p.is_absolute():
            p = self._workspace / p
        return p.resolve()

    async def execute(self, path: str, offset: int = 1, limit: int = 2000, **_: Any) -> str:
        resolved = self._resolve(path)
        if not resolved.exists():
            return f"Error: File not found: {path}"
        if not resolved.is_file():
            return f"Error: Not a file: {path}"
        try:
            lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception as e:
            return f"Error reading file: {e}"

        start = max(0, offset - 1)
        end = start + limit
        selected = lines[start:end]

        numbered = []
        for i, line in enumerate(selected, start=start + 1):
            numbered.append(f"{i}\t{line}")

        result = "\n".join(numbered)
        if len(result) > _MAX_OUTPUT_CHARS:
            result = result[:_MAX_OUTPUT_CHARS] + "\n... [truncated]"

        info = f"[{resolved} — {len(lines)} lines total, showing {start+1}-{min(end, len(lines))}]"
        return f"{info}\n{result}"


class WriteFileTool(Tool):
    name = "write_file"
    description = "Write content to a file, creating parent directories as needed."

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "content": {"type": "string", "description": "Content to write"},
            },
            "required": ["path", "content"],
        }

    def _resolve(self, path: str) -> Path:
        p = Path(path)
        if not p.is_absolute():
            p = self._workspace / p
        return p.resolve()

    async def execute(self, path: str, content: str, **_: Any) -> str:
        resolved = self._resolve(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} chars to {resolved}"


class EditFileTool(Tool):
    name = "edit_file"
    description = "Edit a file by replacing old_text with new_text."

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "old_text": {"type": "string", "description": "Exact text to find and replace"},
                "new_text": {"type": "string", "description": "Replacement text"},
                "replace_all": {"type": "boolean", "description": "Replace all occurrences (default false)"},
            },
            "required": ["path", "old_text", "new_text"],
        }

    def _resolve(self, path: str) -> Path:
        p = Path(path)
        if not p.is_absolute():
            p = self._workspace / p
        return p.resolve()

    async def execute(self, path: str, old_text: str, new_text: str, replace_all: bool = False, **_: Any) -> str:
        resolved = self._resolve(path)
        if not resolved.exists():
            return f"Error: File not found: {path}"
        content = resolved.read_text(encoding="utf-8")

        if old_text not in content:
            return f"Error: old_text not found in {path}. File has {len(content)} chars."

        if replace_all:
            new_content = content.replace(old_text, new_text)
            count = content.count(old_text)
        else:
            new_content = content.replace(old_text, new_text, 1)
            count = 1

        resolved.write_text(new_content, encoding="utf-8")
        return f"Replaced {count} occurrence(s) in {resolved}"


class ListDirTool(Tool):
    name = "list_dir"
    description = "List directory contents."

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (default: workspace root)"},
                "recursive": {"type": "boolean", "description": "List recursively (default false)"},
                "max_entries": {"type": "integer", "description": "Max entries to return (default 200)"},
            },
            "required": [],
        }

    def _resolve(self, path: str | None) -> Path:
        if not path:
            return self._workspace
        p = Path(path)
        if not p.is_absolute():
            p = self._workspace / p
        return p.resolve()

    async def execute(self, path: str | None = None, recursive: bool = False, max_entries: int = 200, **_: Any) -> str:
        resolved = self._resolve(path)
        if not resolved.exists():
            return f"Error: Directory not found: {path}"
        if not resolved.is_dir():
            return f"Error: Not a directory: {path}"

        entries = []
        try:
            if recursive:
                for root, dirs, files in os.walk(resolved):
                    dirs[:] = [d for d in dirs if d not in _IGNORE_DIRS]
                    rel = Path(root).relative_to(resolved)
                    for d in sorted(dirs):
                        entries.append(f"  {rel / d}/")
                    for f in sorted(files):
                        entries.append(f"  {rel / f}")
                    if len(entries) >= max_entries:
                        break
            else:
                for item in sorted(resolved.iterdir()):
                    if item.name in _IGNORE_DIRS:
                        continue
                    suffix = "/" if item.is_dir() else ""
                    entries.append(f"  {item.name}{suffix}")
                    if len(entries) >= max_entries:
                        break
        except PermissionError:
            return f"Error: Permission denied: {resolved}"

        header = f"[{resolved}] ({len(entries)} entries)"
        if len(entries) >= max_entries:
            header += f" [truncated at {max_entries}]"
        return header + "\n" + "\n".join(entries)
