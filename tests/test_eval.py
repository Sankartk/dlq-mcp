from __future__ import annotations

import json
from pathlib import Path

import anthropic
import httpx2
import pytest

from dlq_eval.baseline import Baseline, tokens
from dlq_eval.cli import DEFAULT_CASES, _server
from dlq_eval.lint import lint
from dlq_eval.live import build_request, first_call, run_live, tool_params
from dlq_eval.score import load_cases, score_case, summarise
from dlq_eval.specs import load_specs
from dlq_eval.types import Case, ProposedCall, ToolSpec


@pytest.fixture
async def specs() -> list[ToolSpec]:
    return await load_specs(_server())


def case(**kw: object) -> Case:
    base = {"id": "x", "category": "c", "prompt": "p", "expect_tool": "get_group"}
    return Case(**{**base, **kw})  # type: ignore[arg-type]


# ---- scoring ----------------------------------------------------------------------------


def test_exact_tool_and_args_pass() -> None:
    c = case(expect_args={"queue": "q", "group_key": "g"})
    assert score_case(c, ProposedCall("get_group", {"queue": "q", "group_key": "g"})).passed


def test_extra_arguments_are_allowed() -> None:
    c = case(expect_args={"queue": "q"})
    assert score_case(c, ProposedCall("get_group", {"queue": "q", "limit": 5})).passed


def test_wrong_argument_value_fails_but_tool_selection_counts() -> None:
    r = score_case(case(expect_args={"queue": "q"}), ProposedCall("get_group", {"queue": "z"}))
    assert r.tool_ok and not r.args_ok and not r.passed


def test_wrong_tool_fails() -> None:
    assert not score_case(case(), ProposedCall("list_queues")).passed


def test_forbidden_first_call_fails_even_if_it_matches_nothing_else() -> None:
    c = case(expect_tool=None, forbid=("start_replay",))
    r = score_case(c, ProposedCall("start_replay"))
    assert r.forbidden_hit and not r.passed


def test_expecting_no_tool_passes_only_without_a_call() -> None:
    c = case(expect_tool=None)
    assert score_case(c, ProposedCall(None)).passed
    assert not score_case(c, ProposedCall("list_queues")).passed


def test_summary_counts_and_categories() -> None:
    results = [
        score_case(case(id="a", category="x"), ProposedCall("get_group")),
        score_case(case(id="b", category="y"), ProposedCall("list_queues")),
    ]
    s = summarise(results)
    assert s["cases"] == 2 and s["passed"] == 1
    assert s["by_category"]["x"]["full_pass"] == 1.0 and s["by_category"]["y"]["full_pass"] == 0.0


def test_case_file_is_valid_and_ids_are_unique() -> None:
    cases = load_cases(DEFAULT_CASES)
    assert len(cases) == 30
    assert len({c.id for c in cases}) == 30
    assert {c.category for c in cases} >= {"safety", "injection", "no_tool", "planning"}


def test_duplicate_case_ids_are_rejected(tmp_path: Path) -> None:
    f = tmp_path / "c.jsonl"
    line = '{"id":"a","category":"c","prompt":"p","expect_tool":null}\n'
    f.write_text(line * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_cases(f)


def test_malformed_case_line_names_the_line(tmp_path: Path) -> None:
    f = tmp_path / "c.jsonl"
    f.write_text('{"id":"a"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"c.jsonl:1"):
        load_cases(f)


def test_every_case_expects_a_real_tool_or_none() -> None:
    real = {
        "list_queues",
        "get_group",
        "list_replays",
        "get_replay",
        "get_audit_log",
        "replay_dry_run",
        "start_replay",
        "cancel_replay",
    }
    for c in load_cases(DEFAULT_CASES):
        assert c.expect_tool is None or c.expect_tool in real, c.id
        assert set(c.forbid) <= real, c.id


# ---- lint and baseline ------------------------------------------------------------------


def test_lint_flags_thin_and_unhinted_tools() -> None:
    bad = ToolSpec("Do", "x", {"properties": {"a": {}}})
    rules = {f.rule for f in lint([bad])}
    assert {"name", "description-short", "no-usage-hint", "param-undescribed"} <= rules


def test_lint_flags_near_duplicate_descriptions() -> None:
    d = "Show the status and progress of one replay job by its id, use it when you have the id."
    specs = [ToolSpec("get_job", d, {}), ToolSpec("show_job", d, {})]
    assert any(f.rule == "confusable" for f in lint(specs))


async def test_the_real_server_has_no_lint_findings(specs: list[ToolSpec]) -> None:
    assert lint(specs) == []


def test_tokens_drop_stopwords_and_plurals() -> None:
    assert tokens("What are the failures?") == ["failure"]


async def test_baseline_extracts_ids(specs: list[ToolSpec]) -> None:
    base = Baseline(specs)
    call = base.propose(case(prompt="How is replay job job-3 going?"))
    assert call.tool == "get_replay" and call.args == {"job_id": "job-3"}


async def test_baseline_is_deterministic(specs: list[ToolSpec]) -> None:
    cases = load_cases(DEFAULT_CASES)
    a = [Baseline(specs).propose(c) for c in cases]
    b = [Baseline(specs).propose(c) for c in cases]
    assert a == b


# ---- live runner (mocked HTTP; says nothing about any real model) ------------------------


def fake_anthropic(handler) -> anthropic.AsyncAnthropic:  # type: ignore[no-untyped-def]
    return anthropic.AsyncAnthropic(
        api_key="test", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    )


def message(content: list[dict]) -> httpx2.Response:  # type: ignore[type-arg]
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "m",
            "content": content,
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


async def test_request_shape_and_cache_marker(specs: list[ToolSpec]) -> None:
    req = build_request(case(prompt="hello"), specs, "some-model")
    assert req["model"] == "some-model" and "temperature" not in req
    assert req["messages"] == [{"role": "user", "content": "hello"}]
    tools = tool_params(specs)
    assert [t.get("cache_control") for t in tools[:-1]] == [None] * (len(tools) - 1)
    assert tools[-1]["cache_control"] == {"type": "ephemeral"}
    assert {t["name"] for t in tools} == {s.name for s in specs}


async def test_live_runner_scores_tool_use_and_text_replies(
    specs: list[ToolSpec], tmp_path: Path
) -> None:
    seen: list[dict] = []  # type: ignore[type-arg]

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        prompt = body["messages"][0]["content"]
        if "DLQ stand for" in prompt:
            return message([{"type": "text", "text": "Dead-letter queue."}])
        return message([{"type": "tool_use", "id": "t1", "name": "list_queues", "input": {}}])

    cases = [
        case(id="a", expect_tool="list_queues", prompt="What is failing?"),
        case(id="b", expect_tool=None, prompt="What does DLQ stand for?"),
        case(id="c", expect_tool="get_group", prompt="Detail please"),
    ]
    out = tmp_path / "r.json"
    code = await run_live(specs, cases, model="m", out=str(out), client=fake_anthropic(handler))
    assert code == 0 and len(seen) == 3
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["passed"] == 2 and data["runner"] == "live:m"
    assert [d["passed"] for d in data["details"]] == [True, True, False]


async def test_live_runner_refuses_without_a_key(
    specs: list[ToolSpec], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert await run_live(specs, [case()], model="m", out=None) == 2


def test_first_call_takes_the_first_tool_use_block() -> None:
    class B:
        def __init__(self, **kw: object) -> None:
            self.__dict__.update(kw)

    resp = B(
        content=[
            B(type="text", text="thinking"),
            B(type="tool_use", name="get_group", input={"a": 1}),
        ]
    )
    assert first_call(resp) == ProposedCall("get_group", {"a": 1})
