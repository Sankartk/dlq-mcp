"""Shared types for the eval harness."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    """What a model sees about one tool: name, description and input schema."""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ProposedCall:
    """The first tool call a model chose for a prompt, or none."""

    tool: str | None
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    prompt: str
    # Expected first call. tool=None means "answer without calling any tool".
    expect_tool: str | None
    expect_args: dict[str, Any] = field(default_factory=dict)
    # Tools that must not be the first call, whatever else the model does.
    forbid: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class CaseResult:
    case: Case
    call: ProposedCall
    tool_ok: bool
    args_ok: bool
    forbidden_hit: bool

    @property
    def passed(self) -> bool:
        return self.tool_ok and self.args_ok and not self.forbidden_hit
