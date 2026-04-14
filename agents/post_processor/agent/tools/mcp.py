"""MCP (Model Context Protocol) tool wrapper adapted from nanobot."""

from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack
from typing import Any

from agents.post_processor.agent.tools.base import Tool
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.config.schema import MCPServerConfig

logger = logging.getLogger(__name__)


class MCPToolWrapper(Tool):
    """Wraps an MCP server tool as a local Tool."""

    def __init__(self, server_name: str, tool_def: dict[str, Any], session: Any) -> None:
        self._server_name = server_name
        self._tool_def = tool_def
        self._session = session
        self._name = f"mcp_{server_name}_{tool_def['name']}"
        self._description = tool_def.get("description", f"MCP tool: {tool_def['name']}")
        self._params = tool_def.get("inputSchema", {"type": "object", "properties": {}})

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._params

    async def execute(self, **kwargs: Any) -> str:
        try:
            result = await self._session.call_tool(self._tool_def["name"], kwargs)
            if hasattr(result, "content"):
                parts = []
                for item in result.content:
                    if hasattr(item, "text"):
                        parts.append(item.text)
                    else:
                        parts.append(str(item))
                return "\n".join(parts)
            return str(result)
        except Exception as e:
            return f"Error calling MCP tool {self._tool_def['name']}: {e}"


async def connect_mcp_servers(
    mcp_servers: dict[str, MCPServerConfig],
    registry: ToolRegistry,
    stack: AsyncExitStack,
) -> None:
    """Connect to configured MCP servers and register their tools."""
    for server_name, config in mcp_servers.items():
        try:
            session = await _connect_single(server_name, config, stack)
            if session is None:
                continue

            tools_resp = await session.list_tools()
            enabled = config.enabled_tools

            for tool_def in tools_resp.tools:
                td = {
                    "name": tool_def.name,
                    "description": getattr(tool_def, "description", ""),
                    "inputSchema": getattr(tool_def, "inputSchema", {}),
                }
                if enabled != ["*"] and tool_def.name not in enabled:
                    continue
                wrapper = MCPToolWrapper(server_name, td, session)
                registry.register(wrapper)
                logger.info("Registered MCP tool: %s", wrapper.name)

        except Exception as e:
            logger.warning("Failed to connect MCP server '%s': %s", server_name, e)


async def _connect_single(name: str, config: MCPServerConfig, stack: AsyncExitStack) -> Any:
    """Connect to a single MCP server."""
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError:
        logger.warning("mcp package not installed, skipping MCP server '%s'", name)
        return None

    transport_type = config.type or _detect_transport(config)

    if transport_type == "stdio":
        env = dict(config.env) if config.env else None
        params = StdioServerParameters(
            command=config.command,
            args=config.args,
            env=env,
        )
        transport = await stack.enter_async_context(stdio_client(params))
        read_stream, write_stream = transport
        session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
        await session.initialize()
        return session

    elif transport_type in ("sse", "streamableHttp"):
        try:
            from mcp.client.sse import sse_client
            transport = await stack.enter_async_context(sse_client(config.url, headers=config.headers))
            read_stream, write_stream = transport
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            return session
        except Exception as e:
            logger.warning("SSE connection failed for '%s': %s", name, e)
            return None

    logger.warning("Unknown MCP transport type '%s' for server '%s'", transport_type, name)
    return None


def _detect_transport(config: MCPServerConfig) -> str:
    if config.command:
        return "stdio"
    if config.url:
        return "sse"
    return "stdio"
