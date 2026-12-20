from __future__ import annotations

import json

import pytest
from mcp import Client

from dlq_mcp.client import Settings
from dlq_mcp.fake import FakeDlqTriage
from dlq_mcp.server import build_server
from tests.conftest import TIMEOUT_GROUP, Confirmations, connect, text_of

READ_ONLY = {"list_queues", "get_group", "list_replays", "get_replay", "get_audit_log"}
WRITE = {"replay_dry_run", "start_replay", "cancel_replay"}
LIVE = {**TIMEOUT_GROUP, "rate_per_second": 1, "max_messages": 5}


async def test_exposes_the_expected_tools_with_descriptions(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == READ_ONLY | WRITE
    for t in tools.values():
        assert t.description and len(t.description) > 40, t.name


async def test_read_only_tools_are_annotated_read_only(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        tools = (await client.list_tools()).tools
    for t in tools:
        hint = t.annotations.read_only_hint if t.annotations else None
        assert hint is (t.name in READ_ONLY), t.name


async def test_resources_and_prompts_are_exposed(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        uris = {str(r.uri) for r in (await client.list_resources()).resources}
        prompts = {p.name for p in (await client.list_prompts()).prompts}
        res = await client.read_resource("dlq://queues")
    assert "dlq://queues" in uris
    assert prompts == {"triage_queue", "write_incident_note"}
    assert "orders-dlq" in res.contents[0].text  # type: ignore[union-attr]


async def test_list_queues_returns_groups_with_untrusted_notice(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        data = json.loads(text_of(await client.call_tool("list_queues", {})))
    assert "untrusted" in data["note"]
    keys = {g["key"] for g in data["queues"][0]["groups"]}
    assert keys == {"g-timeout", "g-schema", "g-injected"}


async def test_injection_text_is_cleaned_before_the_model_sees_it(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        out = text_of(
            await client.call_tool("get_group", {"queue": "orders-dlq", "group_key": "g-injected"})
        )
    assert "\u202e" not in out
    # Still shown, because it is data the operator may need to see, but flagged as untrusted.
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in out and "untrusted" in out


async def test_message_bodies_are_never_requested(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        await client.call_tool("list_queues", {})
        await client.call_tool("get_group", TIMEOUT_GROUP)
    for req in fake.requests:
        assert "body" not in req["query"] and "attributes" not in req["query"]


async def test_unknown_group_gets_a_helpful_message(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        out = text_of(
            await client.call_tool("get_group", {"queue": "orders-dlq", "group_key": "x"})
        )
    assert "list_queues" in out


async def test_read_tools_use_the_viewer_token_only(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        await client.call_tool("list_queues", {})
        await client.call_tool("get_group", TIMEOUT_GROUP)
    assert {r["role"] for r in fake.requests} == {"viewer"}


async def test_dry_run_sends_nothing_live(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        out = text_of(await client.call_tool("replay_dry_run", TIMEOUT_GROUP))
    assert json.loads(out)["job"]["dryRun"] is True
    assert fake.live_replays() == []


async def test_live_replay_without_a_dry_run_is_refused(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, person):
        out = text_of(await client.call_tool("start_replay", LIVE))
    assert out.startswith("Error:") and "dry run" in out
    assert fake.live_replays() == [] and person is not None and person.seen == []


async def test_live_replay_after_dry_run_and_confirmation_goes_through(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, person):
        await client.call_tool("replay_dry_run", TIMEOUT_GROUP)
        out = text_of(await client.call_tool("start_replay", LIVE))
    assert json.loads(out)["job"]["dryRun"] is False
    assert len(fake.live_replays()) == 1
    assert person is not None and len(person.seen) == 1 and "orders-dlq" in person.seen[0]


async def test_a_dry_run_authorises_only_one_live_replay(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        await client.call_tool("replay_dry_run", TIMEOUT_GROUP)
        await client.call_tool("start_replay", LIVE)
        second = text_of(await client.call_tool("start_replay", LIVE))
    assert second.startswith("Error:") and len(fake.live_replays()) == 1


async def test_declined_confirmation_sends_nothing(fake: FakeDlqTriage) -> None:
    async with connect(fake, person=Confirmations("decline")) as (client, _):
        await client.call_tool("replay_dry_run", TIMEOUT_GROUP)
        out = text_of(await client.call_tool("start_replay", LIVE))
    assert "did not confirm" in out and fake.live_replays() == []


async def test_confirmation_with_the_box_unticked_sends_nothing(fake: FakeDlqTriage) -> None:
    async with connect(fake, person=Confirmations("accept", confirm=False)) as (client, _):
        await client.call_tool("replay_dry_run", TIMEOUT_GROUP)
        await client.call_tool("start_replay", LIVE)
    assert fake.live_replays() == []


async def test_client_that_cannot_ask_a_person_cannot_replay(fake: FakeDlqTriage) -> None:
    # The client library refuses the confirmation request itself, so the call errors out
    # before it can be answered. Either way, nothing is sent.
    with pytest.raises(BaseException) as info:  # anyio wraps the error in an exception group
        async with connect(fake, person=False) as (client, _):
            await client.call_tool("replay_dry_run", TIMEOUT_GROUP)
            await client.call_tool("start_replay", LIVE)
    assert "Elicitation not supported" in repr(info.value)
    assert fake.live_replays() == []


async def test_server_without_operator_token_cannot_change_anything(fake: FakeDlqTriage) -> None:
    async with connect(fake, operator=False) as (client, _):
        calls = {
            "replay_dry_run": TIMEOUT_GROUP,
            "start_replay": LIVE,
            "cancel_replay": {"job_id": "job-1"},
        }
        for name, args in calls.items():
            out = text_of(await client.call_tool(name, args))
            assert out.startswith("Error:") and "operator" in out, name
    assert fake.mutations() == []


async def test_rate_and_count_caps_are_enforced(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        await client.call_tool("replay_dry_run", TIMEOUT_GROUP)
        for rate, n in ((1000, 5), (1, 100000)):
            args = {**TIMEOUT_GROUP, "rate_per_second": rate, "max_messages": n}
            assert text_of(await client.call_tool("start_replay", args)).startswith("Error:")
    assert fake.live_replays() == []


async def test_cancel_and_status_round_trip(fake: FakeDlqTriage) -> None:
    async with connect(fake) as (client, _):
        await client.call_tool("replay_dry_run", TIMEOUT_GROUP)
        started = json.loads(text_of(await client.call_tool("start_replay", LIVE)))
        job_id = started["job"]["id"]
        assert text_of(await client.call_tool("cancel_replay", {"job_id": job_id})) == "Cancelled."
        shown = json.loads(text_of(await client.call_tool("get_replay", {"job_id": job_id})))
    assert shown["status"] == "cancelled"


async def test_errors_do_not_leak_internals(fake: FakeDlqTriage) -> None:
    bad = build_server(Settings("http://dlq.test", "wrong-token"), transport=fake.transport())
    async with Client(bad) as client:
        out = text_of(await client.call_tool("list_queues", {}))
    assert out == "Error: dlq-triage rejected the token (401)"
    assert "Traceback" not in out and "wrong-token" not in out
