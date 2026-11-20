"""EMHASS REST API: health, last run, plan, effective config and actions."""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from emhass_lens.clients.http import describe_error, make_client
from emhass_lens.core.redact import redactor

log = logging.getLogger("emhass_lens.emhass")

# EMHASS 0.18.9+ runs one optimisation at a time and answers an overlapping one with 429 (or 503 when its lock file
# can't be opened), both with Retry-After.
BUSY_STATUSES = (429, 503)
RETRY_AFTER_DEFAULT_S = 2.0
RETRY_AFTER_MAX_S = 10.0
TOKEN_MISSING = "EMHASS asks for an API token (EMHASS 0.18.10+): set it under Settings → EMHASS → API token"
TOKEN_REJECTED = "EMHASS rejected the API token: check Settings → EMHASS → API token against the EMHASS App"
TOKEN_UNUSABLE = "EMHASS has no usable API token of its own (it needs one of at least 16 characters): check the App"


@dataclass(frozen=True)
class ActionResult:
    action: str
    http_status: int | None
    body: str
    error: str | None
    error_lines: list[str]
    duration_ms: int

    @property
    def ok(self) -> bool:
        return self.error is None


class EmhassError(Exception):
    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth  # EMHASS refused the request for its API token (0.18.10+)


def _auth_failure(resp: httpx.Response) -> bool:
    """A 503 from EMHASS's token check rather than a busy or starting EMHASS."""
    if "www-authenticate" in resp.headers:
        return True
    return "token" in resp.text[:500].lower() and "retry-after" not in resp.headers


def _retry_after(resp: httpx.Response) -> float:
    try:
        value = float(resp.headers.get("retry-after", RETRY_AFTER_DEFAULT_S))
    except ValueError:
        value = RETRY_AFTER_DEFAULT_S
    return min(max(value, 0.5), RETRY_AFTER_MAX_S)


class EmhassClient:
    def __init__(self, transport: Any = None) -> None:
        self.base_url = ""
        self.token = ""
        self.client = make_client("emhass", timeout=30, transport=transport)

    def set_base_url(self, url: str) -> None:
        self.base_url = url.rstrip("/")

    def set_token(self, token: str) -> None:
        """EMHASS 0.18.10+ wants `Authorization: Bearer <token>` on every route but /healthz; older versions ignore
        it. The token is a secret setting, so the redactor already keeps it out of logs."""
        self.token = token.strip()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def auth_error(self, resp: httpx.Response) -> str | None:
        """What to tell the owner when EMHASS refused the request for its API token; None otherwise."""
        if resp.status_code == 401:
            return TOKEN_REJECTED if self.token else TOKEN_MISSING
        if resp.status_code == 503 and _auth_failure(resp):
            return TOKEN_UNUSABLE
        return None

    def _url(self, path: str) -> str:
        if not self.base_url:
            raise EmhassError("the EMHASS address is not known yet")
        return f"{self.base_url}{path}"

    async def _get_json(self, path: str, timeout: float = 15) -> Any:
        try:
            resp = await self.client.get(self._url(path), headers=self._headers(), timeout=timeout)
        except httpx.HTTPError as exc:
            raise EmhassError(describe_error(exc)) from exc
        auth = self.auth_error(resp)
        if auth:
            raise EmhassError(f"GET {path}: HTTP {resp.status_code}: {auth}", auth=True)
        if resp.status_code >= 400 and resp.status_code != 503:
            raise EmhassError(f"GET {path}: HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise EmhassError(f"GET {path}: response is not JSON") from exc

    async def healthz(self) -> dict[str, Any]:
        return await self._get_json("/healthz")

    async def last_run(self) -> dict[str, Any]:
        return await self._get_json("/api/v1/last-run")

    async def plan(self) -> dict[str, Any]:
        return await self._get_json("/api/v1/plan", timeout=30)

    async def get_config(self) -> dict[str, Any]:
        return await self._get_json("/get-config", timeout=30)

    async def probe(self, url: str) -> dict[str, Any]:
        """healthz of an arbitrary candidate URL (for discovery)."""
        resp = await self.client.get(f"{url.rstrip('/')}/healthz", timeout=5)
        if resp.status_code not in (200, 503):
            raise EmhassError(f"HTTP {resp.status_code}")
        return resp.json()

    async def action(self, name: str, payload: dict[str, Any], timeout: float) -> ActionResult:
        """POST /action/<name>. While EMHASS is busy with another optimisation (429, or 503 with Retry-After) the
        request is sent again after Retry-After, as long as `timeout` leaves room for it."""
        started = time.monotonic()
        deadline = started + timeout
        while True:
            left = max(deadline - time.monotonic(), 1.0)
            try:
                resp = await self.client.post(
                    self._url(f"/action/{name}"), json=payload, headers=self._headers(), timeout=left
                )
            except httpx.HTTPError as exc:
                return ActionResult(name, None, "", describe_error(exc), [], int((time.monotonic() - started) * 1000))
            if resp.status_code not in BUSY_STATUSES or "retry-after" not in resp.headers:
                break
            wait = _retry_after(resp)
            if time.monotonic() + wait + 1.0 >= deadline:
                break
            log.info(
                "EMHASS is busy with another optimisation (HTTP %d); sending %s again in %.0f s",
                resp.status_code,
                name,
                wait,
            )
            await asyncio.sleep(wait)
        ms = int((time.monotonic() - started) * 1000)
        body = redactor.text(resp.text)
        error_lines = [line for line in body_lines(body) if "ERROR" in line]
        error = None
        if resp.status_code >= 400:
            auth = self.auth_error(resp)
            if auth:
                error = f"HTTP {resp.status_code}: {auth}"
            elif resp.status_code in BUSY_STATUSES and "retry-after" in resp.headers:
                error = f"HTTP {resp.status_code}: EMHASS was busy with another optimisation until the time ran out"
            else:
                main = main_error(error_lines)
                error = f"HTTP {resp.status_code}" + (f": {main.strip()}" if main else "")
        return ActionResult(name, resp.status_code, body, error, error_lines, ms)

    async def close(self) -> None:
        await self.client.aclose()


# With entity_save, a failed optimisation's log ends with publish-data's own complaint about the result; the cause is
# the ERROR before it.
FOLLOW_ON_ERROR = "nothing to publish"


def main_error(error_lines: list[str]) -> str | None:
    """The ERROR line that says what went wrong: the last one, unless that is only the follow-on complaint."""
    causes = [line for line in error_lines if FOLLOW_ON_ERROR not in line]
    return (causes or error_lines or [None])[-1]


def body_lines(body: str) -> list[str]:
    """The lines of an action's response. EMHASS answers a failed action with its log as a JSON list of strings
    on one line; anything else is split on newlines."""
    text = body.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            return [line for item in parsed for line in item.splitlines()]
    return body.splitlines()
