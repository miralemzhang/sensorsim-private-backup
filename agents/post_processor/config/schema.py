"""Simplified configuration schema adapted from nanobot."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentDefaults(BaseModel):
    workspace: str = "agents/post_processor/workspace"
    model: str = "anthropic/claude-sonnet-5"
    provider: str = "auto"
    max_tokens: int = 4096
    context_window_tokens: int = 65_536
    temperature: float = 0.3
    max_tool_iterations: int = 40
    reasoning_effort: str | None = None
    # Anthropic direct API only: put 1-hour TTL cache breakpoints on the
    # system prompt + tool definitions (default 5 minutes). Worth it when the
    # same prefix is reused across many calls spread over a long job.
    prompt_cache_long_ttl: bool = False


class AgentsConfig(BaseModel):
    defaults: AgentDefaults = Field(default_factory=AgentDefaults)
    # Per-agent overrides — keys match AgentDefaults fields.
    # Any field set here takes precedence over defaults for that agent.
    # The simulator block additionally carries multi-agent knobs
    # (architecture, max_revisions, models, temperatures, …). Those are
    # consumed by agents/simulator/agent/deps.py:SimulatorSettings directly.
    simulator: dict[str, Any] = Field(default_factory=dict)
    post_processor: dict[str, Any] = Field(default_factory=dict)


class ProviderConfig(BaseModel):
    api_key: str = ""
    api_base: str = ""


class BedrockProviderConfig(BaseModel):
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region_name: str = "us-west-2"
    aws_session_token: str = ""
    aws_profile: str = ""
    aws_role_arn: str = ""
    aws_session_name: str = ""


class VertexAIProviderConfig(BaseModel):
    vertex_project: str = ""
    vertex_location: str = "us-east5"
    vertex_credentials: str = ""  # path to service account JSON, or JSON string


class ProvidersConfig(BaseModel):
    anthropic: ProviderConfig = Field(default_factory=ProviderConfig)
    openai: ProviderConfig = Field(default_factory=ProviderConfig)
    bedrock: BedrockProviderConfig = Field(default_factory=BedrockProviderConfig)
    vertex_ai: VertexAIProviderConfig = Field(default_factory=VertexAIProviderConfig)


class WebSearchConfig(BaseModel):
    provider: str = "duckduckgo"
    api_key: str = ""
    base_url: str = ""
    max_results: int = 5


class WebConfig(BaseModel):
    search: WebSearchConfig = Field(default_factory=WebSearchConfig)
    proxy: str = ""


class ExecToolConfig(BaseModel):
    timeout: int = 120
    path_append: str = ""


class MCPServerConfig(BaseModel):
    type: Literal["stdio", "sse", "streamableHttp"] | None = None
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    tool_timeout: int = 30
    enabled_tools: list[str] = Field(default_factory=lambda: ["*"])


class ToolsConfig(BaseModel):
    web: WebConfig = Field(default_factory=WebConfig)
    exec: ExecToolConfig = Field(default_factory=ExecToolConfig)
    restrict_to_workspace: bool = False
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)


class Config(BaseModel):
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)

    def for_agent(self, agent_name: str) -> "Config":
        """Return a copy with agent-specific overrides merged into defaults.

        Usage::

            root_config = Config.from_yaml("config.yaml")
            sim_config = root_config.for_agent("simulator")
            pp_config  = root_config.for_agent("post_processor")
        """
        overrides: dict[str, Any] = getattr(self.agents, agent_name, {})
        if not overrides:
            return self
        merged = self.model_copy(deep=True)
        for key, value in overrides.items():
            if hasattr(merged.agents.defaults, key):
                setattr(merged.agents.defaults, key, value)
        return merged

    @property
    def workspace_path(self) -> Path:
        return Path(self.agents.defaults.workspace).expanduser()

    def get_api_key(self, provider_name: str | None = None) -> str | None:
        """Resolve API key from config value or environment variable.

        Priority: config.yaml explicit value > .env / environment variable.
        """
        name = provider_name or self.agents.defaults.provider
        if name == "auto" or "anthropic" in (name or ""):
            return self.providers.anthropic.api_key or os.environ.get("ANTHROPIC_API_KEY") or None
        if "openai" in (name or ""):
            return self.providers.openai.api_key or os.environ.get("OPENAI_API_KEY") or None
        # Bedrock and Vertex AI use their own credential mechanisms, not a single api_key
        return None

    def get_bedrock_config(self) -> BedrockProviderConfig:
        return self.providers.bedrock

    def get_vertex_ai_config(self) -> VertexAIProviderConfig:
        return self.providers.vertex_ai

    @classmethod
    def from_yaml(cls, path: str | Path) -> Config:
        from agents.post_processor.config.loader import load_config
        return load_config(path)
