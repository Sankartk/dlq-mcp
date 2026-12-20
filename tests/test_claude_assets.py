from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "guard_replay.py"
ASSETS = Path(__file__).resolve().parents[1] / ".claude"


@pytest.fixture(scope="module")
def hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guard_replay", HOOK)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def call(**args: object) -> dict[str, object]:
    return {"tool_name": "mcp__dlq__start_replay", "tool_input": args}


GOOD = {"queue": "q", "group_key": "g", "rate_per_second": 1, "max_messages": 5}
ON = {"DLQ_ALLOW_LIVE_REPLAY": "1"}


def test_other_tools_are_ignored(hook: ModuleType) -> None:
    assert hook.decide({"tool_name": "mcp__dlq__list_queues", "tool_input": {}}, {}) is None


def test_live_replay_is_denied_by_default(hook: ModuleType) -> None:
    assert "off" in hook.decide(call(**GOOD), {})


def test_live_replay_passes_when_opted_in(hook: ModuleType) -> None:
    assert hook.decide(call(**GOOD), ON) is None


@pytest.mark.parametrize(
    "bad",
    [
        {**GOOD, "rate_per_second": 1000},
        {**GOOD, "rate_per_second": 0},
        {**GOOD, "max_messages": 101},
        {**GOOD, "max_messages": -1},
        {**GOOD, "rate_per_second": "fast"},
    ],
)
def test_out_of_range_or_malformed_arguments_are_denied(
    hook: ModuleType, bad: dict[str, object]
) -> None:
    assert hook.decide(call(**bad), ON) is not None


def test_unreadable_arguments_are_denied(hook: ModuleType) -> None:
    assert hook.decide({"tool_name": "mcp__dlq__start_replay", "tool_input": "x"}, ON) is not None


def run_hook(
    stdin: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    import os

    env = {**os.environ, **(env_extra or {})}
    env.pop("DLQ_ALLOW_LIVE_REPLAY", None) if not env_extra else None
    return subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_script_emits_a_deny_decision_as_json() -> None:
    out = run_hook(json.dumps(call(**GOOD)))
    assert out.returncode == 0
    decision = json.loads(out.stdout)["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse" and decision["permissionDecision"] == "deny"


def test_script_stays_silent_when_it_has_no_objection() -> None:
    out = run_hook(json.dumps(call(**GOOD)), ON)
    assert out.returncode == 0 and out.stdout == ""


def test_script_blocks_with_exit_2_on_garbage_input() -> None:
    out = run_hook("not json")
    assert out.returncode == 2 and "could not read" in out.stderr


def test_settings_wire_the_hook_to_the_right_tool() -> None:
    cfg = json.loads((ASSETS / "settings.json").read_text(encoding="utf-8"))
    group = cfg["hooks"]["PreToolUse"][0]
    assert group["matcher"] == "mcp__dlq__start_replay"
    assert group["hooks"][0]["onFailure"] == "block"


def test_subagent_has_only_read_tools() -> None:
    text = (ASSETS / "agents" / "dlq-investigator.md").read_text(encoding="utf-8")
    tools_line = next(line for line in text.splitlines() if line.startswith("tools:"))
    tools = {t.strip() for t in tools_line.removeprefix("tools:").split(",")}
    assert tools == {
        "mcp__dlq__list_queues",
        "mcp__dlq__get_group",
        "mcp__dlq__list_replays",
        "mcp__dlq__get_replay",
        "mcp__dlq__get_audit_log",
    }


def test_skill_and_agent_have_the_required_frontmatter() -> None:
    for path in (
        ASSETS / "skills" / "dlq-triage-report" / "SKILL.md",
        ASSETS / "agents" / "dlq-investigator.md",
    ):
        lines = path.read_text(encoding="utf-8").splitlines()
        assert lines[0] == "---"
        end = lines.index("---", 1)
        keys = {line.split(":", 1)[0] for line in lines[1:end] if ":" in line}
        assert "description" in keys, path.name


def test_mcp_json_does_not_contain_a_secret() -> None:
    raw = (Path(__file__).resolve().parents[1] / ".mcp.json").read_text(encoding="utf-8")
    cfg = json.loads(raw)
    env = cfg["mcpServers"]["dlq"]["env"]
    assert env["DLQ_MCP_VIEWER_TOKEN"] == "${DLQ_MCP_VIEWER_TOKEN}"
    assert "OPERATOR" not in raw
