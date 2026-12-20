"""Static checks on tool definitions. No model needed.

These catch the common reasons a model picks the wrong tool: a missing or thin description,
no hint about when to use it, parameters it has to guess at, and two tools whose descriptions
read almost the same.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from .baseline import Baseline
from .types import ToolSpec

_USAGE_HINT = re.compile(r"\b(use|when|first|before|after|instead|only|required)\b", re.I)
_SNAKE = re.compile(r"^[a-z]+(_[a-z0-9]+)+$")

MIN_DESCRIPTION_CHARS = 40
MAX_DESCRIPTION_CHARS = 700
CONFUSABLE_SIMILARITY = 0.55


@dataclass(frozen=True)
class Finding:
    tool: str
    rule: str
    message: str


def _properties(schema: dict[str, Any]) -> dict[str, Any]:
    return dict(schema.get("properties", {}))


def lint(specs: list[ToolSpec]) -> list[Finding]:
    findings: list[Finding] = []
    for s in specs:
        if not _SNAKE.match(s.name):
            findings.append(Finding(s.name, "name", "use a snake_case verb_noun name"))
        n = len(s.description.strip())
        if n < MIN_DESCRIPTION_CHARS:
            findings.append(Finding(s.name, "description-short", f"only {n} characters"))
        if n > MAX_DESCRIPTION_CHARS:
            findings.append(Finding(s.name, "description-long", f"{n} characters; trim it"))
        if not _USAGE_HINT.search(s.description):
            findings.append(
                Finding(
                    s.name, "no-usage-hint", "say when to use this tool, or what comes before it"
                )
            )
        for pname, prop in _properties(s.input_schema).items():
            if not prop.get("description"):
                findings.append(
                    Finding(s.name, "param-undescribed", f"parameter '{pname}' has no description")
                )

    base = Baseline(specs)
    by_name = {s.name: s for s in specs}
    for a, b in combinations(by_name, 2):
        sim = _cosine(base, by_name[a].description, by_name[b].description)
        if sim >= CONFUSABLE_SIMILARITY:
            findings.append(
                Finding(
                    a, "confusable", f"description is {sim:.2f} similar to {b}; make them differ"
                )
            )
    return findings


def _cosine(base: Baseline, a: str, b: str) -> float:
    from collections import Counter

    from .baseline import tokens

    va, vb = base._weigh(Counter(tokens(a))), base._weigh(Counter(tokens(b)))  # noqa: SLF001
    return sum(w * vb.get(t, 0.0) for t, w in va.items())
