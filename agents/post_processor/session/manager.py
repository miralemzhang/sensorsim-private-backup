"""Session management adapted from nanobot."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class Session:
    key: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = field(default_factory=dict)
    last_consolidated: int = 0

    def add_message(self, msg: dict[str, Any]) -> None:
        msg.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        self.messages.append(msg)
        self.updated_at = datetime.now(timezone.utc)

    def get_history(self, max_messages: int = 500) -> list[dict[str, Any]]:
        """Return recent unconsolidated messages, aligned to legal boundaries."""
        msgs = self.messages[self.last_consolidated:]
        if len(msgs) > max_messages:
            msgs = msgs[-max_messages:]
            # Align to user-turn boundary (don't start with tool_result)
            for i, m in enumerate(msgs):
                if m.get("role") == "user":
                    msgs = msgs[i:]
                    break
        return msgs

    def clear(self) -> None:
        self.messages.clear()
        self.last_consolidated = 0


class SessionManager:
    """Manages session persistence in JSONL format."""

    def __init__(self, workspace: Path) -> None:
        self._dir = workspace / "sessions"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, Session] = {}

    def get_or_create(self, key: str) -> Session:
        if key in self._cache:
            return self._cache[key]
        session = self._load(key)
        if session is None:
            session = Session(key=key)
        self._cache[key] = session
        return session

    def _load(self, key: str) -> Session | None:
        safe_key = key.replace("/", "_").replace(":", "_")
        path = self._dir / f"{safe_key}.jsonl"
        if not path.exists():
            return None
        try:
            lines = path.read_text(encoding="utf-8").strip().split("\n")
            if not lines:
                return None
            meta = json.loads(lines[0])
            messages = [json.loads(line) for line in lines[1:] if line.strip()]
            return Session(
                key=key,
                messages=messages,
                created_at=datetime.fromisoformat(meta.get("created_at", datetime.now(timezone.utc).isoformat())),
                updated_at=datetime.fromisoformat(meta.get("updated_at", datetime.now(timezone.utc).isoformat())),
                metadata=meta.get("metadata", {}),
                last_consolidated=meta.get("last_consolidated", 0),
            )
        except Exception as e:
            logger.warning("Failed to load session '%s': %s", key, e)
            return None

    def save(self, session: Session) -> None:
        safe_key = session.key.replace("/", "_").replace(":", "_")
        path = self._dir / f"{safe_key}.jsonl"
        meta = {
            "_type": "metadata",
            "key": session.key,
            "created_at": session.created_at.isoformat(),
            "updated_at": session.updated_at.isoformat(),
            "metadata": session.metadata,
            "last_consolidated": session.last_consolidated,
        }
        lines = [json.dumps(meta)]
        for msg in session.messages:
            lines.append(json.dumps(msg, default=str))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def list_sessions(self) -> list[dict[str, Any]]:
        result = []
        for path in self._dir.glob("*.jsonl"):
            try:
                first_line = path.read_text(encoding="utf-8").split("\n", 1)[0]
                meta = json.loads(first_line)
                result.append(meta)
            except Exception:
                pass
        return result
