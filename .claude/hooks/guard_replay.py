"""PreToolUse hook: a second lock on live replays, independent of the MCP server's own checks.

Claude Code sends the tool call as JSON on stdin. This hook denies `start_replay` unless the
operator opted in for this shell with DLQ_ALLOW_LIVE_REPLAY=1, and denies it outright when the
arguments exceed the same caps the server enforces. Any input it cannot read is blocked.
"""

from __future__ import annotations

import json
import os
import sys

MAX_RATE = 5.0
MAX_MESSAGES = 100
TOOL = "mcp__dlq__start_replay"


def decide(call: object, env: dict[str, str]) -> str | None:
    """Return a denial reason, or None when this hook has no objection."""
    if not isinstance(call, dict) or call.get("tool_name") != TOOL:
        return None
    args = call.get("tool_input")
    if not isinstance(args, dict):
        return "start_replay arguments could not be read"
    if env.get("DLQ_ALLOW_LIVE_REPLAY") != "1":
        return (
            "Live replays are off in this session. The person at the keyboard can enable them "
            "by setting DLQ_ALLOW_LIVE_REPLAY=1 in the shell that launched Claude Code."
        )
    try:
        rate = float(args.get("rate_per_second", 0))
        count = int(args.get("max_messages", 0))
    except (TypeError, ValueError):
        return "rate_per_second and max_messages must be numbers"
    if not 0 < rate <= MAX_RATE or not 0 < count <= MAX_MESSAGES:
        return f"Refused: rate must be in (0, {MAX_RATE}] and count in [1, {MAX_MESSAGES}]"
    return None


def main() -> int:
    try:
        call = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError):
        print("Blocked: could not read hook input", file=sys.stderr)
        return 2
    reason = decide(call, dict(os.environ))
    if reason is not None:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
