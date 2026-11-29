"""User-scoped period views, scheduling policy and deliverable serialization."""
from datetime import date, datetime, timedelta, timezone
from fastapi import HTTPException
from sqlalchemy import select, or_, and_
from sqlalchemy.orm import aliased

from app.models.deliverable import Deliverable, DeliverableChange, HabitCadence
from app.models.goal import Goal, GoalType, GoalStatus
from app.models.task import Task, TaskStatus
from app.models.time_log import TimeLog, TimeLogStatus, TimeLogType
from app.services.journal import (DAY, actual_intervals, availability_start, entries_between,
                                  local_day, midnight_utc, period_window)

CLOSED = (TaskStatus.DONE, TaskStatus.CANCELLED)
TASK_FIELDS = ("title", "status", "due_date", "completed_at")
DETAIL_FIELDS = ("parent_id", "plan_id", "kind", "period_start", "acceptance", "due_at",
                 "progress_note", "next_step", "blocker", "next_followup_at",
                 "followup_state", "followup_paused", "version")


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def wire(value):
    return value.replace(tzinfo=timezone.utc) if isinstance(value, datetime) else value


def task_query(uid):
    parent = aliased(Task)
    return (select(Task, Deliverable, Goal, parent.title)
            .join(Deliverable, Deliverable.task_id == Task.id)
            .join(Goal, and_(Goal.id == Task.goal_id, Goal.user_id == uid))
            .outerjoin(parent, and_(parent.id == Deliverable.parent_id, parent.user_id == uid))
            .where(Task.user_id == uid))


def item(row):
    task, detail, goal, parent_title = row
    return {"id": task.id, "goal_id": goal.id, "goal_title": goal.title, "goal_year": goal.year,
            "goal_quarter": goal.quarter, "parent_title": parent_title,
            **{key: wire(getattr(task, key)) for key in TASK_FIELDS},
            **{key: wire(getattr(detail, key)) for key in DETAIL_FIELDS}}


async def row_for(db, uid, task_id):
    row = (await db.execute(task_query(uid).where(Task.id == task_id))).one_or_none()
    if row is None:
        raise HTTPException(404, "Deliverable not found")
    return row


async def detail_for(db, uid, task_id):
    result = item(await row_for(db, uid, task_id))
    history = await db.scalars(select(DeliverableChange).where(DeliverableChange.task_id == task_id,
                                     DeliverableChange.user_id == uid).order_by(DeliverableChange.id))
    children = await db.execute(task_query(uid).where(Deliverable.parent_id == task_id)
                                .order_by(Task.due_date.asc().nulls_last(), Task.title, Task.id))
    result["children"] = [item(child) for child in children]
    result["history"] = [{"at": wire(change.at), "changes": change.changes} for change in history]
    return result


async def quarter_goal(db, uid, goal_id):
    goal = await db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == uid))
    if goal is None:
        raise HTTPException(404, "Quarterly goal not found")
    if (goal.goal_type != GoalType.QUARTERLY or goal.quarter not in (1, 2, 3, 4) or goal.is_archived
            or goal.status in (GoalStatus.CANCELLED, GoalStatus.COMPLETED)):
        raise HTTPException(422, "Choose an open quarterly goal")
    return goal


async def habit_view(db, uid, start, end):
    settings = (await db.execute(select(HabitCadence, Goal).join(Goal, Goal.id == HabitCadence.goal_id)
                     .where(Goal.user_id == uid).order_by(Goal.title))).all()
    selected = []
    for habit, goal in settings:
        if goal.goal_type != GoalType.QUARTERLY or not goal.quarter:
            continue
        qstart, qend = period_window("quarter", date(goal.year, 3 * goal.quarter, 1))
        if qstart < end and start < qend:
            selected.append((habit, goal))
    if not selected:
        return []
    left, right = midnight_utc(start), midnight_utc(end)
    entries = await entries_between(db, uid, left, right)
    sessions, days = {}, {}
    for entry, a, b in actual_intervals(entries, left, min(right, utc_now())):
        sessions.setdefault(entry.goal_id, set()).add(entry.id)
        active = days.setdefault(entry.goal_id, set())
        day, last = local_day(a), local_day(b - timedelta(microseconds=1))
        while day <= last:
            active.add(day)
            day += DAY
    return [{"goal_id": goal.id, "goal_title": goal.title, "unit": habit.unit,
             "frequency": habit.frequency,
             "actual": len((sessions if habit.unit == "sessions" else days).get(goal.id, ()))}
            for habit, goal in selected]


async def period_view(db, uid, kind, anchor):
    start, end = period_window(kind, anchor)
    assigned = Deliverable.period_start.between(start, end - DAY)
    if kind == "week":
        assigned = and_(Deliverable.kind == "week", assigned)
    conditions = [assigned, Task.due_date.between(start, end - DAY)]
    if start <= local_day(utc_now()) < end:
        conditions.append(and_(Task.status.not_in(CLOSED), Task.due_date < start))
    rows = await db.execute(task_query(uid).where(or_(*conditions))
                            .order_by(Task.due_date.asc().nulls_last(), Deliverable.due_at.asc().nulls_last(), Task.title, Task.id))
    return {"kind": kind, "start": start, "end": end - DAY, "items": [item(row) for row in rows],
            "habits": await habit_view(db, uid, start, end)}


async def automatic_followup(db, uid, due_date, due_at):
    if due_date is None:
        return None
    now = utc_now()
    contact_day = due_date - DAY
    deadline = due_at or midnight_utc(due_date + DAY)
    start_minute = max(360, await availability_start(db, uid))
    candidate = max(now, midnight_utc(contact_day) + timedelta(minutes=max(540, start_minute)))
    if candidate >= deadline:
        return None
    entries = await entries_between(db, uid, candidate, deadline)
    while candidate < deadline:
        opening = midnight_utc(local_day(candidate)) + timedelta(minutes=start_minute)
        candidate = max(opening, candidate)
        busy = [entry for entry in entries if entry.state != "skipped" and entry.start_time <= candidate
                and (entry.end_time is None or candidate < entry.end_time)]
        if not busy:
            return candidate if candidate < deadline else None
        if any(e.end_time is None for e in busy):
            return None
        candidate = max(e.end_time for e in busy)
    return None


async def due_items(db, uid):
    now = utc_now()
    today = local_day(now)
    opening = midnight_utc(today) + timedelta(minutes=max(360, await availability_start(db, uid)))
    if now < opening:
        return []
    entries = await entries_between(db, uid, now, now + timedelta(microseconds=1))
    if any(e.state != "skipped" for e in entries):
        return []
    # Read the delivery history rather than today's open tasks: closing an earlier
    # outcome must not accidentally free another unsolicited same-day message.
    receipts = await db.scalars(select(DeliverableChange).where(
        DeliverableChange.user_id == uid, DeliverableChange.at >= midnight_utc(today),
        DeliverableChange.at < midnight_utc(today + DAY)).order_by(DeliverableChange.id))
    reserved = set()
    for receipt in receipts:
        state = receipt.changes.get("followup_state", {})
        if state.get("after") == "sent" and not receipt.changes.get("explicit_contact"):
            reserved.add(receipt.task_id)
        elif state == {"before": "sent", "after": "pending"} and receipt.changes.get("release_receipt"):
            reserved.discard(receipt.task_id)
    # A linked pending plan owns its end-of-session check-in.
    linked = select(TimeLog.id).where(TimeLog.id == Deliverable.plan_id, TimeLog.user_id == uid,
                TimeLog.goal_id == Task.goal_id, TimeLog.log_type == TimeLogType.PLANNED,
                or_(TimeLog.status == TimeLogStatus.PENDING, TimeLog.status.is_(None))).exists()
    query = task_query(uid).where(Task.status.not_in(CLOSED),
                Deliverable.followup_paused.is_(False), Deliverable.next_followup_at <= now,
                Deliverable.followup_state.in_(("scheduled", "pending")), ~linked)
    if reserved:
        query = query.where(Deliverable.followup_explicit.is_(True))
    rows = await db.execute(query.order_by(Task.due_date.asc().nulls_last(), Deliverable.next_followup_at, Task.id))
    result = []
    normal_added = False
    for row in rows:
        if row[1].followup_explicit or not normal_added:
            result.append(item(row))
            normal_added |= not row[1].followup_explicit
    return result
