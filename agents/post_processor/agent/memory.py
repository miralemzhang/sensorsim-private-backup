"""Memory system adapted from nanobot — MEMORY.md + HISTORY.md.

Consolidation uses a forced ``save_memory`` tool call so the LLM produces
both a grep-friendly history entry **and** an updated long-term memory doc
in a single turn.
"""

from __future__ import annotations

import asyncio
import json
import logging
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Awaitable, TYPE_CHECKING

from agents.post_processor.utils.helpers import estimate_messages_tokens

if TYPE_CHECKING:
    from agents.post_processor.providers.base import LLMProvider
    from agents.post_processor.session.manager import Session, SessionManager

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# save_memory tool definition (forced during consolidation)
# ---------------------------------------------------------------------------

_SAVE_MEMORY_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Save the memory consolidation result to persistent storage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "history_entry": {
                        "type": "string",
                        "description": (
                            "A paragraph summarising key events/decisions/topics. "
                            "Start with [YYYY-MM-DD HH:MM]. Include detail useful for grep search."
                        ),
                    },
                    "memory_update": {
                        "type": "string",
                        "description": (
                            "Full updated long-term memory as markdown. Include all existing "
                            "facts plus new ones. Return unchanged if nothing new."
                        ),
                    },
                },
                "required": ["history_entry", "memory_update"],
            },
        },
    }
]

_TOOL_CHOICE_ERROR_MARKERS = (
    "tool_choice",
    "toolchoice",
    "does not support",
    'should be ["none", "auto"]',
)


def _ensure_text(value: Any) -> str:
    """Normalize tool-call payload values to text for file storage."""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _normalize_save_memory_args(args: Any) -> dict[str, Any] | None:
    """Normalize provider tool-call arguments to the expected dict shape."""
    if isinstance(args, str):
        args = json.loads(args)
    if isinstance(args, list):
        return args[0] if args and isinstance(args[0], dict) else None
    return args if isinstance(args, dict) else None


def _is_tool_choice_unsupported(content: str | None) -> bool:
    """Detect provider errors caused by forced tool_choice being unsupported."""
    text = (content or "").lower()
    return any(m in text for m in _TOOL_CHOICE_ERROR_MARKERS)


# ---------------------------------------------------------------------------
# MemoryStore — two-layer persistence
# ---------------------------------------------------------------------------

class MemoryStore:
    """Two-layer memory: MEMORY.md (long-term facts) + HISTORY.md (grep-searchable log)."""

    _MAX_FAILURES_BEFORE_RAW_ARCHIVE = 3

    def __init__(self, workspace: Path) -> None:
        self._memory_dir = workspace / "memory"
        self._memory_dir.mkdir(parents=True, exist_ok=True)
        self._memory_file = self._memory_dir / "MEMORY.md"
        self._history_file = self._memory_dir / "HISTORY.md"
        self._consecutive_failures = 0

    def read_long_term(self) -> str:
        if self._memory_file.exists():
            return self._memory_file.read_text(encoding="utf-8")
        return ""

    def write_long_term(self, content: str) -> None:
        self._memory_file.write_text(content, encoding="utf-8")

    def append_history(self, entry: str) -> None:
        with open(self._history_file, "a", encoding="utf-8") as f:
            f.write(entry.rstrip() + "\n\n")

    def get_memory_context(self) -> str:
        long_term = self.read_long_term()
        return f"## Long-term Memory\n{long_term}" if long_term else ""

    @staticmethod
    def _format_messages(messages: list[dict]) -> str:
        lines = []
        for message in messages:
            if not message.get("content"):
                continue
            tools = (
                f" [tools: {', '.join(message['tools_used'])}]"
                if message.get("tools_used") else ""
            )
            lines.append(
                f"[{message.get('timestamp', '?')[:16]}] "
                f"{message.get('role', 'unknown').upper()}{tools}: {message['content']}"
            )
        return "\n".join(lines)

    # ── Core consolidation (mirrors nanobot) ──────────────────────────

    async def consolidate(
        self,
        messages: list[dict],
        provider: "LLMProvider",
        model: str,
    ) -> bool:
        """Consolidate the provided message chunk into MEMORY.md + HISTORY.md."""
        if not messages:
            return True

        current_memory = self.read_long_term()
        prompt = (
            "Process this conversation and call the save_memory tool with your consolidation.\n\n"
            "## Current Long-term Memory\n"
            f"{current_memory or '(empty)'}\n\n"
            "## Conversation to Process\n"
            f"{self._format_messages(messages)}"
        )

        chat_messages = [
            {
                "role": "system",
                "content": (
                    "You are a memory consolidation agent for a post-simulation processing system. "
                    "Call the save_memory tool with your consolidation of the conversation. "
                    "Focus on: what signals were processed, what modifications were applied, "
                    "what realism issues were found, and what parameters were used."
                ),
            },
            {"role": "user", "content": prompt},
        ]

        try:
            forced = {"type": "function", "function": {"name": "save_memory"}}
            response = await provider.chat_with_retry(
                messages=chat_messages,
                tools=_SAVE_MEMORY_TOOL,
                model=model,
                max_tokens=2048,
                temperature=0.1,
                tool_choice=forced,
            )

            # Fallback if provider doesn't support forced tool_choice
            if response.finish_reason == "error" and _is_tool_choice_unsupported(
                response.content
            ):
                logger.warning("Forced tool_choice unsupported, retrying with auto")
                response = await provider.chat_with_retry(
                    messages=chat_messages,
                    tools=_SAVE_MEMORY_TOOL,
                    model=model,
                    max_tokens=2048,
                    temperature=0.1,
                    tool_choice="auto",
                )

            if not response.has_tool_calls:
                logger.warning(
                    "Memory consolidation: LLM did not call save_memory "
                    "(finish_reason=%s, content_len=%d)",
                    response.finish_reason,
                    len(response.content or ""),
                )
                return self._fail_or_raw_archive(messages)

            args = _normalize_save_memory_args(response.tool_calls[0].arguments)
            logger.debug(
                "Memory consolidation: raw tool_calls[0].arguments=%r, normalized args=%r",
                response.tool_calls[0].arguments, args,
            )
            if args is None:
                logger.warning("Memory consolidation: unexpected save_memory arguments")
                return self._fail_or_raw_archive(messages)

            # --- Fallback: fill missing fields from content or defaults ---
            if "history_entry" not in args or "memory_update" not in args:
                logger.warning(
                    "Memory consolidation: save_memory payload missing required fields "
                    "(keys=%s), attempting fallback",
                    list(args.keys()),
                )
                # If the LLM put its summary in content instead of tool args, use it
                fallback_text = (response.content or "").strip()
                if "history_entry" not in args:
                    if fallback_text:
                        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
                        args["history_entry"] = f"[{ts}] {fallback_text[:500]}"
                    else:
                        # Last resort: synthesise a minimal entry from the messages
                        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
                        args["history_entry"] = (
                            f"[{ts}] Processed {len(messages)} messages "
                            "(auto-generated — LLM did not return history_entry)"
                        )
                if "memory_update" not in args:
                    # Keep existing long-term memory unchanged
                    args["memory_update"] = current_memory or ""

            entry = args["history_entry"]
            update = args["memory_update"]

            if entry is None or update is None:
                logger.warning("Memory consolidation: save_memory payload contains null required fields")
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
                if entry is None:
                    entry = (
                        f"[{ts}] Processed {len(messages)} messages "
                        "(auto-generated — history_entry was null)"
                    )
                if update is None:
                    update = current_memory or ""

            entry = _ensure_text(entry).strip()
            if not entry:
                logger.warning("Memory consolidation: history_entry is empty after normalization")
                return self._fail_or_raw_archive(messages)

            # Persist both layers
            self.append_history(entry)
            update = _ensure_text(update)
            if update != current_memory:
                self.write_long_term(update)

            self._consecutive_failures = 0
            logger.info("Memory consolidation done for %d messages", len(messages))
            return True

        except Exception:
            logger.exception("Memory consolidation failed")
            return self._fail_or_raw_archive(messages)

    def _fail_or_raw_archive(self, messages: list[dict]) -> bool:
        """Increment failure count; after threshold, raw-archive messages and return True."""
        self._consecutive_failures += 1
        if self._consecutive_failures < self._MAX_FAILURES_BEFORE_RAW_ARCHIVE:
            return False
        self._raw_archive(messages)
        self._consecutive_failures = 0
        return True

    def _raw_archive(self, messages: list[dict]) -> None:
        """Fallback: dump raw messages to HISTORY.md without LLM summarization."""
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        self.append_history(
            f"[{ts}] [RAW] {len(messages)} messages\n"
            f"{self._format_messages(messages)}"
        )
        logger.warning("Memory consolidation degraded: raw-archived %d messages", len(messages))


# ---------------------------------------------------------------------------
# MemoryConsolidator — consolidation policy + session offset management
# ---------------------------------------------------------------------------

class MemoryConsolidator:
    """Manages token-based memory consolidation."""

    _MAX_CONSOLIDATION_ROUNDS = 5

    def __init__(
        self,
        workspace: Path,
        provider: "LLMProvider",
        model: str,
        sessions: "SessionManager",
        context_window_tokens: int,
        build_messages: Callable[..., list[dict[str, Any]]],
        get_tool_definitions: Callable[[], list[dict[str, Any]]],
    ) -> None:
        self.memory = MemoryStore(workspace)
        self._provider = provider
        self._model = model
        self._sessions = sessions
        self._context_window = context_window_tokens
        self._build_messages = build_messages
        self._get_tool_definitions = get_tool_definitions
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    def _get_lock(self, session_key: str) -> asyncio.Lock:
        return self._locks.setdefault(session_key, asyncio.Lock())

    def estimate_session_prompt_tokens(self, session: "Session") -> tuple[int, str]:
        """Estimate current prompt size for a session."""
        history = session.get_history()
        messages = self._build_messages(
            history=history,
            current_message="(estimation placeholder)",
        )
        tools = self._get_tool_definitions()
        msg_tokens = estimate_messages_tokens(messages)
        tool_tokens = sum(len(str(t)) // 4 for t in tools)
        total = msg_tokens + tool_tokens
        return total, f"messages={msg_tokens}, tools={tool_tokens}"

    def pick_consolidation_boundary(
        self,
        session: "Session",
        tokens_to_remove: int,
    ) -> tuple[int, int] | None:
        """Find user-turn boundary that removes enough tokens."""
        start = session.last_consolidated
        if start >= len(session.messages) or tokens_to_remove <= 0:
            return None

        removed_tokens = 0
        last_boundary: tuple[int, int] | None = None
        for idx in range(start, len(session.messages)):
            msg = session.messages[idx]
            if idx > start and msg.get("role") == "user":
                last_boundary = (idx, removed_tokens)
                if removed_tokens >= tokens_to_remove:
                    return last_boundary
            content = msg.get("content", "")
            if isinstance(content, str):
                removed_tokens += len(content) // 4

        return last_boundary

    async def consolidate_messages(self, messages: list[dict]) -> bool:
        """Archive a selected message chunk into persistent memory."""
        return await self.memory.consolidate(messages, self._provider, self._model)

    async def archive_messages(self, messages: list[dict]) -> bool:
        """Archive messages with guaranteed persistence (retries until raw-dump fallback)."""
        if not messages:
            return True
        for _ in range(self.memory._MAX_FAILURES_BEFORE_RAW_ARCHIVE):
            if await self.consolidate_messages(messages):
                return True
        return True

    async def maybe_consolidate_by_tokens(self, session: "Session") -> None:
        """Archive old messages until prompt fits in half context window."""
        if not session.messages or self._context_window <= 0:
            return

        lock = self._get_lock(session.key)
        async with lock:
            target = self._context_window // 2

            for _ in range(self._MAX_CONSOLIDATION_ROUNDS):
                total_tokens, breakdown = self.estimate_session_prompt_tokens(session)
                if total_tokens <= target:
                    return

                tokens_to_remove = total_tokens - target
                boundary = self.pick_consolidation_boundary(session, tokens_to_remove)
                if boundary is None:
                    return

                end_idx = boundary[0]
                chunk = session.messages[session.last_consolidated:end_idx]
                if not chunk:
                    return

                logger.info(
                    "Token consolidation for %s: %d/%d via %s, chunk=%d msgs",
                    session.key, total_tokens, self._context_window, breakdown, len(chunk),
                )
                if not await self.consolidate_messages(chunk):
                    return
                session.last_consolidated = end_idx
                self._sessions.save(session)

    async def consolidate_after_process(self, session: "Session") -> None:
        """Force-consolidate all unconsolidated messages after a process() run.

        Unlike ``maybe_consolidate_by_tokens`` (which only fires when the context
        window is half-full), this method always archives whatever remains in the
        session so that every processing run is captured in MEMORY.md + HISTORY.md.
        """
        remaining = session.messages[session.last_consolidated:]
        if not remaining:
            return

        lock = self._get_lock(session.key)
        async with lock:
            success = await self.archive_messages(remaining)
            if success:
                session.last_consolidated = len(session.messages)
                self._sessions.save(session)