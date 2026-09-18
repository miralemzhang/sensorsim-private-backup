"""Provider registry — creates the appropriate LLMProvider from config.

Supports: Anthropic (direct), OpenAI, AWS Bedrock, GCP Vertex AI.
"""

from __future__ import annotations

import os

from agents.post_processor.config.schema import Config
from agents.post_processor.providers.base import LLMProvider
from agents.post_processor.providers.litellm_provider import LiteLLMProvider


def _detect_provider(model: str) -> str:
    """Auto-detect provider from model string prefix."""
    if model.startswith("bedrock/"):
        return "bedrock"
    if model.startswith("vertex_ai/"):
        return "vertex_ai"
    if model.startswith("openai/") or "gpt" in model:
        return "openai"
    if model.startswith("anthropic/") or "claude" in model:
        return "anthropic"
    # Fallback
    return "anthropic"


def _resolve_env(value: str) -> str:
    """Resolve a config value: return as-is, or read from env if empty / placeholder."""
    if not value or value.startswith("${"):
        return ""
    return value


def create_provider(config: Config) -> LLMProvider:
    """Create an LLM provider from configuration."""
    defaults = config.agents.defaults
    model = defaults.model

    provider_name = defaults.provider
    if provider_name == "auto":
        provider_name = _detect_provider(model)
    long_ttl = bool(getattr(defaults, "prompt_cache_long_ttl", False))

    # ── Anthropic (direct API) ──────────────────────────────────────
    if provider_name == "anthropic":
        api_key = config.get_api_key("anthropic")
        return LiteLLMProvider(
            api_key=api_key,
            default_model=model,
            provider_name=provider_name,
            cache_long_ttl=long_ttl,
        )

    # ── OpenAI ──────────────────────────────────────────────────────
    if provider_name == "openai":
        api_key = config.get_api_key("openai")
        return LiteLLMProvider(
            api_key=api_key,
            default_model=model,
            provider_name=provider_name,
        )

    # ── AWS Bedrock ─────────────────────────────────────────────────
    if provider_name == "bedrock":
        bc = config.get_bedrock_config()
        return LiteLLMProvider(
            default_model=model,
            provider_name=provider_name,
            aws_access_key_id=_resolve_env(bc.aws_access_key_id) or os.environ.get("AWS_ACCESS_KEY_ID"),
            aws_secret_access_key=_resolve_env(bc.aws_secret_access_key) or os.environ.get("AWS_SECRET_ACCESS_KEY"),
            aws_region_name=_resolve_env(bc.aws_region_name) or os.environ.get("AWS_REGION_NAME") or os.environ.get("AWS_REGION", "us-west-2"),
            aws_session_token=_resolve_env(bc.aws_session_token) or os.environ.get("AWS_SESSION_TOKEN"),
            aws_profile=_resolve_env(bc.aws_profile) or os.environ.get("AWS_PROFILE"),
            aws_role_arn=_resolve_env(bc.aws_role_arn) or None,
            aws_session_name=_resolve_env(bc.aws_session_name) or None,
        )

    # ── GCP Vertex AI ───────────────────────────────────────────────
    if provider_name == "vertex_ai":
        vc = config.get_vertex_ai_config()
        return LiteLLMProvider(
            default_model=model,
            provider_name=provider_name,
            vertex_project=(
                _resolve_env(vc.vertex_project)
                or os.environ.get("VERTEXAI_PROJECT")
                or os.environ.get("GOOGLE_CLOUD_PROJECT")
            ),
            vertex_location=(
                _resolve_env(vc.vertex_location)
                or os.environ.get("VERTEXAI_LOCATION")
                or os.environ.get("GOOGLE_CLOUD_LOCATION", "us-east5")
            ),
            vertex_credentials=(
                _resolve_env(vc.vertex_credentials)
                or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
            ),
        )

    # ── Fallback: treat as Anthropic ────────────────────────────────
    return LiteLLMProvider(
        api_key=config.get_api_key("anthropic"),
        default_model=model,
        provider_name=provider_name,
        cache_long_ttl=long_ttl,
    )
