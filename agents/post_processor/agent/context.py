"""Context builder adapted from nanobot — assembles system prompt and messages."""

from __future__ import annotations

import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.post_processor.agent.memory import MemoryStore
from agents.post_processor.agent.skills import SkillsLoader


_BOOTSTRAP_FILES = ["AGENTS.md"]


class ContextBuilder:
    """Assembles system prompt + messages for the LLM."""

    def __init__(
        self,
        workspace: Path,
        skills_dir: Path | None = None,
        *,
        architecture: str = "multi_agent",  # kept for back-compat; ignored
    ) -> None:
        self._workspace = workspace
        self._architecture = architecture
        self.memory = MemoryStore(workspace)
        self.skills = SkillsLoader(workspace, skills_dir)

    def _bootstrap_files(self) -> list[str]:
        # Legacy path was removed in rev 3 Phase 6; only AGENTS.md is used.
        return list(_BOOTSTRAP_FILES)

    def build_system_prompt(self, skill_names: list[str] | None = None) -> str:
        """Assemble the full system prompt."""
        parts = []

        # Runtime context
        parts.append(self._build_runtime_context())

        # Bootstrap files (AGENTS.md or AGENTS_LEGACY.md depending on arch)
        for fname in self._bootstrap_files():
            fpath = self._workspace / fname
            if fpath.exists():
                content = fpath.read_text(encoding="utf-8")
                parts.append(f"# {fname}\n\n{content}")

        # Long-term memory + processing history
        memory_context = self.memory.get_memory_context()
        if memory_context:
            parts.append(memory_context)

        # Always-active skills
        always_skills = self.skills.get_always_skills()
        if always_skills:
            skill_content = self.skills.load_skills_for_context(always_skills)
            if skill_content:
                parts.append(f"# Active Skills\n\n{skill_content}")

        # Requested skills
        if skill_names:
            extra = [s for s in skill_names if s not in always_skills]
            if extra:
                skill_content = self.skills.load_skills_for_context(extra)
                if skill_content:
                    parts.append(f"# Loaded Skills\n\n{skill_content}")

        # Skills summary
        summary = self.skills.build_skills_summary()
        if summary:
            parts.append(f"# Available Skills\n\n{summary}")

        return "\n\n---\n\n".join(parts)

    def build_messages(
        self,
        history: list[dict[str, Any]],
        current_message: str,
        skill_names: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Build complete message list for LLM call.

        Strips any key starting with ``_`` (e.g. ``_agent``, ``_phase``,
        ``_run_id``) from history messages before handing them to the provider.
        These tags are written to the on-disk session JSONL for debug/replay
        but Anthropic/OpenAI endpoints reject unknown top-level message keys.
        """
        system_prompt = self.build_system_prompt(skill_names)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
        ]
        messages.extend(_strip_private_keys(msg) for msg in history)
        messages.append({"role": "user", "content": current_message})
        return messages

    @staticmethod
    def add_tool_result(
        messages: list[dict[str, Any]],
        tool_call_id: str,
        tool_name: str,
        result: str,
    ) -> list[dict[str, Any]]:
        """Append a tool result message."""
        messages.append({
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": tool_name,
            "content": result,
        })
        return messages

    @staticmethod
    def add_assistant_message(
        messages: list[dict[str, Any]],
        content: str | None,
        tool_calls: list[dict[str, Any]] | None = None,
        reasoning_content: str | None = None,
        thinking_blocks: list[dict] | None = None,
    ) -> list[dict[str, Any]]:
        """Append an assistant message."""
        msg: dict[str, Any] = {"role": "assistant"}
        if content:
            msg["content"] = content
        if tool_calls:
            msg["tool_calls"] = tool_calls
        if reasoning_content:
            msg["reasoning_content"] = reasoning_content
        if thinking_blocks:
            msg["thinking_blocks"] = thinking_blocks
        messages.append(msg)
        return messages

    def _build_runtime_context(self) -> str:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return (
            f"[Runtime Context]\n"
            f"- Date: {now}\n"
            f"- Platform: {platform.system()} {platform.release()}\n"
            f"- Workspace: {self._workspace}\n"
            f"- Agent: SensorSim Post-Simulation Processing Agent v1.0"
        )


def _strip_private_keys(msg: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of *msg* with underscore-prefixed keys removed."""
    return {k: v for k, v in msg.items() if not (isinstance(k, str) and k.startswith("_"))}
