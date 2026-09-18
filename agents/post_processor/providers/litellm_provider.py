"""LiteLLM-based multi-provider wrapper adapted from nanobot.

Supports: Anthropic, OpenAI, AWS Bedrock, GCP Vertex AI.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from agents.post_processor.providers.base import LLMProvider, LLMResponse, ToolCallRequest

logger = logging.getLogger(__name__)

# Models whose API rejects `temperature` (HTTP 400 "`temperature` is deprecated
# for this model"); litellm 1.83.0 still forwards it, so chat() omits it here.
# Matched against the model name with any "<provider>/" prefix stripped.
_NO_TEMPERATURE_MODELS = frozenset({"claude-sonnet-5"})


class LiteLLMProvider(LLMProvider):
    """Multi-provider LLM access via LiteLLM."""

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        default_model: str = "anthropic/claude-sonnet-5",
        extra_headers: dict[str, str] | None = None,
        provider_name: str | None = None,
        # AWS Bedrock
        aws_access_key_id: str | None = None,
        aws_secret_access_key: str | None = None,
        aws_region_name: str | None = None,
        aws_session_token: str | None = None,
        aws_profile: str | None = None,
        aws_role_arn: str | None = None,
        aws_session_name: str | None = None,
        # GCP Vertex AI
        vertex_project: str | None = None,
        vertex_location: str | None = None,
        vertex_credentials: str | None = None,
        # Prompt caching: 1-hour TTL on system+tools breakpoints (vs default 5min)
        cache_long_ttl: bool = False,
    ):
        self._default_model = default_model
        self._extra_headers = extra_headers or {}
        self._provider_name = provider_name
        self._cache_long_ttl = cache_long_ttl

        # Store cloud credentials for passing to litellm at call time
        self._aws_access_key_id = aws_access_key_id
        self._aws_secret_access_key = aws_secret_access_key
        self._aws_region_name = aws_region_name
        self._aws_session_token = aws_session_token
        self._aws_profile = aws_profile
        self._aws_role_arn = aws_role_arn
        self._aws_session_name = aws_session_name

        self._vertex_project = vertex_project
        self._vertex_location = vertex_location
        self._vertex_credentials = vertex_credentials

        self._setup_env(api_key, api_base, default_model)

    def _setup_env(self, api_key: str | None, api_base: str | None, model: str) -> None:
        """Set environment variables based on provider type."""
        if api_key:
            if "anthropic" in model or "claude" in model:
                os.environ.setdefault("ANTHROPIC_API_KEY", api_key)
            elif "openai" in model or "gpt" in model:
                os.environ.setdefault("OPENAI_API_KEY", api_key)
        if api_base:
            os.environ.setdefault("OPENAI_API_BASE", api_base)

        # AWS Bedrock — set env vars if provided (litellm reads these automatically)
        if self._aws_access_key_id:
            os.environ.setdefault("AWS_ACCESS_KEY_ID", self._aws_access_key_id)
        if self._aws_secret_access_key:
            os.environ.setdefault("AWS_SECRET_ACCESS_KEY", self._aws_secret_access_key)
        if self._aws_region_name:
            os.environ.setdefault("AWS_REGION_NAME", self._aws_region_name)
        if self._aws_session_token:
            os.environ.setdefault("AWS_SESSION_TOKEN", self._aws_session_token)
        if self._aws_profile:
            os.environ.setdefault("AWS_PROFILE", self._aws_profile)

        # GCP Vertex AI — set env vars if provided
        if self._vertex_project:
            os.environ.setdefault("VERTEXAI_PROJECT", self._vertex_project)
        if self._vertex_location:
            os.environ.setdefault("VERTEXAI_LOCATION", self._vertex_location)
        if self._vertex_credentials:
            os.environ.setdefault("GOOGLE_APPLICATION_CREDENTIALS", self._vertex_credentials)

    def get_default_model(self) -> str:
        return self._default_model

    def _supports_cache_control(self, model: str) -> bool:
        """Prompt caching is supported on Anthropic direct API only.

        Bedrock and Vertex AI do not support cache_control blocks — passing
        them causes request errors.
        """
        if model.startswith("bedrock/") or model.startswith("vertex_ai/"):
            return False
        return "anthropic" in model or "claude" in model

    def _apply_cache_control(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
        # 1-hour TTL applies to system + tools (stable prefix); tool-result
        # tail breakpoints stay at 5min since they're the most volatile of the
        # four and would re-write anyway as the loop advances.
        long_cc = {"type": "ephemeral", "ttl": "1h"} if self._cache_long_ttl else {"type": "ephemeral"}
        short_cc = {"type": "ephemeral"}

        msgs = []
        for msg in messages:
            m = dict(msg)
            if m.get("role") == "system":
                content = m.get("content", "")
                if isinstance(content, str):
                    m["content"] = [
                        {"type": "text", "text": content, "cache_control": dict(long_cc)}
                    ]
                elif isinstance(content, list):
                    # Multi-block system content (e.g. [instructions, skill]).
                    # Cache the TERMINAL block only — that's the cache prefix
                    # boundary. Copy each block dict so we don't alias the
                    # caller's inner structures.
                    blocks = [dict(b) for b in content]
                    for b in blocks[:-1]:
                        b.pop("cache_control", None)
                    blocks[-1]["cache_control"] = dict(long_cc)
                    m["content"] = blocks
            msgs.append(m)

        cached_tools = None
        if tools:
            cached_tools = list(tools)
            if cached_tools:
                last = dict(cached_tools[-1])
                fn = dict(last.get("function", {}))
                fn["cache_control"] = dict(long_cc)
                last["function"] = fn
                cached_tools[-1] = last

        # Decorate the last K=2 tool-result messages with cache_control to use
        # all 4 of Anthropic's allowed breakpoints (1 system + 1 tools + 2
        # tool-result-tail = 4 max). This implements the "incremental cache"
        # pattern: as the tool loop grows, the deepest breakpoint moves forward.
        #
        # CRITICAL: deep-copy the inner content list/dicts so we never mutate
        # caller's `messages`. The shallow `dict(msg)` in the loop above does
        # NOT cover the inner `content` list.
        tool_positions = [i for i, m in enumerate(msgs) if m.get("role") == "tool"]
        for i in tool_positions[-2:]:
            m = msgs[i]
            content = m.get("content")
            if isinstance(content, str):
                # OpenAI string content → Anthropic-native tool_result block list.
                m["content"] = [{
                    "type": "tool_result",
                    "tool_use_id": m.get("tool_call_id"),
                    "content": content,
                    "cache_control": dict(short_cc),
                }]
            elif isinstance(content, list):
                new_content = [dict(b) if isinstance(b, dict) else b for b in content]
                if new_content and isinstance(new_content[-1], dict):
                    new_content[-1]["cache_control"] = dict(short_cc)
                m["content"] = new_content

        return msgs, cached_tools

    def _build_cloud_kwargs(self, resolved_model: str) -> dict[str, Any]:
        """Build provider-specific kwargs for Bedrock / Vertex AI calls."""
        kwargs: dict[str, Any] = {}

        if resolved_model.startswith("bedrock/"):
            # Pass AWS credentials as litellm kwargs (preferred over env vars
            # because it avoids global state when multiple providers coexist).
            if self._aws_access_key_id:
                kwargs["aws_access_key_id"] = self._aws_access_key_id
            if self._aws_secret_access_key:
                kwargs["aws_secret_access_key"] = self._aws_secret_access_key
            if self._aws_region_name:
                kwargs["aws_region_name"] = self._aws_region_name
            if self._aws_session_token:
                kwargs["aws_session_token"] = self._aws_session_token
            if self._aws_role_arn:
                kwargs["aws_role_name"] = self._aws_role_arn
            if self._aws_session_name:
                kwargs["aws_session_name"] = self._aws_session_name

        elif resolved_model.startswith("vertex_ai/"):
            if self._vertex_project:
                kwargs["vertex_project"] = self._vertex_project
            if self._vertex_location:
                kwargs["vertex_location"] = self._vertex_location
            if self._vertex_credentials:
                kwargs["vertex_credentials"] = self._vertex_credentials

        return kwargs

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.3,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        try:
            import litellm
        except ImportError:
            raise ImportError("litellm is required: pip install litellm")

        resolved_model = model or self._default_model

        kwargs: dict[str, Any] = {
            "model": resolved_model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if resolved_model.rsplit("/", 1)[-1] not in _NO_TEMPERATURE_MODELS:
            kwargs["temperature"] = temperature

        if tools:
            kwargs["tools"] = tools
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort
        if self._extra_headers:
            kwargs["extra_headers"] = self._extra_headers

        # Inject cloud-provider-specific kwargs (AWS creds, Vertex project, etc.)
        kwargs.update(self._build_cloud_kwargs(resolved_model))

        # Apply prompt caching for Anthropic direct API only
        if self._supports_cache_control(resolved_model):
            kwargs["messages"], kwargs["tools"] = self._apply_cache_control(
                kwargs["messages"], kwargs.get("tools")
            )
            if kwargs["tools"] is None:
                kwargs.pop("tools", None)

        response = await litellm.acompletion(**kwargs)
        return self._parse_response(response)

    def _parse_response(self, response: Any) -> LLMResponse:
        choice = response.choices[0]
        msg = choice.message

        content = getattr(msg, "content", None)
        reasoning = getattr(msg, "reasoning_content", None)
        thinking = getattr(msg, "thinking_blocks", None)

        tool_calls: list[ToolCallRequest] = []
        if getattr(msg, "tool_calls", None):
            for tc in msg.tool_calls:
                fn = tc.function
                args_str = fn.arguments or "{}"
                try:
                    args = json.loads(args_str)
                except json.JSONDecodeError:
                    args = {"raw": args_str}
                tool_calls.append(ToolCallRequest(
                    id=tc.id,
                    name=fn.name,
                    arguments=args,
                ))

        usage = {}
        if hasattr(response, "usage") and response.usage:
            u = response.usage
            top_read = getattr(u, "cache_read_input_tokens", 0) or 0
            details = getattr(u, "prompt_tokens_details", None)
            nested_read = (getattr(details, "cached_tokens", 0) or 0) if details else 0
            if top_read and nested_read and top_read != nested_read:
                logger.warning(
                    "cache_read_input_tokens mismatch: top=%d nested=%d (taking max)",
                    top_read, nested_read,
                )
            cache_read = max(top_read, nested_read)

            cc = getattr(u, "cache_creation", None)
            w5m = int(getattr(cc, "ephemeral_5m_input_tokens", 0) or 0) if cc else 0
            w1h = int(getattr(cc, "ephemeral_1h_input_tokens", 0) or 0) if cc else 0

            usage = {
                "prompt_tokens": getattr(u, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(u, "completion_tokens", 0) or 0,
                "total_tokens": getattr(u, "total_tokens", 0) or 0,
                "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
                "cache_read_input_tokens": cache_read,
                "cache_creation_5m_input_tokens": w5m,
                "cache_creation_1h_input_tokens": w1h,
            }

        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            finish_reason=getattr(choice, "finish_reason", "stop") or "stop",
            usage=usage,
            reasoning_content=reasoning,
            thinking_blocks=thinking,
            model=getattr(response, "model", "") or "",
        )
