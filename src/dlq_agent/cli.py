"""CLI: dlq-agent "what is failing?" (needs ANTHROPIC_API_KEY and a running dlq-triage)."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

import anthropic
from mcp import Client, StdioServerParameters

from .agent import run_agent


async def _main(args: argparse.Namespace) -> int:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set.", file=sys.stderr)
        return 2
    env = {k: v for k, v in os.environ.items() if k.startswith("DLQ_MCP_")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "dlq_mcp.server"], env=env)
    approve = _ask_person if not args.no_confirm else None
    async with Client(params, elicitation_callback=approve) as mcp_client:
        run = await run_agent(
            anthropic.AsyncAnthropic(),
            mcp_client,
            args.prompt,
            model=args.model,
            structured_report=args.report,
        )
    for t in run.turns:
        print(
            f"[tool] {t.tool} {t.args} -> {t.result_chars} chars{' (error)' if t.is_error else ''}",
            file=sys.stderr,
        )
    print(run.final_text)
    return 0


async def _ask_person(context, params):  # type: ignore[no-untyped-def]
    import mcp_types as types

    print("\n--- confirmation required ---\n" + params.message, file=sys.stderr)
    answer = await asyncio.to_thread(input, "Type 'yes' to confirm: ")
    if answer.strip().lower() == "yes":
        return types.ElicitResult(action="accept", content={"confirm": True})
    return types.ElicitResult(action="decline")


def main() -> None:
    p = argparse.ArgumentParser(prog="dlq-agent")
    p.add_argument("prompt")
    p.add_argument("--model", required=True)
    p.add_argument("--report", action="store_true", help="ask for a structured JSON triage report")
    p.add_argument(
        "--no-confirm", action="store_true", help="no person attached: live replays are refused"
    )
    sys.exit(asyncio.run(_main(p.parse_args())))


if __name__ == "__main__":
    main()
