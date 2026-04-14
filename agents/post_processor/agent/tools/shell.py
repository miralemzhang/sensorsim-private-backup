"""Shell execution tool adapted from nanobot."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from agents.post_processor.agent.tools.base import Tool
from agents.post_processor.config.schema import ExecToolConfig

logger = logging.getLogger(__name__)

_MAX_OUTPUT_CHARS = 10_000

_DENY_PATTERNS = [
    re.compile(r"\brm\s+(-[rf]+\s+)*(/|~|\.\.|\\)"),
    re.compile(r"\brmdir\s+/s"),
    re.compile(r"\bformat\b"),
    re.compile(r"\bmkfs\b"),
    re.compile(r"\bdd\s+if="),
    re.compile(r"\bshutdown\b"),
    re.compile(r":\(\)\{.*\}"),
]


class ExecTool(Tool):
    name = "exec"
    description = "Execute a shell command and return its output."

    def __init__(self, config: ExecToolConfig) -> None:
        self._config = config

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute"},
                "working_dir": {"type": "string", "description": "Working directory (optional)"},
                "timeout": {"type": "integer", "description": f"Timeout in seconds (1-600, default {self._config.timeout})"},
            },
            "required": ["command"],
        }

    async def execute(self, command: str, working_dir: str | None = None, timeout: int | None = None, **_: Any) -> str:
        for pattern in _DENY_PATTERNS:
            if pattern.search(command):
                return f"Error: Command blocked by safety filter: {command}"

        to = min(timeout or self._config.timeout, 600)

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=working_dir,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=to)
            output = stdout.decode("utf-8", errors="replace")
        except asyncio.TimeoutError:
            proc.kill()
            return f"Error: Command timed out after {to}s: {command}"
        except Exception as e:
            return f"Error: {e}"

        exit_code = proc.returncode
        if len(output) > _MAX_OUTPUT_CHARS:
            half = _MAX_OUTPUT_CHARS // 2
            output = output[:half] + f"\n\n... [{len(output) - _MAX_OUTPUT_CHARS} chars truncated] ...\n\n" + output[-half:]

        header = f"[exit code: {exit_code}]"
        return f"{header}\n{output}" if output else header
