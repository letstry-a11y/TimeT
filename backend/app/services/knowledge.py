"""User-scoped knowledge operations. Writes flush inside the caller's transaction."""
import hashlib
import json
from datetime import date, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import String, and_, cast, false, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, GoalType
from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.time_log import TimeLog
from app.schemas.knowledge import ArchiveFilter, BookStatus, Kind, KnowledgeSummary, KnowledgeView, KnowledgeWrite, PeriodBasis, SourceType, SourceView
from app.services.journal import local_day, lock_journal_user, midnight_utc


async def _node(db, user_id, node_id):
    row = await db.scalar(select(KnowledgeNode).where(
        KnowledgeNode.user_id == user_id, KnowledgeNode.id == node_id,
    ).execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "Knowledge node not found")
    return row


async def get_node(db: AsyncSession, user_id: UUID, node_id: UUID) -> KnowledgeView:
    return KnowledgeView.model_validate(await _node(db, user_id, node_id))


async def _quarterly_goal_ids(db, owner, goal_id):
    goal_kind = func.lower(func.trim(cast(Goal.goal_type, String)))
    target = (await db.execute(select(Goal.year, goal_kind.label("kind"))
                               .where(Goal.user_id == owner, Goal.id == goal_id))).first()
    if target is None:
        raise HTTPException(404, "Goal not found")
    goals = select(Goal.id).where(Goal.user_id == owner, goal_kind == GoalType.QUARTERLY.value)
    if target.kind == GoalType.YEARLY.value:
        goals = goals.where(Goal.parent_id == goal_id, Goal.year == target.year)
    else:
        goals = goals.where(Goal.id == goal_id)
    return goals


def _citing_node_ids(owner, *, goals, window, source_type, source_id):
    # Apply every source constraint to the same original, then match the
    # (type, id) pair. A second citation elsewhere on the node cannot satisfy
    # a different part of the filter, even if both source tables reuse a UUID.
    predicates = []
    now = datetime.utcnow()
    for typ, model in (("timelog", TimeLog), ("activity", DailyActivity)):
        if (source_type is not None and source_type != typ) or (typ == "activity" and goals is not None):
            continue
        records = select(model.id)
        if window is not None:
            records = records.where(model.start_time >= window[0], model.start_time < window[1])
        if source_id is not None:
            records = records.where(model.id == source_id)
        if goals is not None:
            records = records.where(TimeLog.goal_id.in_(goals))
        records = records.where(*confirmed_source_conditions(model, owner, now))
        predicates.append(and_(KnowledgeSource.source_type == typ, KnowledgeSource.source_id.in_(records)))
    return select(KnowledgeSource.node_id).where(or_(false(), *predicates))


async def list_nodes(db: AsyncSession, user_id: UUID, *, kind: Kind | None = None,
                     book_status: BookStatus | None = None,
                     q: str | None = None, parent_id: UUID | None = None, roots_only: bool = False,
                     inbox: bool = False, archived: ArchiveFilter = "active", source_type: SourceType | None = None,
                     source_id: UUID | None = None, skip: int = 0, limit: int = 100,
                     summary: bool = False, goal_id: UUID | None = None, period_basis: PeriodBasis | None = None,
                     from_day: date | None = None, to_day: date | None = None) -> list[KnowledgeView | KnowledgeSummary]:
    if (source_id is not None and source_type is None) or (source_type and source_id is None and period_basis != "source"):
        raise HTTPException(422, "Supply source_type and source_id together")
    stmt = select(KnowledgeNode).where(KnowledgeNode.user_id == user_id)
    window = None
    if any(value is not None for value in (period_basis, from_day, to_day)):
        if period_basis is None or from_day is None or to_day is None:
            raise HTTPException(422, "Supply period_basis, from_day and to_day together")
        if from_day > to_day:
            raise HTTPException(422, "from_day must be on or before to_day")
        window = midnight_utc(from_day), midnight_utc(to_day + timedelta(days=1))
        stmt = stmt.where(KnowledgeNode.kind.in_(("book", "insight")))
        if period_basis == "added":
            stmt = stmt.where(KnowledgeNode.created_at >= window[0], KnowledgeNode.created_at < window[1])
    if goal_id is not None or period_basis == "source":
        goals = await _quarterly_goal_ids(db, user_id, goal_id) if goal_id is not None else None
        matches = _citing_node_ids(user_id, goals=goals, window=window if period_basis == "source" else None,
                                   source_type=source_type, source_id=source_id)
        stmt = stmt.where(KnowledgeNode.id.in_(matches))
    elif source_id is not None:
        # The plain backlink query also finds citations whose originals were later withdrawn.
        stmt = stmt.where(select(KnowledgeSource.node_id).where(
            KnowledgeSource.node_id == KnowledgeNode.id, KnowledgeSource.source_type == source_type,
            KnowledgeSource.source_id == source_id,
        ).exists())
    if archived != "all":
        stmt = stmt.where(KnowledgeNode.archived.is_(archived == "archived"))
    if kind:
        stmt = stmt.where(KnowledgeNode.kind == kind)
    if book_status:
        stmt = stmt.where(KnowledgeNode.book_status == book_status)
    if q and q.strip():
        stmt = stmt.where(or_(*(field.icontains(q.strip(), autoescape=True) for field in (
            KnowledgeNode.title, KnowledgeNode.body, KnowledgeNode.author,
        ))))
    if parent_id:
        stmt = stmt.where(KnowledgeNode.parent_id == parent_id)
    if roots_only or inbox:
        stmt = stmt.where(KnowledgeNode.parent_id.is_(None))
    if inbox:
        stmt = stmt.where(KnowledgeNode.kind.in_(("book", "insight")))
    stmt = stmt.order_by(KnowledgeNode.created_at, KnowledgeNode.id).offset(skip).limit(limit)
    if summary:
        columns = [getattr(KnowledgeNode, field) for field in KnowledgeSummary.model_fields]
        result = await db.execute(stmt.with_only_columns(*columns))
        return [KnowledgeSummary.model_validate(row) for row in result.mappings()]
    rows = await db.scalars(stmt)
    return [KnowledgeView.model_validate(row) for row in rows]


async def _validate_parent(db, user_id, node_id, kind, parent_id):
    if parent_id is None:
        return
    if parent_id == node_id:
        raise HTTPException(422, "A node cannot contain itself")
    parent = await _node(db, user_id, parent_id)
    if parent.archived:
        raise HTTPException(409, "Restore the parent before filing an item under it")
    if parent.kind != "topic" and not (kind == "insight" and parent.kind == "book"):
        raise HTTPException(422, "This parent cannot contain the selected kind of node")
    if kind == "topic":
        # UNION bounds traversal even if a historical import contains a loop.
        ancestors = select(KnowledgeNode.id, KnowledgeNode.parent_id).where(
            KnowledgeNode.id == parent_id, KnowledgeNode.user_id == user_id,
        ).cte("ancestors", recursive=True)
        ancestors = ancestors.union(select(KnowledgeNode.id, KnowledgeNode.parent_id).where(
            KnowledgeNode.id == ancestors.c.parent_id, KnowledgeNode.user_id == user_id,
        ))
        if await db.scalar(select(ancestors.c.id).where(ancestors.c.id == node_id).limit(1)):
            raise HTTPException(409, "Moving this topic would create a cycle")


def _source_model(source_type):
    if source_type == "timelog":
        return TimeLog
    if source_type == "activity":
        return DailyActivity
    raise HTTPException(422, "Unknown source type")


def confirmed_source_conditions(model, owner, cutoff):
    """Resolve only complete, owned originals for both reports and portable documents."""
    filters = [model.user_id == owner, model.end_time > model.start_time, model.end_time <= cutoff]
    if model is TimeLog:
        # Match the Trim/case handling of historical TolerantEnum values, and
        # require an affirmative actual type before showing original text.
        kind = func.lower(func.trim(cast(TimeLog.log_type, String)))
        status = func.lower(func.trim(cast(TimeLog.status, String)))
        filters.extend([TimeLog.is_running.is_(False), or_(
            kind.in_(("manual", "clock_in")), and_(kind == "planned", status == "completed"),
        )])
    return filters


async def _validate_source(db, user_id, source_type, source_id):
    model = _source_model(source_type)
    result = await db.execute(_source_rows(source_type, user_id, datetime.utcnow()).where(model.id == source_id))
    row = result.first()
    if row is not None:
        return row
    if await db.scalar(select(model.id).where(model.id == source_id, model.user_id == user_id)):
        raise HTTPException(409, "Only completed time records can be linked")
    raise HTTPException(404, "Source record not found")


def _source_rows(source_type, owner, now):
    model = _source_model(source_type)
    if model is TimeLog:
        goal_fields = (Goal.id.label("goal_id"), Goal.title.label("goal_title"), Goal.year, Goal.quarter)
    else:
        goal_fields = tuple(literal(None).label(field) for field in ("goal_id", "goal_title", "year", "quarter"))
    stmt = select(literal(source_type).label("source_type"), model.id.label("source_id"), model.start_time,
                  model.end_time, model.note, *goal_fields).select_from(model)
    if model is TimeLog:
        # Never expose another account's goal metadata through a stale imported foreign key.
        stmt = stmt.outerjoin(Goal, and_(Goal.id == TimeLog.goal_id, Goal.user_id == owner))
    return stmt.where(*confirmed_source_conditions(model, owner, now))


def _source_view(source_type, source_id, row):
    if row is None:
        return SourceView(source_type=source_type, source_id=source_id, available=False)
    return SourceView(source_type=source_type, source_id=source_id, available=True, day=local_day(row.start_time),
                      start_time=row.start_time, end_time=row.end_time, note=row.note,
                      goal_id=row.goal_id, goal_title=row.goal_title, year=row.year, quarter=row.quarter)


async def get_source(db: AsyncSession, user_id: UUID, source_type: SourceType, source_id: UUID) -> SourceView:
    row = await _validate_source(db, user_id, source_type, source_id)
    return _source_view(source_type, source_id, row)


async def list_source_candidates(db: AsyncSession, user_id: UUID, *, from_day: date | None = None,
                                 to_day: date | None = None, unlinked: bool = True, source_type: SourceType | None = None,
                                 skip: int = 0, limit: int = 10) -> list[SourceView]:
    now = datetime.utcnow()
    to_day = to_day or local_day(now)
    from_day = from_day or to_day - timedelta(days=6)
    if not 0 <= (to_day - from_day).days < 31:
        raise HTTPException(422, "Choose between 1 and 31 Beijing calendar days")
    lower, upper = midnight_utc(from_day), min(now, midnight_utc(to_day + timedelta(days=1)))
    parts = []
    for typ in ((source_type,) if source_type else ("timelog", "activity")):
        model = _source_model(typ)
        stmt = _source_rows(typ, user_id, now).where(model.start_time >= lower, model.start_time < upper)
        if unlinked:
            cited = select(KnowledgeSource.node_id).join(KnowledgeNode, KnowledgeNode.id == KnowledgeSource.node_id).where(
                KnowledgeNode.user_id == user_id, KnowledgeSource.source_type == typ, KnowledgeSource.source_id == model.id,
            )
            stmt = stmt.where(~cited.exists())
        parts.append(stmt)
    candidates = union_all(*parts).subquery()
    rows = await db.execute(select(candidates).order_by(candidates.c.start_time.desc(), candidates.c.source_type,
                                                       candidates.c.source_id).offset(skip).limit(limit))
    return [_source_view(row.source_type, row.source_id, row) for row in rows]


def shelved_sources(owner, typ):
    # Insights may cite a reading before its book is added. Only a book link settles discovery.
    return select(KnowledgeSource.source_id).join(KnowledgeNode, KnowledgeNode.id == KnowledgeSource.node_id).where(
        KnowledgeNode.user_id == owner, KnowledgeNode.kind == "book", KnowledgeSource.source_type == typ)


async def reading_history_rows(db, user_id, *, cutoff, after=None, limit=65):
    """Scan a bounded window of title-like notes in stable newest-first order."""
    parts = []
    for typ in ("timelog", "activity"):
        model = _source_model(typ)
        note = func.lower(func.trim(model.note))
        prefixes = ("read%", "阅读%", "读%", "看书%")
        parts.append(_source_rows(typ, user_id, cutoff).where(
            model.id.not_in(shelved_sources(user_id, typ)), note.not_in(("read", "reading", "阅读", "读书", "读", "看书")), func.length(note) <= 340,
            or_(*(note.like(pattern) for pattern in prefixes))))
    rows = union_all(*parts).subquery()
    c = rows.c
    stmt = select(rows)
    if after:
        stamp, typ, original = datetime.fromisoformat(after[0]), after[1], UUID(after[2])
        stmt = stmt.where(or_(c.start_time < stamp,
            and_(c.start_time == stamp, c.source_type > typ),
            and_(c.start_time == stamp, c.source_type == typ, c.source_id > original)))
    result = await db.execute(stmt.order_by(c.start_time.desc(), c.source_type, c.source_id).limit(limit))
    return [_source_view(row.source_type, row.source_id, row) for row in result]


def _link(db, node, source_type, source_id):
    db.add(KnowledgeSource(node_id=node.id, source_type=source_type, source_id=source_id))
    if not node.source_count:
        node.source_type, node.source_id = source_type, source_id
    node.source_count += 1


def _check_source_edit(node, expected_version):
    if node.archived:
        raise HTTPException(409, "Restore this node before changing its sources")
    if expected_version is not None and node.version != expected_version:
        raise HTTPException(409, "Knowledge node changed; read its current version first")


def _bump(node, fingerprint=None):
    node.version += 1
    node.updated_at = datetime.utcnow()
    node.last_update_fingerprint = fingerprint


async def add_source(db: AsyncSession, user_id: UUID, node_id: UUID, source_type: SourceType,
                     source_id: UUID, *, expected_version: int | None = None) -> KnowledgeView:
    await lock_journal_user(db, user_id)
    node = await _node(db, user_id, node_id)
    if await db.get(KnowledgeSource, (node_id, source_type, source_id)) is None:
        _check_source_edit(node, expected_version)
        await _validate_source(db, user_id, source_type, source_id)
        _link(db, node, source_type, source_id)
        _bump(node)
        await db.flush()
    return KnowledgeView.model_validate(node)


async def remove_source(db: AsyncSession, user_id: UUID, node_id: UUID, source_type: SourceType,
                        source_id: UUID, *, expected_version: int) -> KnowledgeView:
    await lock_journal_user(db, user_id)
    node = await _node(db, user_id, node_id)
    link = await db.get(KnowledgeSource, (node_id, source_type, source_id))
    if link is None:
        return KnowledgeView.model_validate(node)
    _check_source_edit(node, expected_version)
    await db.delete(link)
    await db.flush()
    node.source_count -= 1
    if (node.source_type, node.source_id) == (source_type, source_id):
        first = (await db.execute(select(KnowledgeSource.source_type, KnowledgeSource.source_id)
            .where(KnowledgeSource.node_id == node_id)
            .order_by(KnowledgeSource.created_at, KnowledgeSource.source_type, KnowledgeSource.source_id)
            .limit(1))).first()
        node.source_type, node.source_id = first if first else (None, None)
    _bump(node)
    await db.flush()
    return KnowledgeView.model_validate(node)


def _digest(data):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


async def put_node(db: AsyncSession, user_id: UUID, node_id: UUID, command: KnowledgeWrite) -> KnowledgeView:
    await lock_journal_user(db, user_id)
    node = await db.get(KnowledgeNode, node_id, populate_existing=True)
    if node is not None and node.user_id != user_id:
        raise HTTPException(404, "Knowledge node not found")

    if command.expected_version == 0:
        if command.kind is None or command.title is None:
            raise HTTPException(422, "A new node needs a kind and title; edits need the current version")
        values = command.model_dump(exclude={"expected_version", "source_type", "source_id"})
        values.update(body=command.body or "", archived=command.archived or False)
        if command.kind == "book":
            values["book_status"] = command.book_status or "to_read"
        elif command.book_status is not None or command.author is not None:
            raise HTTPException(422, "Only books have an author and reading status")
        fingerprint = _digest({**values, "parent_id": str(command.parent_id) if command.parent_id else None,
                               "source_type": command.source_type, "source_id": str(command.source_id) if command.source_id else None})
        if node is not None:
            if node.create_fingerprint != fingerprint:
                raise HTTPException(409, "This ID already belongs to a different creation request")
            return KnowledgeView.model_validate(node)
        await _validate_parent(db, user_id, node_id, command.kind, command.parent_id)
        if command.source_id is not None:
            await _validate_source(db, user_id, command.source_type, command.source_id)
        node = KnowledgeNode(id=node_id, user_id=user_id, **values, version=1, source_count=0,
                             create_fingerprint=fingerprint)
        db.add(node)
        # Insert the referenced node first, including on databases with immediate foreign key checks.
        await db.flush()
        if command.source_id is not None:
            _link(db, node, command.source_type, command.source_id)
            await db.flush()
        return KnowledgeView.model_validate(node)

    if node is None:
        raise HTTPException(404, "Knowledge node not found")
    fingerprint = _digest(command.model_dump(mode="json", exclude_unset=True))
    if command.expected_version != node.version:
        if node.last_update_fingerprint == fingerprint:
            return KnowledgeView.model_validate(node)
        raise HTTPException(409, "Knowledge node changed; read its current version first")
    edits = command.model_dump(exclude_unset=True, exclude={"expected_version", "source_type", "source_id"})
    edits = {field: value for field, value in edits.items() if getattr(node, field) != value}
    if "kind" in edits:
        raise HTTPException(422, "A node's kind is fixed")
    if node.kind != "book" and ("author" in edits or "book_status" in edits):
        raise HTTPException(422, "Only books have an author and reading status")
    if node.kind == "book" and edits.get("book_status", node.book_status) is None:
        raise HTTPException(422, "Choose a reading status for the book")
    new_source = command.source_id is not None and await db.get(
        KnowledgeSource, (node_id, command.source_type, command.source_id),
    ) is None
    if not edits and not new_source:
        return KnowledgeView.model_validate(node)
    if node.archived and edits.get("archived") is not False:
        raise HTTPException(409, "Restore this node before editing it")
    if "parent_id" in edits or edits.get("archived") is False:
        await _validate_parent(db, user_id, node_id, node.kind, edits.get("parent_id", node.parent_id))
    if edits.get("archived") and await db.scalar(select(KnowledgeNode.id).where(
        KnowledgeNode.user_id == user_id, KnowledgeNode.parent_id == node_id, KnowledgeNode.archived.is_(False),
    ).limit(1)):
        raise HTTPException(409, "Move or archive active children first")
    if new_source:
        await _validate_source(db, user_id, command.source_type, command.source_id)
        _link(db, node, command.source_type, command.source_id)
    for field, value in edits.items():
        setattr(node, field, value)
    _bump(node, fingerprint)
    await db.flush()
    return KnowledgeView.model_validate(node)


async def list_sources(db: AsyncSession, user_id: UUID, node_id: UUID, *,
                       skip: int = 0, limit: int = 100) -> list[SourceView]:
    await _node(db, user_id, node_id)
    links = (await db.scalars(select(KnowledgeSource).where(KnowledgeSource.node_id == node_id)
             .order_by(KnowledgeSource.created_at, KnowledgeSource.source_type, KnowledgeSource.source_id)
             .offset(skip).limit(limit))).all()
    records = {}
    now = datetime.utcnow()
    for source_type, model in (("timelog", TimeLog), ("activity", DailyActivity)):
        ids = [link.source_id for link in links if link.source_type == source_type]
        if ids:
            rows = await db.execute(_source_rows(source_type, user_id, now).where(model.id.in_(ids)))
            records.update({(source_type, row.source_id): row for row in rows})
    result = []
    for link in links:
        source = records.get((link.source_type, link.source_id))
        result.append(_source_view(link.source_type, link.source_id, source))
    return result
