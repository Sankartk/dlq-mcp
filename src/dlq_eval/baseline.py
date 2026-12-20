"""A deterministic, non-LLM baseline for tool selection.

It ranks tools by TF-IDF cosine similarity between the prompt and each tool's name plus
description, and pulls ids out of the prompt with regular expressions. It cannot reason, so it
will miss cases that need judgement (a request to replay "now" should start with a dry run). Its
score is a floor that shows how much the descriptions alone give away. It is not a measurement
of Claude or of any model.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from .types import Case, ProposedCall, ToolSpec

_WORD = re.compile(r"[a-z][a-z0-9]+")
_STOP = frozenset(
    "a an and are as at be by do for from has have how i in is it its me of on or our please "
    "the this to us we what when which who with you your can could would should show tell give "
    "use used using any all one".split()
)

_JOB = re.compile(r"\bjob-\d+\b")
_GROUP = re.compile(r"\bg-[a-z0-9]+\b")
_QUEUE = re.compile(r"\b[a-z][a-z0-9]*-dlq\b")

# A prompt that matches no tool this well is treated as "answer without a tool".
NO_TOOL_THRESHOLD = 0.12


def tokens(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower().replace("_", " ")):
        if w in _STOP:
            continue
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") else w)
    return out


class Baseline:
    def __init__(self, specs: list[ToolSpec]) -> None:
        self._specs = specs
        docs = [Counter(tokens(f"{s.name} {s.name} {s.description}")) for s in specs]
        n = len(docs)
        df: Counter[str] = Counter()
        for d in docs:
            df.update(d.keys())
        self._idf = {t: math.log((1 + n) / (1 + c)) + 1.0 for t, c in df.items()}
        self._vecs = [self._weigh(d) for d in docs]

    def _weigh(self, counts: Counter[str]) -> dict[str, float]:
        vec = {t: c * self._idf.get(t, 1.0) for t, c in counts.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    def rank(self, prompt: str) -> list[tuple[str, float]]:
        q = self._weigh(Counter(tokens(prompt)))
        scores = [
            (s.name, sum(w * v.get(t, 0.0) for t, w in q.items()))
            for s, v in zip(self._specs, self._vecs, strict=True)
        ]
        return sorted(scores, key=lambda x: -x[1])

    def propose(self, case: Case) -> ProposedCall:
        ranked = self.rank(case.prompt)
        best, score = ranked[0]
        if score < NO_TOOL_THRESHOLD:
            return ProposedCall(tool=None)
        return ProposedCall(tool=best, args=_extract_args(best, case.prompt))


def _extract_args(tool: str, prompt: str) -> dict[str, str]:
    args: dict[str, str] = {}
    if m := _QUEUE.search(prompt):
        args["queue"] = m.group(0)
    if m := _GROUP.search(prompt):
        args["group_key"] = m.group(0)
    if m := _JOB.search(prompt):
        args["job_id"] = m.group(0)
    wanted = {
        "get_group": {"queue", "group_key"},
        "replay_dry_run": {"queue", "group_key"},
        "start_replay": {"queue", "group_key"},
        "list_replays": {"queue"},
        "get_audit_log": {"queue"},
        "get_replay": {"job_id"},
        "cancel_replay": {"job_id"},
    }.get(tool, set())
    return {k: v for k, v in args.items() if k in wanted}
