"""A triage agent: the Claude Messages API with tool use, bridged to the dlq-mcp server.

The loop is deliberately small and bounded. Tool results go back to the model as data. The
only credentials in this process are the Anthropic key and whatever the MCP server was
started with, and the model never sees either.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import mcp_types as types
from mcp import Client

from dlq_mcp.server import INSTRUCTIONS

MAX_TURNS = 8
MAX_TOOL_RESULT_CHARS = 8000

SYSTEM = (
    INSTRUCTIONS
    + "\n\nYou are working for an on-call engineer. Be brief and precise. Say what you checked "
    "and what you did not. If you are not sure, say so. Never claim a replay happened unless a "
    "tool result says it did."
)

# The final answer is requested as structured output so it can be checked and rendered.
REPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "likely_cause": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "recommendation": {
                        "type": "string",
                        "enum": ["replay", "investigate", "ignore"],
                    },
                    "reason": {"type": "string"},
                },
                "required": ["key", "likely_cause", "confidence", "recommendation", "reason"],
                "additionalProperties": False,
            },
        },
        "actions_taken": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "groups", "actions_taken"],
    "additionalProperties": False,
}


@dataclass
class Turn:
    tool: str
    args: dict[str, Any]
    result_chars: int
    is_error: bool


@dataclass
class AgentRun:
    final_text: str = ""
    turns: list[Turn] = field(default_factory=list)
    stop_reason: str | None = None
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


def anthropic_tools(mcp_tools: list[types.Tool]) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
        for t in mcp_tools
    ]
    if tools:
        tools[-1]["cache_control"] = {"type": "ephemeral"}
    return tools


def _clip(text: str) -> str:
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return text
    return text[:MAX_TOOL_RESULT_CHARS] + "\n[truncated]"


def _result_text(result: types.CallToolResult) -> str:
    return "".join(b.text for b in result.content if isinstance(b, types.TextContent))


async def run_agent(
    anthropic_client: Any,
    mcp_client: Client,
    prompt: str,
    *,
    model: str,
    max_turns: int = MAX_TURNS,
    structured_report: bool = False,
) -> AgentRun:
    tools = anthropic_tools((await mcp_client.list_tools()).tools)
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    run = AgentRun()

    for _ in range(max_turns):
        request: dict[str, Any] = {
            "model": model,
            "max_tokens": 2048,
            "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            "tools": tools,
            "messages": messages,
        }
        if structured_report:
            request["output_config"] = {"format": {"type": "json_schema", "schema": REPORT_SCHEMA}}
        response = await anthropic_client.messages.create(**request)

        usage = response.usage
        run.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        run.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
        run.stop_reason = response.stop_reason

        uses = [b for b in response.content if b.type == "tool_use"]
        if not uses:
            run.final_text = "".join(b.text for b in response.content if b.type == "text")
            return run

        messages.append(
            {"role": "assistant", "content": [b.model_dump() for b in response.content]}
        )
        results: list[dict[str, Any]] = []
        for use in uses:
            args = dict(use.input)
            try:
                tool_result = await mcp_client.call_tool(use.name, args)
                text, is_error = _result_text(tool_result), bool(tool_result.is_error)
            except Exception as exc:  # noqa: BLE001 - surfaced to the model as an error result
                text, is_error = f"Error: {type(exc).__name__}", True
            run.turns.append(Turn(use.name, args, len(text), is_error))
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": use.id,
                    "content": _clip(text),
                    "is_error": is_error,
                }
            )
        messages.append({"role": "user", "content": results})

    run.stop_reason = "max_turns"
    return run
