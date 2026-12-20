from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import mcp_types as types
import pytest
from mcp import Client

from dlq_mcp.client import Settings
from dlq_mcp.fake import OPERATOR, VIEWER, FakeDlqTriage
from dlq_mcp.policy import ReplayLimits
from dlq_mcp.server import build_server

TIMEOUT_GROUP = {"queue": "orders-dlq", "group_key": "g-timeout"}


class Confirmations:
    """Stands in for the person. Records every prompt it was shown."""

    def __init__(self, action: str = "accept", confirm: bool = True) -> None:
        self.action = action
        self.confirm = confirm
        self.seen: list[str] = []

    async def __call__(self, context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        self.seen.append(params.message)
        if self.action == "accept":
            return types.ElicitResult(action="accept", content={"confirm": self.confirm})
        return types.ElicitResult(action=self.action)  # type: ignore[arg-type]


@pytest.fixture
def fake() -> FakeDlqTriage:
    return FakeDlqTriage()


def make_server(fake: FakeDlqTriage, *, operator: bool = True, limits: ReplayLimits | None = None):
    settings = Settings(
        base_url="http://dlq.test",
        viewer_token=VIEWER,
        operator_token=OPERATOR if operator else None,
    )
    return build_server(settings, limits=limits, transport=fake.transport())


@asynccontextmanager
async def connect(
    fake: FakeDlqTriage,
    *,
    operator: bool = True,
    person: Confirmations | bool = True,
) -> AsyncIterator[tuple[Client, Confirmations | None]]:
    """Open a client on the server. person=False means a client that cannot ask anyone."""
    who: Confirmations | None
    if person is True:
        who = Confirmations()
    elif person is False:
        who = None
    else:
        who = person
    async with Client(make_server(fake, operator=operator), elicitation_callback=who) as client:
        yield client, who


def text_of(result: types.CallToolResult) -> str:
    return "".join(b.text for b in result.content if isinstance(b, types.TextContent))
