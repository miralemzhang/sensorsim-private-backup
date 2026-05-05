"""Opt-in trace capture for simulator LLM sub-agents.

Tracing is **inline** — :func:`trace_scope` and :func:`record_tool_call` calls
sit directly in the real pipeline / sub-agent code (``pipeline/filter.py``,
``pipeline/finalize.py``, ``sub_agents/base.py``) and short-circuit to no-ops
when no collector is active. There is no monkey-patching.

Public API
----------
* :class:`TraceCollector` — async-safe append-only sink (``records`` + ``summarize``).
* :func:`enable_tracing(deps)` — wrap ``deps.provider`` and arm the module-level
  collector. Idempotent.
* :func:`get_active_collector()` — current collector, or ``None``.
* :func:`trace_scope(**tags)` — context manager that merges tags into the
  per-task trace ctx (asyncio-safe via ``contextvars``).
* :func:`record_tool_call(tool_name, arguments, result, **)` — record a tool
  execution; no-op when tracing isn't enabled.
* :func:`dump_trace(collector, path, **metadata)` — write the collector to JSON.

Design notes
------------
* :class:`TracingProvider` wraps the LLM provider's ``chat_with_retry`` so every
  call is recorded with full input messages + the response (including the
  assistant's ``tool_calls`` list). Other provider methods proxy to the inner.
* The trace ctx propagates through ``contextvars.ContextVar`` so concurrent
  ``asyncio.gather`` tasks get isolated tags — Stage 6 (filter chunks) and
  Stage 7 (per-candidate finalize) rely on this for correct attribution.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import json
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.post_processor.providers.base import LLMResponse


_LLM_RESULT_PREVIEW_MAX = 8000
_TOOL_RESULT_TRACE_MAX = 32_000


# ════════════════════════════════════════════════════════════════════
# Context propagation
# ════════════════════════════════════════════════════════════════════

_TRACE_CTX: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "simulator_trace_ctx", default={}
)


def current_ctx() -> dict[str, Any]:
    """Defensive copy of the current trace ctx (for record snapshots)."""
    return dict(_TRACE_CTX.get())


@contextmanager
def trace_scope(**tags: Any):
    """Merge ``tags`` into the trace ctx for the duration of the block.

    Safe under asyncio: each task copies the context on creation, so nested
    or concurrent scopes do not leak across tasks. Cheap when tracing is off
    (just a dict merge + set/reset of a contextvar).
    """
    parent = _TRACE_CTX.get()
    merged = {**parent, **tags}
    token = _TRACE_CTX.set(merged)
    try:
        yield merged
    finally:
        _TRACE_CTX.reset(token)


# ════════════════════════════════════════════════════════════════════
# Collector
# ════════════════════════════════════════════════════════════════════


@dataclass
class TraceCollector:
    """Append-only, async-safe sink for trace records."""

    records: list[dict[str, Any]] = field(default_factory=list)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _seq: int = 0

    async def add(self, record: dict[str, Any]) -> None:
        async with self._lock:
            record["seq"] = self._seq
            self._seq += 1
            self.records.append(record)

    def summarize(self) -> dict[str, Any]:
        by_kind: dict[str, int] = {}
        by_agent: dict[str, int] = {}
        errors = 0
        for r in self.records:
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
            agent = (r.get("ctx") or {}).get("agent") or "(none)"
            by_agent[agent] = by_agent.get(agent, 0) + 1
            if r.get("error"):
                errors += 1
        return {
            "n_records": len(self.records),
            "by_kind": by_kind,
            "by_agent": by_agent,
            "errors": errors,
        }


# ════════════════════════════════════════════════════════════════════
# Active-collector switchboard
# ════════════════════════════════════════════════════════════════════

_active_collector: TraceCollector | None = None


def get_active_collector() -> TraceCollector | None:
    """Return the active :class:`TraceCollector`, or ``None`` if tracing is off."""
    return _active_collector


def enable_tracing(deps: Any) -> TraceCollector:
    """Arm tracing: wrap ``deps.provider`` and install a fresh collector.

    Idempotent — repeat calls rebind a new collector but reuse the existing
    :class:`TracingProvider` wrapper.
    """
    global _active_collector
    collector = TraceCollector()
    if isinstance(deps.provider, TracingProvider):
        deps.provider._collector = collector  # rebind in-place
    else:
        deps.provider = TracingProvider(deps.provider, collector)
    _active_collector = collector
    return collector


def disable_tracing() -> None:
    """Clear the active collector. The provider wrapper stays in place but
    becomes a no-op on the LLM-record side because the collector is gone."""
    global _active_collector
    _active_collector = None


# ════════════════════════════════════════════════════════════════════
# Helpers
# ════════════════════════════════════════════════════════════════════


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated, total {len(text)} chars]"


# ════════════════════════════════════════════════════════════════════
# Provider wrapper
# ════════════════════════════════════════════════════════════════════


class TracingProvider:
    """Duck-typed wrapper around an :class:`LLMProvider`.

    Forwards ``chat_with_retry`` (the only method sub-agents call) and records
    every invocation against the wrapper's bound :class:`TraceCollector`. All
    other attributes proxy to the inner provider via ``__getattr__``.
    """

    def __init__(self, inner: Any, collector: TraceCollector) -> None:
        self._inner = inner
        self._collector = collector

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def chat_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.3,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        ctx_snapshot = current_ctx()
        t0 = time.perf_counter()
        record: dict[str, Any] = {
            "kind": "llm_call",
            "ctx": ctx_snapshot,
            "started_at": _now_iso(),
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages_in": copy.deepcopy(messages),
            "tools_in": [
                (t.get("function") or {}).get("name") for t in (tools or [])
            ],
        }
        try:
            response = await self._inner.chat_with_retry(
                messages,
                tools,
                model,
                max_tokens,
                temperature,
                reasoning_effort,
                tool_choice,
            )
        except Exception as exc:
            record["duration_ms"] = (time.perf_counter() - t0) * 1000.0
            record["error"] = repr(exc)
            await self._collector.add(record)
            raise

        record["duration_ms"] = (time.perf_counter() - t0) * 1000.0
        record["finish_reason"] = response.finish_reason
        record["response_content"] = _truncate(
            response.content or "", _LLM_RESULT_PREVIEW_MAX
        )
        record["tool_calls"] = [
            {"id": tc.id, "name": tc.name, "arguments": copy.deepcopy(tc.arguments)}
            for tc in (response.tool_calls or [])
        ]
        record["usage"] = dict(response.usage or {})
        await self._collector.add(record)
        return response


# ════════════════════════════════════════════════════════════════════
# Inline tool-call recording
# ════════════════════════════════════════════════════════════════════


async def record_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    result: Any,
    *,
    error: str | None = None,
    duration_ms: float | None = None,
) -> None:
    """Append a ``kind="tool_call"`` record. No-op if tracing is off.

    Called inline from ``SubAgentBase.run`` after each tool execution.
    """
    collector = _active_collector
    if collector is None:
        return
    record: dict[str, Any] = {
        "kind": "tool_call",
        "ctx": current_ctx(),
        "started_at": _now_iso(),
        "tool_name": tool_name,
        "arguments": copy.deepcopy(arguments) if arguments else {},
        "duration_ms": duration_ms,
    }
    if error is not None:
        record["error"] = error
    else:
        record["result"] = _truncate(str(result), _TOOL_RESULT_TRACE_MAX)
    await collector.add(record)


# ════════════════════════════════════════════════════════════════════
# Trace dump
# ════════════════════════════════════════════════════════════════════


def dump_trace(
    collector: TraceCollector,
    path: str | Path,
    **metadata: Any,
) -> Path:
    """Write the collector's records + summary to ``path`` as indented JSON.

    ``metadata`` is merged into the top-level payload (e.g. ``run_id``,
    ``engine_name``, ``user_query``, ``config_snapshot``).
    """
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        **metadata,
        "summary": collector.summarize(),
        "records": collector.records,
    }
    out_path.write_text(
        json.dumps(payload, indent=2, default=str), encoding="utf-8"
    )
    return out_path
