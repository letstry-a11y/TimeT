"""Agent writes and user-scoped read views for deliverables."""
from datetime import date as Date, timezone
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models.deliverable import Deliverable, DeliverableChange, HabitCadence
from app.models.goal import Goal, GoalType
from app.models.task import Task, TaskStatus
from app.models.time_log import TimeLog, TimeLogType, TimeLogStatus
from app.models.user import User
from app.schemas.deliverable import DeliverableCreate, DeliverablePatch, HabitSettings, Kind
from app.services import deliverables as svc
from app.services.journal import local_day, lock_journal_user, period_window

router = APIRouter()
DB = Annotated[AsyncSession, Depends(get_db)]
Account = Annotated[User, Depends(get_current_user)]


@router.get("")
async def list_deliverables(kind: Kind, date: Date, db: DB, user: Account):
    return await svc.period_view(db, user.id, kind, date)


@router.get("/upcoming")
async def next_deliverable(db: DB, user: Account):
    row = (await db.execute(svc.task_query(user.id).where(Task.status.not_in(svc.CLOSED))
                 .order_by(Task.due_date.asc().nulls_last(), Deliverable.due_at.asc().nulls_last(),
                           Deliverable.period_start, Task.id).limit(1))).first()
    return svc.item(row) if row else None


@router.get("/followups/due")
async def followups_due(db: DB, user: Account):
    return await svc.due_items(db, user.id)


@router.put("/habits/{goal_id}")
async def set_habit(goal_id: UUID, body: HabitSettings, db: DB, user: Account):
    if body.unit == "days" and body.frequency > 7:
        raise HTTPException(422, "A week has at most seven active days")
    await lock_journal_user(db, user.id)
    goal = await svc.quarter_goal(db, user.id, goal_id)
    habit = await db.get(HabitCadence, goal_id)
    if not habit:
        habit = HabitCadence(goal_id=goal_id)
        db.add(habit)
    habit.unit, habit.frequency = body.unit, body.frequency
    await db.commit()
    return {"goal_id": goal_id, "goal_title": goal.title, **body.model_dump()}


@router.get("/quarter/{goal_id}")
async def quarter_deliverables(goal_id: UUID, db: DB, user: Account):
    goal = await db.scalar(select(Goal.id).where(Goal.id == goal_id, Goal.user_id == user.id,
                                                 Goal.goal_type == GoalType.QUARTERLY))
    if not goal:
        raise HTTPException(404, "Quarterly goal not found")
    rows = await db.execute(svc.task_query(user.id).where(Task.goal_id == goal_id)
                            .order_by(Task.due_date.asc().nulls_last(), Deliverable.due_at.asc().nulls_last(),
                                      Deliverable.period_start, Task.title, Task.id))
    return [svc.item(row) for row in rows]


@router.get("/for-plan/{plan_id}")
async def linked_deliverables(plan_id: UUID, db: DB, user: Account):
    rows = await db.execute(svc.task_query(user.id).where(Deliverable.plan_id == plan_id,
                   Task.status.not_in(svc.CLOSED), Deliverable.followup_paused.is_(False),
                   Deliverable.followup_state != "sent").order_by(Task.title, Task.id))
    return [svc.item(row) for row in rows]


@router.get("/{task_id}")
async def get_deliverable(task_id: UUID, db: DB, user: Account):
    return await svc.detail_for(db, user.id, task_id)


async def replay(db, uid, body, task_id=None):
    """Serialize mutations for an account, including concurrent retries of creation."""
    await lock_journal_user(db, uid)
    fingerprint = sha256((str(task_id or "create") + body.model_dump_json(exclude_unset=True)).encode()).hexdigest()
    event = await db.scalar(select(DeliverableChange).where(DeliverableChange.user_id == uid,
                                                     DeliverableChange.request_id == body.request_id))
    if event and event.fingerprint != fingerprint:
        raise HTTPException(409, "Request ID already used for another mutation")
    return fingerprint, event


def naive(stamp):
    return stamp.astimezone(timezone.utc).replace(tzinfo=None) if stamp else None


def deadlines(data, task):
    if "due_at" in data:
        stamp = naive(data["due_at"])
        if stamp is not None:
            local = local_day(stamp)
            if "due_date" in data and data["due_date"] != local:
                raise HTTPException(422, "due_date and due_at must specify the same Beijing day")
            data["due_date"] = local
        data["due_at"] = stamp
    elif "due_date" in data and task and data["due_date"] != task.due_date:
        data["due_at"] = None


async def verify_links(db, uid, goal_id, kind, parent_id, plan_id, id=None):
    if parent_id:
        if kind != "week" or parent_id == id:
            raise HTTPException(422, "Only a weekly deliverable may belong to a monthly one")
        parent, details, _, _ = await svc.row_for(db, uid, parent_id)
        if details.kind != "month" or parent.goal_id != goal_id:
            raise HTTPException(422, "The monthly parent must belong to the same quarterly goal")
    if plan_id:
        plan = await db.scalar(select(TimeLog).where(TimeLog.id == plan_id, TimeLog.user_id == uid))
        if plan is None or plan.log_type != TimeLogType.PLANNED or plan.goal_id != goal_id:
            raise HTTPException(422, "Link a plan from this account and quarterly goal")


async def apply_followup(db, uid, body, data, task, detail):
    linked_receipt = data.pop("confirm_plan_id", None)
    if linked_receipt and data.get("followup_state") != "sent":
        raise HTTPException(422, "A plan receipt must confirm dispatch")
    status = data.get("status", task.status)
    paused = data.get("followup_paused", detail.followup_paused)
    chosen = "next_followup_at" in data
    requested_state = data.get("followup_state")
    changes_due = (("due_date" in data and task.due_date != data["due_date"])
                   or ("due_at" in data and detail.due_at != data["due_at"]))
    next_at = detail.next_followup_at
    if chosen:
        next_at = naive(data["next_followup_at"])
        data["followup_explicit"] = next_at is not None
    elif changes_due or (("followup_paused" in data or not detail.version) and not detail.followup_explicit):
        data["followup_explicit"] = False
        next_at = await svc.automatic_followup(db, uid, data.get("due_date", task.due_date),
                                              data.get("due_at", detail.due_at))
    if requested_state and (status in svc.CLOSED or paused):
        raise HTTPException(409, "Follow-up paused or closed")
    if status in svc.CLOSED or paused:
        data.update(next_followup_at=None, followup_state="none" if status in svc.CLOSED else "paused",
                    followup_explicit=False)
    elif requested_state:
        if len(body.model_fields_set - {"request_id", "version", "followup_state", "confirm_plan_id"}) > 0:
            raise HTTPException(422, "Change the dispatch receipt in a separate request")
        if not next_at and not linked_receipt:
            raise HTTPException(409, "No contact time registered")
        if requested_state == "sent":
            if linked_receipt:
                plan = await db.scalar(select(TimeLog).where(TimeLog.id == linked_receipt, TimeLog.user_id == uid))
                if (detail.plan_id != linked_receipt or not plan or not plan.end_time
                        or plan.log_type != TimeLogType.PLANNED or plan.status not in (None, TimeLogStatus.PENDING)
                        or plan.end_time > svc.utc_now() or detail.followup_state == "sent"):
                    raise HTTPException(409, "Plan is no longer eligible for an end-of-session check-in")
            elif task.id not in {row["id"] for row in await svc.due_items(db, uid)}:
                raise HTTPException(409, "Follow-up is no longer eligible")
        elif requested_state == "scheduled" and detail.followup_state == "sent":
            raise HTTPException(409, "This follow-up was already delivered")
    elif (chosen or changes_due or "followup_paused" in data or not detail.version):
        data.update(next_followup_at=next_at, followup_state="pending" if next_at else "none")


async def persist(db, uid, body, key, task, detail, changes):
    db.add(DeliverableChange(user_id=uid, task_id=task.id, request_id=body.request_id,
                             fingerprint=key, changes=jsonable_encoder(changes), at=svc.utc_now()))
    await db.commit()
    return await svc.detail_for(db, uid, task.id)


@router.post("", status_code=201)
async def create_deliverable(body: DeliverableCreate, db: DB, user: Account):
    uid = user.id
    key, existing = await replay(db, uid, body)
    if existing:
        return await svc.detail_for(db, uid, existing.task_id)
    goal = await svc.quarter_goal(db, uid, body.goal_id)
    await verify_links(db, uid, goal.id, body.kind, body.parent_id, body.plan_id)
    start, end = period_window(body.kind, body.period_start)
    quarter_start, quarter_end = period_window("quarter", Date(goal.year, 3 * goal.quarter, 1))
    if end <= quarter_start or start >= quarter_end:
        raise HTTPException(422, "Planning period does not overlap the selected quarter")
    data = body.model_dump(exclude_unset=True, exclude={"request_id", "goal_id", "title", "period_start"})
    deadlines(data, None)
    task = Task(user_id=uid, title=body.title, goal_id=goal.id, due_date=data.pop("due_date", None),
                status=TaskStatus.TODO)
    detail = Deliverable(period_start=start)
    await apply_followup(db, uid, body, data, task, detail)
    for name, value in data.items():
        setattr(detail, name, value)
    db.add(task)
    await db.flush()
    detail.task_id = task.id
    db.add(detail)
    return await persist(db, uid, body, key, task, detail, {"created": {"before": None, "after": task.title}})


@router.patch("/{task_id}")
async def update_deliverable(task_id: UUID, body: DeliverablePatch, db: DB, user: Account):
    uid = user.id
    key, existing = await replay(db, uid, body, task_id)
    if existing:
        return await svc.detail_for(db, uid, existing.task_id)
    task, detail, _, _ = await svc.row_for(db, uid, task_id)
    if detail.version != body.version:
        raise HTTPException(409, "Deliverable changed. Read the latest version before editing")
    data = body.model_dump(exclude_unset=True, exclude={"request_id", "version"})
    if not data or any(name in data and data[name] is None for name in
                       ("goal_id", "title", "kind", "period_start", "acceptance", "status", "followup_state")):
        raise HTTPException(422, "Provide a valid change")
    if task.status in svc.CLOSED and data.get("status") not in (TaskStatus.TODO, TaskStatus.IN_PROGRESS):
        raise HTTPException(409, "Reopen this deliverable before changing it")
    goal_id = data.get("goal_id", task.goal_id)
    kind = data.get("kind", detail.kind)
    if goal_id != task.goal_id:
        target = await svc.quarter_goal(db, uid, goal_id)
        start, end = period_window(kind, data.get("period_start", detail.period_start))
        qstart, qend = period_window("quarter", Date(target.year, 3 * target.quarter, 1))
        if end <= qstart or start >= qend:
            raise HTTPException(422, "Planning period does not overlap the new quarterly goal")
    if goal_id != task.goal_id or kind != detail.kind:
        child = await db.scalar(select(Deliverable.task_id).where(Deliverable.parent_id == task_id).limit(1))
        if child:
            raise HTTPException(409, "Move linked milestones before changing the parent quarter or kind")
    if {"parent_id", "plan_id", "goal_id", "kind"} & data.keys():
        await verify_links(db, uid, goal_id, kind, data.get("parent_id", detail.parent_id),
                           data.get("plan_id", detail.plan_id), task_id)
    if "period_start" in data or kind != detail.kind:
        data["period_start"] = period_window(kind, data.get("period_start", detail.period_start))[0]
    deadlines(data, task)
    await apply_followup(db, uid, body, data, task, detail)
    if "status" in data and data["status"] != task.status:
        data["completed_at"] = svc.utc_now() if data["status"] == TaskStatus.DONE else None
    elif task.status == TaskStatus.TODO and (data.get("progress_note") or data.get("blocker")):
        data["status"] = TaskStatus.IN_PROGRESS
    changes = {}
    for name, value in data.items():
        model = task if name in (*svc.TASK_FIELDS, "goal_id") else detail
        previous = getattr(model, name)
        if previous != value:
            changes[name] = {"before": svc.wire(previous), "after": svc.wire(value)}
            setattr(model, name, value)
    if data.get("followup_state") == "sent" and (detail.followup_explicit or body.confirm_plan_id):
        changes["explicit_contact"] = {"before": None, "after": True}
    if body.model_fields_set == {"request_id", "version", "followup_state"} and body.followup_state == "pending":
        changes["release_receipt"] = {"before": None, "after": True}
    detail.version += 1
    return await persist(db, uid, body, key, task, detail, changes)
