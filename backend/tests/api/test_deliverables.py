from datetime import datetime, timedelta
from uuid import uuid4
import pytest
from sqlalchemy import select
from app.models.goal import Goal, GoalType
from app.models.task import Task
from app.models.time_log import TimeLog, TimeLogType, TimeLogStatus
from app.models.user import User
from app.services import deliverables as service

URL = "/api/v1/deliverables"


@pytest.fixture
async def quarter(db_session, test_user):
    goal = Goal(user_id=test_user.id, title="Education", year=2026, quarter=4, goal_type=GoalType.QUARTERLY)
    db_session.add(goal)
    await db_session.commit()
    return goal


def new(goal, **changes):
    return dict({"request_id": str(uuid4()), "goal_id": str(goal.id), "kind": "week",
                 "period_start": "2026-12-01", "title": "Draft", "acceptance": "Draft sent"}, **changes)


async def create(client, body):
    response = await client.post(URL, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def patch(client, record, **fields):
    return await client.patch(f"{URL}/{record['id']}", json={"request_id": str(uuid4()), "version": record["version"], **fields})


async def test_week_month_history_and_retries(authenticated_client, quarter):
    c = authenticated_client
    month = await create(c, new(quarter, kind="month", title="Paper", due_at="2026-12-18T17:00:00+08:00"))
    assert month["due_date"] == "2026-12-18"
    body = new(quarter, parent_id=month["id"], due_date="2026-12-04")
    week = await create(c, body)
    assert week["parent_title"] == "Paper" and week["period_start"] == "2026-11-30"
    assert (await create(c, body))["id"] == week["id"]
    assert (await c.post(URL, json={**body, "title": "Unrelated"})).status_code == 409
    for kind, date in (("week", "2026-11-30"), ("month", "2026-12-10")):
        results = (await c.get(URL, params={"kind": kind, "date": date})).json()
        assert [r["id"] for r in results["items"]].count(week["id"]) == 1
    updated = (await patch(c, week, progress_note="Written, not sent")).json()
    assert updated["status"] == "in_progress" and updated["version"] == 2
    assert (await patch(c, week, next_step="Stale write")).status_code == 409
    moved = (await patch(c, updated, period_start="2026-12-08")).json()
    assert moved["period_start"] == "2026-12-07" and moved["due_date"] == "2026-12-04"
    rescheduled = (await patch(c, moved, due_at="2026-12-08T17:00:00+08:00")).json()
    assert rescheduled["history"][-1]["changes"]["due_date"] == {"before": "2026-12-04", "after": "2026-12-08"}
    done = (await patch(c, rescheduled, status="done")).json()
    assert done["completed_at"] and done["next_followup_at"] is None
    assert (await c.get(f"{URL}/{month['id']}")).json()["children"][0]["status"] == "done"
    assert (await c.get(f"{URL}/{month['id']}")).json()["status"] == "todo"


async def test_auth_ownership_links_and_legacy(client, authenticated_client, db_session, test_user, quarter):
    c = authenticated_client
    owner = User(email="other@example.org", username="other", hashed_password="x")
    db_session.add(owner)
    await db_session.flush()
    foreign = Goal(user_id=owner.id, title="Other", year=2026, quarter=4, goal_type=GoalType.QUARTERLY)
    legacy = Task(user_id=test_user.id, title="From an older version", goal_id=quarter.id)
    db_session.add_all([foreign, legacy])
    await db_session.commit()
    assert (await c.post(URL, json=new(foreign))).status_code == 404
    assert (await c.get(f"{URL}/{legacy.id}")).status_code == 404
    assert (await c.get(URL, params={"kind": "week", "date": "2026-11-30"})).json()["items"] == []
    assert (await c.post(URL, json=new(quarter, period_start="2027-02-01"))).status_code == 422
    record = await create(c, new(quarter))
    assert (await patch(c, record, parent_id=record["id"])).status_code == 422
    from app.core.security import create_access_token
    other_headers = {"Authorization": f"Bearer {create_access_token(data={'sub': str(owner.id)})}"}
    assert (await client.get(f"{URL}/{record['id']}", headers=other_headers)).status_code == 404
    forged = {"goal_id": str(foreign.id), "task_id": record["id"], "start_time": "2026-12-01T08:00:00+08:00",
              "end_time": "2026-12-01T09:00:00+08:00"}
    assert (await client.post("/api/v1/timelogs", json=forged, headers=other_headers)).status_code == 422


async def test_followup_daily_dedup_quiet_pause_and_retry(authenticated_client, quarter, monkeypatch):
    c = authenticated_client
    clock = [datetime(2026, 12, 1, 3)]  # 11:00 Beijing
    monkeypatch.setattr(service, "utc_now", lambda: clock[0])
    a = await create(c, new(quarter, due_date="2026-12-02"))
    b = await create(c, new(quarter, due_date="2026-12-02", title="Other"))
    due = (await c.get(f"{URL}/followups/due")).json()
    assert len(due) == 1
    first = due[0]
    sent = (await patch(c, first, followup_state="sent")).json()
    assert sent["followup_state"] == "sent"
    assert (await c.get(f"{URL}/followups/due")).json() == []
    # An explicitly confirmed delivery failure may release this dispatch.
    if_pending = (await patch(c, sent, followup_state="pending")).json()
    assert if_pending["followup_state"] == "pending"
    assert (await c.get(f"{URL}/followups/due")).json()[0]["id"] == first["id"]
    explicit = await create(c, new(quarter, next_followup_at="2026-12-01T10:00:00+08:00"))
    paused = (await patch(c, explicit, followup_paused=True)).json()
    assert paused["followup_state"] == "paused"
    assert (await patch(c, paused, followup_state="sent")).status_code == 409
    clock[0] = datetime(2026, 12, 1, 20)
    assert (await c.get(f"{URL}/followups/due")).json() == []


async def test_habits_linked_plan_and_preserved_time(authenticated_client, db_session, quarter, test_user, monkeypatch):
    c = authenticated_client
    now = datetime(2026, 12, 3, 6)
    monkeypatch.setattr(service, "utc_now", lambda: now)
    assert (await c.put(f"{URL}/habits/{quarter.id}", json={"unit": "sessions", "frequency": 3})).status_code == 200
    events = [TimeLog(user_id=test_user.id, goal_id=quarter.id,
                      start_time=now-timedelta(hours=4-i), end_time=now-timedelta(hours=3-i),
                      log_type=t, status=s, is_running=False) for i,(t,s) in enumerate([
                          (TimeLogType.MANUAL, None), (TimeLogType.PLANNED, TimeLogStatus.COMPLETED),
                          (TimeLogType.PLANNED, TimeLogStatus.PENDING)])]
    db_session.add_all(events)
    await db_session.commit()
    plan = events[-1]
    target = await create(c, new(quarter, plan_id=str(plan.id), next_followup_at="2026-12-03T08:00:00+08:00"))
    assert (await c.get(f"{URL}/followups/due")).json() == []
    assert (await c.get(f"{URL}/for-plan/{plan.id}")).json()[0]["id"] == target["id"]
    claimed = await patch(c, target, confirm_plan_id=str(plan.id), followup_state="sent")
    assert claimed.status_code == 200, claimed.text
    assert (await c.get(f"{URL}/for-plan/{plan.id}")).json() == []
    page = (await c.get(URL,params={"kind":"week","date":"2026-12-03"})).json()
    assert page["habits"][0]["actual"] == 2 and page["habits"][0]["frequency"] == 3
    assert (await db_session.get(TimeLog, plan.id)).status == TimeLogStatus.PENDING
    assert len((await db_session.scalars(select(TimeLog))).all()) == 3


async def test_quarter_and_overdue_view(authenticated_client, quarter, monkeypatch):
    c = authenticated_client
    monkeypatch.setattr(service, "utc_now", lambda: datetime(2026, 12, 15, 1))
    old = await create(c, new(quarter, due_date="2026-12-04"))
    nextweek = await create(c, new(quarter, period_start="2026-12-23", due_date="2026-12-23"))
    quarterly = await c.get(f"{URL}/quarter/{quarter.id}")
    assert [r["id"] for r in quarterly.json()] == [old["id"], nextweek["id"]]
    current_week = (await c.get(URL, params={"kind":"week","date":"2026-12-15"})).json()
    assert [r["id"] for r in current_week["items"]] == [old["id"]]


async def test_concurrent_creation_and_updates(authenticated_client, auth_headers, quarter, async_engine):
    """Use a separate production-style session per request so stale edits really race."""
    import asyncio
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.db.session import get_db
    from app.main import app
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)

    async def independent_session():
        async with sessions() as session:
            yield session

    old_override = app.dependency_overrides[get_db]
    app.dependency_overrides[get_db] = independent_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=auth_headers) as c:
            body = new(quarter)
            first, second = await asyncio.gather(create(c, body), create(c, body))
            assert first["id"] == second["id"]
            edits = await asyncio.gather(patch(c, first, next_step="Review"), patch(c, first, next_step="Send"))
            assert sorted(edit.status_code for edit in edits) == [200, 409]
            saved = (await c.get(f"{URL}/{first['id']}")).json()
            assert saved["version"] == 2 and len(saved["history"]) == 2
    finally:
        app.dependency_overrides[get_db] = old_override


async def test_free_slot_and_rescheduled_contact(authenticated_client, db_session, quarter, test_user, monkeypatch):
    c = authenticated_client
    monkeypatch.setattr(service, "utc_now", lambda: datetime(2026,12,1,1))
    db_session.add(TimeLog(user_id=test_user.id, goal_id=quarter.id, log_type=TimeLogType.PLANNED,
                           status=TimeLogStatus.PENDING,start_time=datetime(2026,12,2,1),
                           end_time=datetime(2026,12,2,3), is_running=False))
    await db_session.commit()
    record = await create(c, new(quarter, due_date="2026-12-03"))
    assert record["next_followup_at"].startswith("2026-12-02T03:00")
    scheduled = (await patch(c, record, followup_state="scheduled")).json()
    explicit = (await patch(c, scheduled,next_followup_at="2026-12-02T12:00:00+08:00")).json()
    assert explicit["followup_state"] == "pending"
    moved = (await patch(c, explicit, due_date="2026-12-05")).json()
    assert moved["next_followup_at"].startswith("2026-12-04T01:00")


async def test_explicit_quarter_transfer(authenticated_client, db_session, test_user, quarter):
    q1 = Goal(user_id=test_user.id,title="Next quarter",year=2027,quarter=1,goal_type=GoalType.QUARTERLY)
    db_session.add(q1)
    await db_session.commit()
    item = await create(authenticated_client, new(quarter))
    assert (await patch(authenticated_client,item,goal_id=str(q1.id))).status_code == 422
    future = (await patch(authenticated_client,item,period_start="2027-02-01")).json()
    assert future["goal_id"] == str(quarter.id)
    changed = await patch(authenticated_client,future,goal_id=str(q1.id))
    assert changed.status_code == 200 and changed.json()["goal_id"] == str(q1.id)
