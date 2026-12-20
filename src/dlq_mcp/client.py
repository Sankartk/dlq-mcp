"""Typed GraphQL client for the dlq-triage API.

Two credentials are kept separate on purpose: a viewer token for every read, and an
optional operator token that is only used for mutations. A deployment that sets no
operator token cannot replay or cancel anything through this process, whatever a
model asks for.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import httpx


class DlqApiError(Exception):
    """The dlq-triage API rejected a request or could not be reached."""


class OperatorRequired(DlqApiError):
    """A mutation was requested but no operator token is configured."""


@dataclass(frozen=True)
class Settings:
    base_url: str
    viewer_token: str | None
    operator_token: str | None = None
    timeout_s: float = 10.0


_GROUP_FIELDS = """
  queue key errorSignature shape count pending firstSeen lastSeen aiSummary aiSummaryAt
"""

# Message bodies and attribute values are never requested, so they cannot reach the model
# even if a deployment hands the server an operator token.
_MESSAGE_FIELDS = "id status receiveCount sentAt ingestedAt replayedAt"

_JOB_FIELDS = """
  id queue group dryRun status requestedBy ratePerSecond maxMessages
  total replayed skipped failed error createdAt finishedAt
"""


class DlqClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._settings = settings
        self._http = httpx.AsyncClient(
            base_url=settings.base_url.rstrip("/"),
            timeout=settings.timeout_s,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    @property
    def can_operate(self) -> bool:
        return bool(self._settings.operator_token)

    async def _execute(
        self, query: str, variables: dict[str, Any] | None, *, operator: bool
    ) -> dict[str, Any]:
        token = self._settings.operator_token if operator else self._settings.viewer_token
        if operator and not token:
            raise OperatorRequired(
                "this server has no operator token, so it cannot change anything"
            )
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            resp = await self._http.post(
                "/graphql", json={"query": query, "variables": variables or {}}, headers=headers
            )
        except httpx.HTTPError as exc:
            raise DlqApiError(f"could not reach dlq-triage: {type(exc).__name__}") from exc
        if resp.status_code == 401:
            raise DlqApiError("dlq-triage rejected the token (401)")
        if resp.status_code >= 400:
            raise DlqApiError(f"dlq-triage returned HTTP {resp.status_code}")
        payload = resp.json()
        errors = payload.get("errors")
        if errors:
            raise DlqApiError("; ".join(str(e.get("message", e)) for e in errors))
        data = payload.get("data")
        if not isinstance(data, dict):
            raise DlqApiError("dlq-triage returned no data")
        return data

    async def me(self) -> dict[str, Any]:
        return await self._execute("{ me { name role } aiEnabled }", None, operator=False)

    async def list_queues(self) -> list[dict[str, Any]]:
        q = (
            "{ queues { name totalPending depth { visible inFlight delayed } "
            "destDepth { visible inFlight delayed } lastScan { at seen new error skipped } "
            "groups { " + _GROUP_FIELDS + " } } }"
        )
        data = await self._execute(q, None, operator=False)
        return cast(list[dict[str, Any]], data["queues"])

    async def get_group(
        self, queue: str, key: str, *, message_limit: int = 5
    ) -> dict[str, Any] | None:
        q = (
            "query($q: String!, $k: String!, $n: Int) { group(queue: $q, key: $k) { "
            + _GROUP_FIELDS
            + " messages(pendingOnly: true, limit: $n) { "
            + _MESSAGE_FIELDS
            + " } } }"
        )
        data = await self._execute(q, {"q": queue, "k": key, "n": message_limit}, operator=False)
        return cast("dict[str, Any] | None", data["group"])

    async def list_replays(self, queue: str, limit: int = 10) -> list[dict[str, Any]]:
        q = (
            "query($q: String!, $n: Int) { replayJobs(queue: $q, limit: $n) { "
            + _JOB_FIELDS
            + " } }"
        )
        data = await self._execute(q, {"q": queue, "n": limit}, operator=False)
        return cast(list[dict[str, Any]], data["replayJobs"])

    async def get_replay(self, job_id: str) -> dict[str, Any] | None:
        q = "query($id: ID!) { replayJob(id: $id) { " + _JOB_FIELDS + " } }"
        data = await self._execute(q, {"id": job_id}, operator=False)
        return cast("dict[str, Any] | None", data["replayJob"])

    async def audit(self, queue: str | None, limit: int = 20) -> list[dict[str, Any]]:
        q = (
            "query($q: String, $n: Int) { audit(queue: $q, limit: $n) { "
            "id at actor action queue group jobId detail } }"
        )
        data = await self._execute(q, {"q": queue, "n": limit}, operator=False)
        return cast(list[dict[str, Any]], data["audit"])

    async def start_replay(
        self, queue: str, group: str, *, dry_run: bool, rate_per_second: float, max_messages: int
    ) -> dict[str, Any]:
        q = "mutation($i: ReplayInput!) { startReplay(input: $i) { " + _JOB_FIELDS + " } }"
        variables = {
            "i": {
                "queue": queue,
                "group": group,
                "dryRun": dry_run,
                "ratePerSecond": rate_per_second,
                "maxMessages": max_messages,
            }
        }
        data = await self._execute(q, variables, operator=True)
        return cast(dict[str, Any], data["startReplay"])

    async def cancel_replay(self, job_id: str) -> bool:
        q = "mutation($id: ID!) { cancelReplay(id: $id) }"
        return bool((await self._execute(q, {"id": job_id}, operator=True))["cancelReplay"])
