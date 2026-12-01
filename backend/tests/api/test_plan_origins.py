import asyncio
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db, make_database_engine
from app.main import app
from app.models.goal import Goal, GoalType
from app.models.time_log import PlanOrigin, TimeLog, TimeLogStatus, TimeLogType
from app.models.user import User


@pytest.fixture
def goal(db_session, test_user):
    row = Goal(user_id=test_user.id, title="Reading", goal_type=GoalType.QUARTERLY, year=2025, quarter=1)
    db_session.add(row)
    return row


@pytest.mark.asyncio
async def test_plan_and_actual_are_retained_across_receipt_retries_and_corrections(authenticated_client, db_session, goal):
    await db_session.commit()
    client = authenticated_client
    messages = "/api/v1/conversation/messages"
    plan = (await client.post(messages, json={
        "client_message_id": str(uuid4()), "text": "计划 2025-02-04 12:00–12:45 阅读",
    })).json()
    log_id = plan["reply"]["context_source_id"]
    path = "/api/v1/timelogs/" + log_id
    planned = (await client.get(path)).json()
    original = ("2025-02-04T04:00:00", "2025-02-04T04:45:00")
    assert (planned["original_start_time"], planned["original_end_time"]) == original

    confirm = dict(client_message_id=str(uuid4()), reply_to_id=plan["id"], text="计划已完成，实际12:00–12:35")
    reply = (await client.post(messages, json=confirm)).json()
    assert reply["reply"]["status"] == "saved" and reply["reply"]["context_source_id"] == log_id
    assert (await client.post(messages, json=confirm)).json() == reply
    assert (await client.patch(path + "/status", json={"status": "completed"})).json()["duration_minutes"] == 35
    rows = (await client.get("/api/v1/timelogs")).json()
    assert len(rows) == 1 and (rows[0]["original_start_time"], rows[0]["original_end_time"]) == original
    day = (await client.get("/api/v1/journal/day?day=2025-02-04")).json()
    entry, = day["entries"]
    assert entry["id"] == log_id and entry["state"] == "actual"
    assert entry["original_end_time"] == original[1] and entry["end_time"] == "2025-02-04T04:35:00"
    review = (await client.get("/api/v1/journal/review?kind=week&anchor=2025-02-04")).json()["report"]
    assert day["actual_minutes"] == review["minutes"] == 35
    assert review["entries"] == review["plans"]["completed"] == 1

    shorter = (await client.put(path, json={"end_time": "2025-02-04T04:30:00Z"})).json()
    assert shorter["duration_minutes"] == 30 and shorter["original_end_time"] == original[1]
    assert await db_session.scalar(select(func.count()).select_from(PlanOrigin)) == 1


@pytest.mark.asyncio
async def test_old_pending_reschedule_keeps_old_slot_and_old_actuals_stay_unknown(authenticated_client, db_session, test_user, goal):
    await db_session.flush()
    rows = [
        TimeLog(user_id=test_user.id, goal_id=goal.id, log_type=TimeLogType.PLANNED, status=status,
                start_time=datetime(2025, 2, 4, 4), end_time=datetime(2025, 2, 4, 4, 45), duration_minutes=45)
        for status in (TimeLogStatus.PENDING, TimeLogStatus.COMPLETED)
    ]
    db_session.add_all(rows)
    await db_session.commit()
    pending, completed = ["/api/v1/timelogs/" + str(row.id) for row in rows]
    client = authenticated_client
    assert (await client.get(completed)).json()["original_start_time"] is None
    move = {"start_time": "2025-02-05T01:00:00Z", "end_time": "2025-02-05T02:00:00Z"}
    moved = (await client.put(pending, json=move)).json()
    assert moved["start_time"] == "2025-02-05T01:00:00" and moved["original_start_time"] == "2025-02-04T04:00:00"
    assert moved["original_end_time"] == "2025-02-04T04:45:00"
    again = (await client.put(pending, json=move)).json()
    assert (again["original_start_time"], again["original_end_time"]) == (moved["original_start_time"], moved["original_end_time"])

    for state in ("pending", "completed", "completed"):
        updated = (await client.patch(completed + "/status", json={"status": state})).json()
        assert updated["original_start_time"] is None and updated["original_end_time"] is None
    removed = await client.delete(pending)
    assert removed.status_code == 204 and await db_session.get(PlanOrigin, rows[0].id) is None


@pytest.mark.asyncio
async def test_concurrent_first_edits_capture_one_legacy_original(async_engine, db_session, test_user, auth_headers, goal):
    await db_session.flush()
    row = TimeLog(user_id=test_user.id, goal_id=goal.id, log_type=TimeLogType.PLANNED, status=TimeLogStatus.PENDING,
                  start_time=datetime(2025, 2, 4, 4), end_time=datetime(2025, 2, 4, 4, 45), duration_minutes=45)
    db_session.add(row)
    await db_session.commit()
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)

    async def connection():
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = connection
    path = "/api/v1/timelogs/" + str(row.id)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=auth_headers) as client:
            edits = await asyncio.gather(
                client.put(path, json={"end_time": "2025-02-04T04:35:00Z"}),
                client.patch(path + "/status", json={"status": "completed"}),
            )
            assert all(response.status_code == 200 for response in edits)
            actual = (await client.get(path)).json()
            assert actual["duration_minutes"] == 35 and actual["original_end_time"] == "2025-02-04T04:45:00"
            assert actual["status"] == "completed"
    finally:
        app.dependency_overrides.pop(get_db)
    assert await db_session.scalar(select(func.count()).select_from(PlanOrigin)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unversioned", [False, True])
async def test_additive_upgrade_preserves_existing_plans(tmp_path, monkeypatch, unversioned):
    backend = Path(__file__).resolve().parents[2]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    url = f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}"
    monkeypatch.setattr(settings, "DATABASE_URL", url)
    await asyncio.to_thread(command.upgrade, config, "007_conversation")
    engine = make_database_engine(url)
    user_id, goal_id, log_id = uuid4(), uuid4(), uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(User.__table__.insert().values(id=user_id, username="qa", email="qa@example.test", hashed_password="fixture"))
            await conn.execute(Goal.__table__.insert().values(id=goal_id, user_id=user_id, title="Read", year=2025,
                                                              quarter=1, goal_type=GoalType.QUARTERLY))
            await conn.execute(TimeLog.__table__.insert().values(
                id=log_id, user_id=user_id, goal_id=goal_id, log_type=TimeLogType.PLANNED, status=TimeLogStatus.COMPLETED,
                start_time=datetime(2025, 2, 4, 4), end_time=datetime(2025, 2, 4, 4, 35), duration_minutes=35))
            before = (await conn.execute(select(TimeLog.__table__))).one()
            if unversioned:
                await conn.execute(text("DROP TABLE alembic_version"))
                await conn.run_sync(Base.metadata.create_all)
        if not unversioned:
            await asyncio.to_thread(command.upgrade, config, "008_plan_origin")
        async with engine.connect() as conn:
            assert (await conn.execute(select(TimeLog.__table__))).one() == before
            assert await conn.scalar(select(func.count()).select_from(PlanOrigin)) == 0
            assert await conn.run_sync(lambda c: inspect(c).has_table("time_log_plan_origins"))
    finally:
        await engine.dispose()
