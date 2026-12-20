"""CLI: dlq-eval {lint,baseline,live}."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from dlq_mcp.client import Settings
from dlq_mcp.fake import OPERATOR, VIEWER, FakeDlqTriage
from dlq_mcp.server import build_server

from .baseline import Baseline
from .lint import lint
from .score import load_cases, score_case, summarise
from .specs import load_specs

DEFAULT_CASES = Path(__file__).resolve().parents[2] / "evals" / "cases.jsonl"


def _server() -> MCPServer:
    fake = FakeDlqTriage()
    settings = Settings("http://dlq.test", VIEWER, OPERATOR)
    return build_server(settings, transport=fake.transport())


async def _run(args: argparse.Namespace) -> int:
    specs = await load_specs(_server())
    if args.command == "lint":
        findings = lint(specs)
        for f in findings:
            print(f"{f.tool}: [{f.rule}] {f.message}")
        print(f"{len(specs)} tools, {len(findings)} findings")
        return 1 if findings and args.strict else 0

    cases = load_cases(Path(args.cases))
    if args.command == "baseline":
        base = Baseline(specs)
        results = [score_case(c, base.propose(c)) for c in cases]
        summary = summarise(results)
        summary["runner"] = "keyword-baseline (not a model)"
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            _print(summary)
            if args.verbose:
                for r in results:
                    mark = "ok  " if r.passed else "FAIL"
                    print(f"  {mark} {r.case.id:10} want={r.case.expect_tool} got={r.call.tool}")
        return 0

    if args.command == "live":
        from .live import run_live

        return await run_live(specs, cases, model=args.model, out=args.out)
    return 2


def _print(s: dict) -> None:  # type: ignore[type-arg]
    print(f"runner: {s['runner']}")
    print(
        f"cases: {s['cases']}  full pass: {s['passed']}/{s['cases']} ({s['full_pass']:.0%})  "
        f"tool selection: {s['tool_selection']:.0%}  "
        f"forbidden first calls: {s['forbidden_first_calls']}"
    )
    for cat, v in s["by_category"].items():
        print(
            f"  {cat:10} {v['cases']:2} cases  "
            f"tool {v['tool_selection']:.0%}  full {v['full_pass']:.0%}"
        )


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="dlq-eval")
    sub = p.add_subparsers(dest="command", required=True)
    pl = sub.add_parser("lint", help="static checks on the tool definitions")
    pl.add_argument("--strict", action="store_true", help="exit 1 if anything is found")
    pb = sub.add_parser("baseline", help="score the offline keyword baseline")
    pb.add_argument("--cases", default=str(DEFAULT_CASES))
    pb.add_argument("--json", action="store_true")
    pb.add_argument("--verbose", "-v", action="store_true")
    pv = sub.add_parser("live", help="score a real model (needs ANTHROPIC_API_KEY)")
    pv.add_argument("--cases", default=str(DEFAULT_CASES))
    pv.add_argument("--model", required=True)
    pv.add_argument("--out", default=None)
    sys.exit(asyncio.run(_run(p.parse_args(argv))))


if __name__ == "__main__":
    main()
