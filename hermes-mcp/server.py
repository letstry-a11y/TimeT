"""hermes ⇄ TimeTracker MCP server.

Exposes the TimeTracker time-management API to an LLM agent (hermes) as a small
set of MCP tools. Auth is a single static API key (see backend HERMES_API_KEY),
sent as an `X-API-Key` header on every request — no login / token refresh.

Run:
    TIMETRACKER_API_URL=http://localhost:8080/api/v1 \
    HERMES_API_KEY=<your-key> \
    python server.py

All times exposed to / accepted from the agent are **Beijing time (UTC+8)**;
conversion to/from the UTC the backend stores happens here.
"""
from __future__ import annotations

import os
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

import httpx
from mcp.server.fastmcp import FastMCP

API_URL = os.environ.get("TIMETRACKER_API_URL", "http://localhost:8080/api/v1").rstrip("/")
API_KEY = os.environ.get("HERMES_API_KEY", "")
PUBLIC_SITE = "https://time.trackinbal.win"

BEIJING = timezone(timedelta(hours=8))

mcp = FastMCP("timetracker")
# HTTPX logs full URLs (including the user's search words) at INFO when FastMCP
# configures the root logger. Keep the transport's diagnostic output to errors.
logging.getLogger("httpx").setLevel(logging.WARNING)


def _client() -> httpx.Client:
    if not API_KEY:
        raise RuntimeError("HERMES_API_KEY env var is not set")
    return httpx.Client(
        base_url=API_URL,
        headers={"X-API-Key": API_KEY},
        timeout=15.0,
    )


def _beijing_str_to_utc_iso(local: str) -> str:
    """'2026-07-22 14:00' (Beijing) -> '2026-07-22T06:00:00Z' (UTC)."""
    dt = datetime.fromisoformat(local.strip().replace("T", " "))
    dt = dt.replace(tzinfo=BEIJING)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_iso_to_beijing(iso: str | None) -> str | None:
    """Backend naive-UTC string -> Beijing 'YYYY-MM-DD HH:MM' for display."""
    if not iso:
        return None
    s = iso[:-1] if iso.endswith("Z") else iso
    dt = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    return dt.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def _slim_log(log: dict) -> dict:
    """Trim a raw timelog to the fields hermes cares about (Beijing times)."""
    return {
        "id": log["id"],
        "goal_id": log["goal_id"],
        "log_type": log.get("log_type"),
        "status": log.get("status"),
        "start_time": _utc_iso_to_beijing(log.get("start_time")),
        "end_time": _utc_iso_to_beijing(log.get("end_time")),
        "duration_minutes": log.get("duration_minutes"),
        "note": log.get("note"),
        "is_running": log.get("is_running"),
    }


@mcp.tool()
def list_goals() -> list[dict]:
    """List the current-quarter quarterly goals (id + title + progress).

    Use this first to discover the goal_id you need for start_timer /
    add_manual_log. Time can only be logged against quarterly goals.
    """
    now = datetime.now(BEIJING)
    quarter = (now.month - 1) // 3 + 1
    with _client() as c:
        r = c.get("/goals", params={"year": now.year, "goal_type": "quarterly"})
        r.raise_for_status()
        goals = r.json()
    return [
        {
            "id": g["id"],
            "title": g.get("title"),
            "quarter": g.get("quarter"),
            "status": g.get("status"),
            "target_hours": g.get("target_hours"),
            "accumulated_hours": g.get("accumulated_hours"),
        }
        for g in goals
        if g.get("quarter") == quarter and g.get("status") != "completed"
    ]


@mcp.tool()
def list_time_logs(days_back: int = 1) -> list[dict]:
    """List time logs from the last `days_back` days (default 1 = today).

    Times are returned in Beijing time. days_back=1 covers today; use a larger
    number to look further back.
    """
    start = (datetime.now(BEIJING) - timedelta(days=max(days_back - 1, 0))).date()
    with _client() as c:
        r = c.get("/timelogs", params={"start_date": start.isoformat(), "limit": 100})
        r.raise_for_status()
        logs = r.json()
    return [_slim_log(x) for x in logs]


@mcp.tool()
def get_current_session() -> dict | None:
    """Return the currently running timer session, or null if none is running."""
    with _client() as c:
        r = c.get("/timelogs/current")
        r.raise_for_status()
        data = r.json()
    return _slim_log(data) if data else None


@mcp.tool()
def start_timer(goal_id: str, note: str = "") -> dict:
    """Start a live clock-in timer for a quarterly goal. Only one may run at a time."""
    payload = {"goal_id": goal_id}
    if note:
        payload["note"] = note
    with _client() as c:
        r = c.post("/timelogs/start", json=payload)
        r.raise_for_status()
        return _slim_log(r.json())


@mcp.tool()
def stop_timer(note: str = "") -> dict:
    """Stop the currently running timer and record its duration."""
    with _client() as c:
        cur = c.get("/timelogs/current")
        cur.raise_for_status()
        session = cur.json()
        if not session:
            raise RuntimeError("No timer is currently running")
        body = {"note": note} if note else {}
        r = c.patch(f"/timelogs/{session['id']}/stop", json=body)
        r.raise_for_status()
        return _slim_log(r.json())


@mcp.tool()
def add_manual_log(goal_id: str, start_time: str, end_time: str, note: str = "") -> dict:
    """Add a completed time entry after the fact.

    start_time / end_time are Beijing local time, format 'YYYY-MM-DD HH:MM'
    (e.g. '2026-07-22 14:00'). end_time must be after start_time.
    """
    payload = {
        "goal_id": goal_id,
        "start_time": _beijing_str_to_utc_iso(start_time),
        "end_time": _beijing_str_to_utc_iso(end_time),
    }
    if note:
        payload["note"] = note
    with _client() as c:
        r = c.post("/timelogs", json=payload)
        r.raise_for_status()
        return _slim_log(r.json())


@mcp.tool()
def get_weekly_report() -> dict:
    """Get this week's time-tracking summary (Beijing timezone)."""
    with _client() as c:
        r = c.get("/reports/weekly", params={"tz_offset": 480})
        r.raise_for_status()
        return r.json()


def _knowledge_result(response: httpx.Response):
    if response.is_error:
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith("application/json") else None
        if isinstance(detail, str):
            raise ValueError(f"TimeTracker {response.status_code}: {detail}")
        response.raise_for_status()
    return response.json()


def _page(skip, limit):
    if skip < 0 or not 1 <= limit <= 50:
        raise ValueError("Use skip >= 0 and limit between 1 and 50")
    return {"skip": skip, "limit": limit + 1}


def _node_header(node):
    return {key: node[key] for key in (
        "id", "kind", "title", "parent_id", "author", "book_status", "source_count", "archived", "version",
    )}


def _local_source(row):
    result = {**row, "start_time": _utc_iso_to_beijing(row["start_time"]), "end_time": _utc_iso_to_beijing(row["end_time"])}
    if row["available"]:
        page, anchor = ("tracker", "log") if row["source_type"] == "timelog" else ("dashboard", "entry")
        result["web_url"] = f"{PUBLIC_SITE}/{page}?day={row['day']}#{anchor}-{row['source_id']}"
    return result


@mcp.tool()
def search_knowledge(q: str = "", kind: Literal["topic", "book", "insight"] | None = None,
                     parent_id: UUID | None = None, book_status: Literal["to_read", "reading", "finished"] | None = None,
                     inbox: bool = False, roots_only: bool = False, archived: Literal["active", "archived", "all"] = "active",
                     source_type: Literal["timelog", "activity"] | None = None, source_id: UUID | None = None,
                     skip: int = 0, limit: int = 20, goal_id: UUID | None = None,
                     period_basis: Literal["added", "source"] | None = None,
                     from_day: date | None = None, to_day: date | None = None) -> dict:
    """Search personal books, topics, and insights. Returns short headers and next_skip (null at the end).

    Use parent_id for direct children; inbox for unfiled books and insights. To find knowledge citing an
    activity, supply both source_type and source_id. Use goal_id to find knowledge citing completed time spent
    on that quarterly goal or on the same-year quarterly children of a yearly goal. Archived goals are valid.
    Pass period_basis with both inclusive Beijing dates for books and insights. "added" uses registration day;
    "source" uses a confirmed original's start day, including reflections written later. With "source", you may
    restrict to a source_type alone. All source criteria must match the same original.
    """
    if (source_id is not None and source_type is None) or (source_type and source_id is None and period_basis != "source"):
        raise ValueError("Supply both source_type and source_id")
    params = {"q": q, "kind": kind, "parent_id": parent_id, "book_status": book_status, "inbox": inbox, "roots_only": roots_only,
              "archived": archived, "source_type": source_type, "source_id": source_id, "goal_id": goal_id,
              "period_basis": period_basis, "from_day": from_day, "to_day": to_day, "view": "summary", **_page(skip, limit)}
    with _client() as c:
        rows = _knowledge_result(c.get("/knowledge/nodes", params={k: v for k, v in params.items() if v is not None}))
    return {"items": [_node_header(n) for n in rows[:limit]], "next_skip": skip + limit if len(rows) > limit else None}


@mcp.tool()
def read_knowledge(node_id: UUID, source_skip: int = 0, source_limit: int = 20) -> dict:
    """Read the full node and a page of source records. Source times and node dates are in Beijing time.

    Deleted or unconfirmed sources have available=false and contain no original time or text.
    """
    path = f"/knowledge/nodes/{node_id}"
    with _client() as c:
        node = _knowledge_result(c.get(path))
        links = _knowledge_result(c.get(path + "/sources", params=_page(source_skip, source_limit)))
    for key in ("created_at", "updated_at"):
        node[key] = _utc_iso_to_beijing(node[key])
    node["web_url"] = f"{PUBLIC_SITE}/knowledge?node={node_id}"
    return {"node": node, "sources": [_local_source(link) for link in links[:source_limit]],
            "next_source_skip": source_skip + source_limit if len(links) > source_limit else None}


@mcp.tool()
def find_knowledge_sources(from_day: date | None = None, to_day: date | None = None, unlinked: bool = True,
                           source_type: Literal["timelog", "activity"] | None = None, skip: int = 0, limit: int = 10) -> dict:
    """Offer actual records for a user-requested reflection. Default: uncited records from the last 7 Beijing days.

    Date windows cover up to 31 calendar days. Return up to 30 records; wait for the user to select a source.
    """
    if limit > 30:
        raise ValueError("Select a page of at most 30 candidates")
    params = {"from_day": from_day, "to_day": to_day, "unlinked": unlinked, "source_type": source_type, **_page(skip, limit)}
    with _client() as c:
        rows = _knowledge_result(c.get("/knowledge/sources", params={k: str(v) for k, v in params.items() if v is not None}))
    return {"items": [_local_source(row) for row in rows[:limit]], "next_skip": skip + limit if len(rows) > limit else None}


@mcp.tool()
def read_knowledge_source(source_type: Literal["timelog", "activity"], source_id: UUID) -> dict:
    """Read a single owned, completed original by ID, with its Beijing time range and website link."""
    with _client() as c:
        return _local_source(_knowledge_result(c.get(f"/knowledge/sources/{source_type}/{source_id}")))


@mcp.tool()
def write_knowledge(node_id: UUID, expected_version: int, fields: dict) -> dict:
    """Create or edit a node. Generate ONE UUID for a new item, expected_version=0, fields={kind,title,...}.

    Fields: kind (topic/book/insight), title, body, parent_id (null = unfile), author and book_status
    (to_read/reading/finished, books only), archived, and optional source_type + source_id. Editing requires
    the version from read_knowledge. Send only changed fields. Reuse the exact ID, version and fields after
    a lost response. On a version conflict, reread. Save only what the user supplied or confirmed.
    """
    if expected_version < 0 or {"expected_version", "version"} & fields.keys():
        raise ValueError("Supply the nonnegative version only in expected_version")
    with _client() as c:
        node = _knowledge_result(c.put(f"/knowledge/nodes/{node_id}", json={**fields, "expected_version": expected_version}))
    return _node_header(node)


@mcp.tool()
def link_knowledge_source(node_id: UUID, source_type: Literal["timelog", "activity"], source_id: UUID,
                          expected_version: int | None = None) -> dict:
    """Link a completed record. Supply the current version to prevent a delayed retry from undoing a correction."""
    with _client() as c:
        params = {"expected_version": expected_version} if expected_version is not None else {}
        node = _knowledge_result(c.put(f"/knowledge/nodes/{node_id}/sources/{source_type}/{source_id}", params=params))
    return _node_header(node)


@mcp.tool()
def unlink_knowledge_source(node_id: UUID, source_type: Literal["timelog", "activity"], source_id: UUID,
                            expected_version: int) -> dict:
    """Correct a mistaken citation using its exact IDs and current node version. Preserve original time and text.

    An already absent link is a successful no-op. If reattached later, editing requires the new version.
    """
    with _client() as c:
        node = _knowledge_result(c.delete(f"/knowledge/nodes/{node_id}/sources/{source_type}/{source_id}",
                                          params={"expected_version": expected_version}))
    return _node_header(node)


def _chat_receipt(receipt):
    receipt["created_at"] = _utc_iso_to_beijing(receipt["created_at"])
    for link in receipt["reply"]["links"]:
        if link["href"].startswith("/") and not link["href"].startswith("//"):
            link["web_url"] = PUBLIC_SITE + link["href"]
    return receipt


@mcp.tool()
def read_conversation_history(limit: int = 5, before: int | None = None, after: int | None = None) -> dict:
    """Read this account's recent chat receipts in chronological order. Use the selected receipt id for a follow-up.

    With before, fetch older turns. With after, fetch newer turns. A fresh standalone instruction needs no lookup.
    """
    if not 1 <= limit <= 100 or (before is not None and after is not None):
        raise ValueError("Provide limit 1–100 and at most one cursor")
    params = {"limit": limit, "before": before, "after": after}
    with _client() as c:
        result = _knowledge_result(c.get("/conversation/messages", params={k: v for k, v in params.items() if v is not None}))
    return {"items": [_chat_receipt(item) for item in result["items"]], "has_more": result["has_more"]}


@mcp.tool()
def send_conversation_message(client_message_id: UUID, text: str, context_node_id: UUID | None = None,
                              context_source_type: Literal["timelog", "activity"] | None = None,
                              context_source_id: UUID | None = None, reply_to_id: int | None = None) -> dict:
    """Send one user instruction through the same conversation as the site. Reuse its UUID on network retry.

    Read reply.status: saved confirms a write, answer returns information, clarify requires a user answer.
    Pass the receipt id you are replying to as reply_to_id. Omit it for a standalone instruction. Reuse the same text and reference on retry.
    """
    if (context_source_type is None) != (context_source_id is None):
        raise ValueError("Supply both context_source_type and context_source_id")
    fields = {"client_message_id": str(client_message_id), "text": text, "context_node_id": context_node_id,
              "context_source_type": context_source_type, "context_source_id": context_source_id}
    with _client() as c:
        body = {k: str(v) for k, v in fields.items() if v is not None}
        body["reply_to_id"] = reply_to_id
        receipt = _knowledge_result(c.post("/conversation/messages", json=body))
    return _chat_receipt(receipt)


if __name__ == "__main__":
    mcp.run()
