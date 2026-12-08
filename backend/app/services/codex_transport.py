"""Private, server-configured transport; the browser never receives bridge credentials."""
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.core.config import settings
from app.schemas.codex import TargetID


# The private adapter returns these errors only before reserving/publishing a new turn.
NOT_ENQUEUED = {"offline", "account_unavailable", "account_changed", "account_alignment",
                "snapshot_changed", "ambiguous_snapshot"}


class BridgeOffline(Exception):
    """Connection failed before dispatch, or the bridge explicitly rejected intake."""


class BridgeInboxUnavailable(BridgeOffline):
    """The Mac is online but has no writable inbox for this submission."""


class BridgeUnknown(Exception):
    """The bridge may have accepted this turn; use a read to reconcile."""


class BridgeRejected(Exception):
    def __init__(self, status: int):
        self.status = status


class Thread(BaseModel):
    id: TargetID
    title: str


class Project(Thread):
    threads: list[Thread]


class Catalog(BaseModel):
    projects: list[Project]


class Receipt(BaseModel):
    request_id: UUID
    project_id: TargetID
    thread_id: TargetID
    status: Literal["pending", "completed", "failed", "uncertain"]
    reply: str | None = Field(default=None, max_length=1_000_000)
    turn_id: str | None = None
    error: str | None = None


def configured(user_id: UUID) -> bool:
    return bool(str(user_id) == settings.CODEX_BRIDGE_USER_ID and settings.CODEX_BRIDGE_URL and
                (settings.CODEX_BRIDGE_TOKEN_FILE or settings.CODEX_BRIDGE_TOKEN))


def endpoint() -> tuple[str, str]:
    raw = settings.CODEX_BRIDGE_URL
    url = urlsplit(raw)
    host = url.hostname
    if host not in {"localhost", "codex-bridge", "host.docker.internal"}:
        try:
            address = ip_address(host or "")
        except ValueError:
            raise BridgeOffline from None
        private = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
        if not address.is_loopback and not any(address in ip_network(network) for network in private):
            raise BridgeOffline
    if url.scheme not in {"http", "https"} or url.path not in {"", "/"} or url.username or url.password or url.query or url.fragment:
        raise BridgeOffline
    try:
        token = (Path(settings.CODEX_BRIDGE_TOKEN_FILE).read_text().strip() if settings.CODEX_BRIDGE_TOKEN_FILE
                 else settings.CODEX_BRIDGE_TOKEN)
    except (OSError, UnicodeError):
        raise BridgeOffline from None
    if not token or not token.isascii() or any(c.isspace() for c in token):
        raise BridgeOffline
    return raw.rstrip("/"), token


async def request(method, path, schema, body=None):
    base, token = endpoint()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=2.0), trust_env=False,
                                     follow_redirects=False) as http:
            response = await http.request(method, base + path, json=body,
                                          headers={"Authorization": "Bearer " + token})
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        raise BridgeOffline from None
    except (httpx.HTTPError, ValueError):
        raise BridgeUnknown from None
    if response.status_code == 503:
        try:
            body = response.json()
        except ValueError:
            body = None
        code = body.get("error") if isinstance(body, dict) else None
        if code == "inbox_unavailable":
            raise BridgeInboxUnavailable
        if method == "POST" and (not isinstance(code, str) or code not in NOT_ENQUEUED):
            raise BridgeUnknown
        raise BridgeOffline
    if response.status_code in {400, 401, 403, 404, 409, 422, 429}:
        raise BridgeRejected(response.status_code)
    if not response.is_success:
        raise BridgeUnknown
    try:
        return schema.model_validate_json(response.content)
    except ValidationError:
        raise BridgeUnknown from None


async def catalog():
    return await request("GET", "/v1/catalog", Catalog)


async def send(row):
    return await request("POST", "/v1/messages", Receipt, {
        "request_id": str(row.request_id), "thread_id": row.thread_id,
        "project_id": row.project_id, "text": row.text,
    })


async def read(row):
    return await request("GET", f"/v1/messages/{row.request_id}", Receipt)


class HistoryItem(BaseModel):
    role: Literal["assistant", "user"]
    text: str = Field(max_length=12000)
    turn_id: str
    request_id: UUID | None = None


class HistorySnapshot(BaseModel):
    status: Literal["ready", "pending"]
    items: list[HistoryItem] = Field(max_length=24)


async def recent(project_id, thread_id):
    return await request("POST", "/v1/history", HistorySnapshot, {"project_id": project_id, "thread_id": thread_id})
