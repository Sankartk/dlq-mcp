"""Read the tool list from a running server, the same way a model's client would."""

from __future__ import annotations

from mcp import Client
from mcp.server.mcpserver import MCPServer

from .types import ToolSpec


async def load_specs(server: MCPServer) -> list[ToolSpec]:
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    return [
        ToolSpec(name=t.name, description=t.description or "", input_schema=t.input_schema)
        for t in tools
    ]
