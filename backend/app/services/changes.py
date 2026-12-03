"""Account-scoped invalidation for clients of the single-process Docker API.

Observe committed SQLAlchemy changes, including writes made through the ordinary
agent endpoints. Counters carry no user data, object IDs, or global activity count.
"""
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
from uuid import UUID, uuid4

from sqlalchemy import event
from sqlalchemy.engine import Engine

TOPICS = ("time", "goals", "knowledge", "conversation", "reviews")
TABLE_TOPICS = {
    "time_logs": ("time", "goals", "reviews"),
    "daily_activities": ("time", "reviews"),
    "journal_availability": ("time", "reviews"),
    "goals": ("goals", "time", "reviews"),
    "visions": ("goals",), "tasks": ("goals", "reviews"),
    "goal_rewards": ("goals", "reviews"),
    "deliverables": ("goals", "reviews"), "deliverable_changes": ("goals",),
    "habit_cadences": ("goals", "reviews"), "review_snapshots": ("reviews",),
    "knowledge_nodes": ("knowledge", "reviews"), "knowledge_sources": ("knowledge", "reviews"),
    "conversation_messages": ("conversation",),
    "codex_bindings": ("conversation",), "codex_messages": ("conversation",),
}
_generation = uuid4().hex
_versions: dict[UUID, dict[str, int]] = {}
_guard = Lock()


def snapshot(owner):
    with _guard:
        counters = _versions.get(owner, {})
        return {"generation": _generation, "versions": {topic: counters.get(topic, 0) for topic in TOPICS}}


@dataclass
class Transaction:
    topics: set[str] = field(default_factory=set)
    checkpoints: list[set[str]] = field(default_factory=list)


@dataclass
class ChangeRequest:
    owner: UUID | None = None
    transactions: dict[object, Transaction] = field(default_factory=dict)
    committed: set[str] = field(default_factory=set)


_active: ContextVar[ChangeRequest | None] = ContextVar("timet_committed_changes", default=None)


def authenticated(owner):
    capture = _active.get()
    if capture is not None:
        capture.owner = owner


@event.listens_for(Engine, "after_cursor_execute")
def _dml(conn, cursor, _statement, _parameters, context, _many):
    capture = _active.get()
    if not capture or capture.owner is None or cursor.rowcount == 0 or not (
        context.isinsert or context.isupdate or context.isdelete
    ):
        return
    stmt = context.compiled.statement if context.compiled is not None else None
    table = getattr(getattr(stmt, "table", None), "name", None)
    topics = TABLE_TOPICS.get(table)
    if topics:
        capture.transactions.setdefault(conn, Transaction()).topics.update(topics)


@event.listens_for(Engine, "savepoint")
def _checkpoint(conn, _name):
    capture = _active.get()
    if capture and capture.owner:
        tx = capture.transactions.setdefault(conn, Transaction())
        tx.checkpoints.append(tx.topics.copy())


@event.listens_for(Engine, "rollback_savepoint")
def _undo(conn, _name, _context):
    capture = _active.get()
    tx = capture.transactions.get(conn) if capture else None
    if tx and tx.checkpoints:
        tx.topics = tx.checkpoints.pop()


@event.listens_for(Engine, "release_savepoint")
def _merge(conn, _name, _context):
    capture = _active.get()
    tx = capture.transactions.get(conn) if capture else None
    if tx and tx.checkpoints:
        tx.checkpoints.pop()


@event.listens_for(Engine, "rollback")
def _rollback(conn):
    capture = _active.get()
    if capture:
        capture.transactions.pop(conn, None)


@event.listens_for(Engine, "commit")
def _commit(conn):
    capture = _active.get()
    tx = capture.transactions.pop(conn, None) if capture else None
    if tx:
        capture.committed.update(tx.topics)


class ChangeMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            return await self.app(scope, receive, send)
        capture = ChangeRequest()
        token = _active.set(capture)
        try:
            async def publish_response(message):
                if (message["type"] == "http.response.start" and 200 <= message["status"] < 300
                        and capture.owner and capture.committed):
                    with _guard:
                        counters = _versions.setdefault(capture.owner, {})
                        for topic in capture.committed:
                            counters[topic] = counters.get(topic, 0) + 1
                await send(message)

            await self.app(scope, receive, publish_response)
        finally:
            _active.reset(token)
