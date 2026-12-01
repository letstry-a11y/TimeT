"""One personal reward per explicitly completed goal, shared by chat and the journal."""
from fastapi import HTTPException
from sqlalchemy import select

from app.models.goal import Goal, GoalStatus
from app.models.journal import GoalReward
from app.services.journal import local_day


def reward_view(row, title):
    return {"goal_id": row.goal_id, "title": title, "reward": row.reward,
            "outcome": row.outcome, "day": local_day(row.created_at)}


async def list_rewards(db, owner, year=None, *, limit=None):
    stmt = select(GoalReward, Goal.title).join(Goal, Goal.id == GoalReward.goal_id).where(
        GoalReward.user_id == owner, Goal.user_id == owner)
    if year is not None:
        stmt = stmt.where(Goal.year == year)
    rows = await db.execute(stmt.order_by(GoalReward.created_at.desc(), GoalReward.goal_id).limit(limit))
    return [reward_view(reward, title) for reward, title in rows]


async def reward_goal(db, owner, goal_id):
    return await db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == owner).with_for_update()
                           .execution_options(populate_existing=True))


async def stage_reward(db, goal, body):
    # Both callers hold the account lock and have selected this owned goal for update.
    existing = await db.get(GoalReward, goal.id)
    if existing:
        if existing.user_id != goal.user_id:
            raise HTTPException(404, "Goal not found")
        return reward_view(existing, goal.title), False
    if goal.status != GoalStatus.COMPLETED:
        raise HTTPException(409, "Confirm completion of this goal first")
    reward = GoalReward(goal_id=goal.id, user_id=goal.user_id, **body.model_dump())
    db.add(reward)
    await db.flush()
    return reward_view(reward, goal.title), True
