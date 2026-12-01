"""Compute a review from raw intervals, independently of any saved reviews."""
import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select, union_all

from app.models.goal import Goal, GoalStatus, GoalType
from app.models.deliverable import Deliverable
from app.models.journal import DailyActivity, GoalReward
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.task import Task, TaskStatus
from app.models.time_log import TimeLog
from app.services.knowledge import confirmed_source_conditions
from app.services.journal import (
    DAY, actual_intervals, availability_start, entries_between, local_day, midnight_utc,
    minutes, overlap_minutes, period_window, union,
)


def daily_minutes(intervals, start_minute=0):
    totals = defaultdict(float)
    opening_offset = timedelta(minutes=start_minute)
    for left, end in union(intervals):
        while left < end:
            day = local_day(left)
            midnight = midnight_utc(day)
            right = min(end, midnight + DAY)
            available_left = max(left, midnight + opening_offset)
            if right > available_left:
                totals[day] += (right - available_left).total_seconds() / 60
            left = right
    return totals


def trend(kind, start, end, days):
    def bucket(day):
        if kind == "five_year":
            return date(day.year, 1, 1)
        if kind in ("year", "quarter"):
            return day.replace(day=1)
        return day

    values = {}
    for offset in range((end - start).days):
        day = start + offset * DAY
        key = bucket(day)
        values[key] = values.get(key, 0) + days.get(day, 0)
    return [{"date": key, "minutes": round(value, 2)} for key, value in values.items()]


async def period_knowledge(db, user_id, lower, upper, evaluated_at):
    """Count knowledge by registration day and cited work separately by original start day."""
    registered = (
        KnowledgeNode.user_id == user_id, KnowledgeNode.kind.in_(("book", "insight")),
        KnowledgeNode.created_at >= lower, KnowledgeNode.created_at < upper,
    )
    totals = dict((await db.execute(select(KnowledgeNode.kind, func.count())
                  .where(*registered).group_by(KnowledgeNode.kind))).all())
    # Start with actual records in the date window and test the reverse citation
    # index. This counts one source even when it is cited by several insights.
    counts = []
    for source_type, model in (("timelog", TimeLog), ("activity", DailyActivity)):
        cited = select(KnowledgeSource.node_id).join(KnowledgeNode, KnowledgeNode.id == KnowledgeSource.node_id).where(
            KnowledgeSource.source_type == source_type, KnowledgeSource.source_id == model.id,
            KnowledgeNode.user_id == user_id, KnowledgeNode.kind.in_(("book", "insight")),
            KnowledgeSource.created_at <= evaluated_at,
        ).exists()
        statement = select(func.count().label("n")).select_from(model).where(
            model.start_time >= lower, model.start_time < upper, *confirmed_source_conditions(model, user_id, evaluated_at), cited,
        )
        counts.append(statement)
    linked_sources = await db.scalar(select(func.sum(union_all(*counts).subquery().c.n)))
    if not totals and not linked_sources:
        return None
    limit = 20
    items = []
    if totals:
        rows = await db.execute(select(KnowledgeNode.id, KnowledgeNode.kind, KnowledgeNode.title, KnowledgeNode.created_at)
            .where(*registered).order_by(KnowledgeNode.created_at.desc(), KnowledgeNode.id).limit(limit))
        items = [{"id": str(node_id), "kind": kind, "title": title, "registered_day": local_day(stamp)}
                 for node_id, kind, title, stamp in rows]
    return {"books": totals.get("book", 0), "insights": totals.get("insight", 0),
            "linked_sources": linked_sources, "item_limit": limit, "items": items}


async def quarter_goals(db, user_id, start, end):
    rows = await db.scalars(select(Goal).where(
        Goal.user_id == user_id, Goal.goal_type == GoalType.QUARTERLY,
        Goal.year.between(start.year, (end - DAY).year)
    ).order_by(Goal.sort_order, Goal.title, Goal.id))
    first = start.year * 4 + (start.month - 1) // 3
    last_day = end - DAY
    last = last_day.year * 4 + (last_day.month - 1) // 3
    return [g for g in rows if g.quarter and first <= g.year * 4 + g.quarter - 1 <= last]


async def focus_options(db, user_id, day, now):
    """Suggest one small next session using quarter pace and the last seven days."""
    start, end = period_window("quarter", day)
    recent_start = midnight_utc(day - 6 * DAY)
    recent_end = min(midnight_utc(day + DAY), now)
    entries = await entries_between(db, user_id, recent_start, recent_end)
    intervals = defaultdict(list)
    for entry, left, right in actual_intervals(entries, recent_start, recent_end):
        intervals[entry.goal_id].append((left, right))
    goals = await quarter_goals(db, user_id, start, end)
    options = []
    for goal in goals:
        if goal.is_archived or goal.status not in (GoalStatus.IN_PROGRESS, GoalStatus.NOT_STARTED):
            continue
        if (goal.start_date and goal.start_date > day) or (goal.end_date and goal.end_date < day):
            continue
        recent = intervals[goal.id]
        options.append({
            "id": str(goal.id), "title": goal.title,
            "logged_hours": float(goal.accumulated_hours), "target_hours": float(goal.target_hours or 0),
            "recent_minutes": minutes(recent), "recent_days": len(daily_minutes(recent)),
        })
    pace = ((day - start).days + 1) / (end - start).days
    def priority(item):
        target = item["target_hours"]
        progress = item["logged_hours"] / target if target else None
        weekly_minutes = target * 60 * 7 / (end - start).days
        recent_share = min(1, item["recent_minutes"] / weekly_minutes) if weekly_minutes else 0
        return (progress is not None and progress >= 1,
                progress - pace + recent_share * 0.15 if progress is not None else 0,
                item["recent_days"], item["recent_minutes"])
    return sorted(options, key=priority)


async def build_review(db, user_id, kind, anchor, now=None):
    now = now or datetime.utcnow()
    today = local_day(now)
    start, end = period_window(kind, anchor)
    if start > today:
        raise HTTPException(422, "The selected period has not started")
    lower, upper = midnight_utc(start), min(midnight_utc(end), now)
    previous_start, _ = period_window(kind, start - DAY)
    prior_lower = midnight_utc(previous_start)
    prior_upper = lower if end <= today else min(lower, prior_lower + (upper - lower))
    entries = await entries_between(db, user_id, lower, upper)
    previous = await entries_between(db, user_id, prior_lower, prior_upper)
    prior_total = minutes((a, b) for _, a, b in actual_intervals(previous, prior_lower, prior_upper))
    actual = list(actual_intervals(entries, lower, upper))
    daily = daily_minutes((a, b) for _, a, b in actual)
    grouped = defaultdict(list)
    labels = {}
    for e, a, b in actual:
        key = str(e.goal_id) if e.goal_id else e.category
        grouped[key].append((a, b))
        labels[key] = (e.title, e.category)
    totals = {key: minutes(intervals) for key, intervals in grouped.items()}
    split = sorted([{"key": key, "title": title, "category": cat, "minutes": totals[key]}
                    for key, (title, cat) in labels.items()], key=lambda r: (-r["minutes"], r["key"]))
    plans = [e for e in entries if e.is_plan and lower <= e.start_time < upper]
    goals = await quarter_goals(db, user_id, start, end)
    goal_rows = [{"id": str(g.id), "title": g.title, "year": g.year, "quarter": g.quarter,
                  "status": g.status.value, "target_hours": float(g.target_hours or 0),
                  "period_minutes": totals.get(str(g.id), 0), "archived": g.is_archived}
                 for g in goals]
    reward_rows = await db.execute(select(GoalReward, Goal.title).join(
        Goal, Goal.id == GoalReward.goal_id).where(
        GoalReward.user_id == user_id, Goal.user_id == user_id, GoalReward.created_at >= lower,
        GoalReward.created_at < upper).order_by(GoalReward.created_at, GoalReward.goal_id))
    awards = [{"title": title, "reward": row.reward, "outcome": row.outcome,
               "day": local_day(row.created_at)} for row, title in reward_rows]

    covered = round(sum(daily.values()), 2)
    data = {
        "kind": kind, "start": start, "end": end - DAY, "as_of": min(end - DAY, today),
        "previous_start": previous_start, "previous_end": local_day(max(prior_lower, prior_upper - timedelta(microseconds=1))),
        "partial": end > today, "minutes": covered, "previous_minutes": prior_total,
        "overlap_minutes": overlap_minutes(actual, covered),
        "days": len(daily), "entries": len(actual),
        "goal_minutes": minutes((a, b) for e, a, b in actual if e.goal_id),
        "life_minutes": minutes((a, b) for e, a, b in actual if not e.goal_id),
        "plans": {"pending": sum(e.state == "planned" for e in plans), "completed": sum(e.state == "actual" for e in plans),
                  "skipped": sum(e.state == "skipped" for e in plans)},
        "trend": trend(kind, start, end, daily), "distribution": split,
        "goals": goal_rows, "rewards": awards,
    }
    completed = await db.execute(
        select(Task.id, Task.title, Task.completed_at, Goal.title, Deliverable.kind)
        .join(Deliverable, Deliverable.task_id == Task.id)
        .join(Goal, Goal.id == Task.goal_id)
        .where(Task.user_id == user_id, Goal.user_id == user_id, Task.status == TaskStatus.DONE,
               Task.completed_at >= lower, Task.completed_at < upper)
        .order_by(Task.completed_at, Task.id)
    )
    outcomes = [{"id": str(task_id), "title": title, "day": local_day(stamp),
                 "goal_title": goal_title, "kind": scope}
                for task_id, title, stamp, goal_title, scope in completed]
    if outcomes:
        # Empty historical reports keep their existing archive fingerprints.
        data["deliverables"] = outcomes
    knowledge = await period_knowledge(db, user_id, lower, upper, now)
    if knowledge is not None:
        # Preserve historical fingerprints when no knowledge facts fall in this period.
        data["knowledge"] = knowledge
    # Include the actual inputs to each suggestion in the snapshot. Clients can
    # render both languages from the same immutable, explainable facts.
    steps = []
    if not actual:
        steps.append({"kind": "first_entry"})
    if data["plans"]["pending"]:
        steps.append({"kind": "confirm_plan", "count": data["plans"]["pending"]})
    if actual:
        cutoff_day = min(end - DAY, today)
        active = [g for g in goal_rows if not g["archived"] and g["status"] in ("not_started", "in_progress")
                  and (g["year"], g["quarter"]) == (cutoff_day.year, (cutoff_day.month - 1) // 3 + 1)
                  and g["target_hours"] and g["period_minutes"] == 0]
        if active:
            steps.append({"kind": "small_session", "title": active[0]["title"]})
        if split:
            steps.append({"kind": "repeat_or_adjust", "title": split[0]["title"], "category": split[0]["category"],
                          "minutes": split[0]["minutes"]})
    data["steps"] = steps[:3]
    start_minute = await availability_start(db, user_id)
    if start_minute:
        inside = daily_minutes(((a, b) for _, a, b in actual), start_minute)
        data["availability"] = {"start_minute": start_minute, "recorded_minutes": round(sum(inside.values()), 2)}
    payload = jsonable_encoder(data)
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload["fingerprint"] = hashlib.sha256(serialized.encode()).hexdigest()
    if start_minute:
        # Like evaluated_at, the passing of time alone does not create a new archive version.
        elapsed = daily_minutes([(lower, upper)], start_minute)
        payload["availability"]["elapsed_minutes"] = round(sum(elapsed.values()), 2)
    payload["evaluated_at"] = now.replace(tzinfo=timezone.utc).isoformat()
    return payload
