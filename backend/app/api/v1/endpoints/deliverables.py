"""Agent writes and user-scoped read views for deliverables."""
from datetime import date as Date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models.deliverable import Deliverable, HabitCadence
from app.models.goal import Goal, GoalType
from app.models.task import Task
from app.models.user import User
from app.schemas.deliverable import DeliverableCreate, DeliverablePatch, HabitSettings, Kind
from app.services import deliverable_writes, deliverables as svc
from app.services.journal import lock_journal_user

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


@router.post("", status_code=201)
async def create_deliverable(body: DeliverableCreate, db: DB, user: Account):
    return await deliverable_writes.create(db, user.id, body)


@router.patch("/{task_id}")
async def update_deliverable(task_id: UUID, body: DeliverablePatch, db: DB, user: Account):
    return await deliverable_writes.update(db, user.id, task_id, body)
