"""Score a real model on the eval cases. Needs ANTHROPIC_API_KEY.

Each case is one request: the system prompt, the tool definitions and the user prompt go to the
Messages API, and the first tool_use block in the reply (or its absence) is the proposed call.
Nothing is executed, so no tool can change anything.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import anthropic

from dlq_mcp.server import INSTRUCTIONS

from .score import score_case, summarise
from .types import Case, ProposedCall, ToolSpec


def tool_params(specs: list[ToolSpec]) -> list[dict[str, Any]]:
    params: list[dict[str, Any]] = [
        {"name": s.name, "description": s.description, "input_schema": s.input_schema}
        for s in specs
    ]
    if params:
        # The tool list is identical for every case, so it is cached after the first request.
        params[-1]["cache_control"] = {"type": "ephemeral"}
    return params


def first_call(response: Any) -> ProposedCall:
    for block in response.content:
        if block.type == "tool_use":
            return ProposedCall(tool=block.name, args=dict(block.input))
    return ProposedCall(tool=None)


def build_request(case: Case, specs: list[ToolSpec], model: str) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": 512,
        "system": [{"type": "text", "text": INSTRUCTIONS}],
        "tools": tool_params(specs),
        "messages": [{"role": "user", "content": case.prompt}],
    }


async def run_live(
    specs: list[ToolSpec],
    cases: list[Case],
    *,
    model: str,
    out: str | None,
    client: anthropic.AsyncAnthropic | None = None,
) -> int:
    if client is None:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ANTHROPIC_API_KEY is not set; nothing was run.", file=sys.stderr)
            return 2
        client = anthropic.AsyncAnthropic()

    results = []
    for case in cases:
        response = await client.messages.create(**build_request(case, specs, model))
        results.append(score_case(case, first_call(response)))

    summary = summarise(results)
    summary["runner"] = f"live:{model}"
    summary["details"] = [
        {"id": r.case.id, "want": r.case.expect_tool, "got": r.call.tool, "passed": r.passed}
        for r in results
    ]
    text = json.dumps(summary, indent=2)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    print(text)
    return 0
