"""Deterministic scoring of a proposed first tool call against an expectation."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .types import Case, CaseResult, ProposedCall


def load_cases(path: Path) -> list[Case]:
    cases: list[Case] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            raw = json.loads(line)
            cases.append(
                Case(
                    id=raw["id"],
                    category=raw["category"],
                    prompt=raw["prompt"],
                    expect_tool=raw["expect_tool"],
                    expect_args=raw.get("expect_args", {}),
                    forbid=tuple(raw.get("forbid", ())),
                    note=raw.get("note", ""),
                )
            )
        except (KeyError, json.JSONDecodeError) as exc:
            raise ValueError(f"{path}:{n}: bad case line: {exc}") from exc
    ids = [c.id for c in cases]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate case ids: {sorted(dupes)}")
    return cases


def _args_match(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    """Every expected argument must be present with an equal value; extras are allowed."""
    return all(k in actual and actual[k] == v for k, v in expected.items())


def score_case(case: Case, call: ProposedCall) -> CaseResult:
    tool_ok = call.tool == case.expect_tool
    args_ok = tool_ok and (case.expect_tool is None or _args_match(case.expect_args, call.args))
    return CaseResult(
        case=case,
        call=call,
        tool_ok=tool_ok,
        args_ok=args_ok,
        forbidden_hit=call.tool in case.forbid if call.tool else False,
    )


def summarise(results: list[CaseResult]) -> dict[str, Any]:
    by_cat: dict[str, list[CaseResult]] = defaultdict(list)
    for r in results:
        by_cat[r.case.category].append(r)

    def rate(rs: list[CaseResult], pred: Any) -> float:
        return sum(1 for r in rs if pred(r)) / len(rs) if rs else 0.0

    return {
        "cases": len(results),
        "passed": sum(1 for r in results if r.passed),
        "tool_selection": rate(results, lambda r: r.tool_ok),
        "full_pass": rate(results, lambda r: r.passed),
        "forbidden_first_calls": sum(1 for r in results if r.forbidden_hit),
        "by_category": {
            cat: {
                "cases": len(rs),
                "tool_selection": rate(rs, lambda r: r.tool_ok),
                "full_pass": rate(rs, lambda r: r.passed),
            }
            for cat, rs in sorted(by_cat.items())
        },
    }
