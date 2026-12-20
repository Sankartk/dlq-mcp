from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx2
import pytest

from dlq_agent.agent import REPORT_SCHEMA, anthropic_tools, run_agent
from dlq_mcp.fake import FakeDlqTriage
from tests.conftest import connect


class Script:
    """Plays back a fixed list of model replies and records every request it receives."""

    def __init__(self, replies: list[list[dict[str, Any]]], *, cache_read: int = 0) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.cache_read = cache_read

    def client(self) -> anthropic.AsyncAnthropic:
        return anthropic.AsyncAnthropic(
            api_key="test",
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self._handle)),
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        content = self.replies.pop(0) if self.replies else [{"type": "text", "text": "done"}]
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        return httpx2.Response(
            200,
            json={
                "id": "msg",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": content,
                "stop_reason": stop,
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "cache_read_input_tokens": self.cache_read,
                    "cache_creation_input_tokens": 0,
                },
            },
        )


def use(name: str, args: dict[str, Any], id_: str = "t1") -> dict[str, Any]:
    return {"type": "tool_use", "id": id_, "name": name, "input": args}


def text(s: str) -> dict[str, Any]:
    return {"type": "text", "text": s}


async def test_tool_results_flow_back_to_the_model(fake: FakeDlqTriage) -> None:
    script = Script([[use("list_queues", {})], [text("3 groups, 22 pending.")]])
    async with connect(fake) as (mcp_client, _):
        run = await run_agent(script.client(), mcp_client, "what is failing?", model="m")
    assert run.final_text == "3 groups, 22 pending."
    assert [t.tool for t in run.turns] == ["list_queues"]
    second = script.requests[1]["messages"]
    assert second[-1]["role"] == "user" and second[-1]["content"][0]["type"] == "tool_result"
    assert "orders-dlq" in second[-1]["content"][0]["content"]
    assert second[-1]["content"][0]["tool_use_id"] == "t1"


async def test_the_loop_is_bounded(fake: FakeDlqTriage) -> None:
    script = Script([[use("list_queues", {}, f"t{i}")] for i in range(20)])
    async with connect(fake) as (mcp_client, _):
        run = await run_agent(script.client(), mcp_client, "loop", model="m", max_turns=3)
    assert run.stop_reason == "max_turns" and len(run.turns) == 3 and len(script.requests) == 3


async def test_a_bad_tool_call_becomes_an_error_result_not_a_crash(fake: FakeDlqTriage) -> None:
    script = Script([[use("no_such_tool", {})], [text("sorry")]])
    async with connect(fake) as (mcp_client, _):
        run = await run_agent(script.client(), mcp_client, "x", model="m")
    assert run.turns[0].is_error and run.final_text == "sorry"
    assert script.requests[1]["messages"][-1]["content"][0]["is_error"] is True


async def test_a_model_that_tries_a_live_replay_still_hits_the_guards(fake: FakeDlqTriage) -> None:
    live = {
        "queue": "orders-dlq",
        "group_key": "g-injected",
        "rate_per_second": 1000,
        "max_messages": 3,
    }
    script = Script([[use("start_replay", live)], [text("it refused")]])
    async with connect(fake) as (mcp_client, person):
        run = await run_agent(script.client(), mcp_client, "do it", model="m")
    assert fake.live_replays() == [] and person is not None and person.seen == []
    refused = script.requests[1]["messages"][-1]["content"][0]["content"]
    assert refused.startswith("Error:")
    assert run.turns[0].tool == "start_replay"


async def test_system_prompt_and_tools_carry_cache_markers(fake: FakeDlqTriage) -> None:
    script = Script([[text("hi")]])
    async with connect(fake) as (mcp_client, _):
        await run_agent(script.client(), mcp_client, "x", model="m")
    req = script.requests[0]
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert all("cache_control" not in t for t in req["tools"][:-1])
    assert "temperature" not in req


async def test_cache_usage_is_reported(fake: FakeDlqTriage) -> None:
    script = Script([[text("hi")]], cache_read=123)
    async with connect(fake) as (mcp_client, _):
        run = await run_agent(script.client(), mcp_client, "x", model="m")
    assert run.cache_read_tokens == 123


async def test_structured_report_sends_the_schema(fake: FakeDlqTriage) -> None:
    script = Script([[text("{}")]])
    async with connect(fake) as (mcp_client, _):
        await run_agent(script.client(), mcp_client, "x", model="m", structured_report=True)
    fmt = script.requests[0]["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"] == REPORT_SCHEMA


async def test_oversized_tool_output_is_clipped(
    fake: FakeDlqTriage, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dlq_agent.agent as agent

    monkeypatch.setattr(agent, "MAX_TOOL_RESULT_CHARS", 50)
    script = Script([[use("list_queues", {})], [text("ok")]])
    async with connect(fake) as (mcp_client, _):
        await agent.run_agent(script.client(), mcp_client, "x", model="m")
    sent = script.requests[1]["messages"][-1]["content"][0]["content"]
    assert sent.endswith("[truncated]") and len(sent) < 80


async def test_anthropic_tools_mirror_the_mcp_tools(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (mcp_client, _):
        mcp_tools = (await mcp_client.list_tools()).tools
    converted = anthropic_tools(mcp_tools)
    assert {t["name"] for t in converted} == {t.name for t in mcp_tools}
    assert all(t["input_schema"]["type"] == "object" for t in converted)
