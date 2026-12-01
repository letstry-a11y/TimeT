import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command as migrations
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.security import create_access_token
from app.core.config import settings
from app.db.session import make_database_engine
from app.models.goal import Goal, GoalType
from app.models.journal import DailyActivity, ReviewSnapshot
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.time_log import TimeLog, TimeLogStatus, TimeLogType
from app.models.user import User
from app.schemas.knowledge import KnowledgeWrite
from app.services import knowledge
from app.services.reviews import build_review

pytestmark = pytest.mark.asyncio
NODES = "/api/v1/knowledge/nodes"


async def put(client, node_id, fields, code=200):
    response = await client.put(f"{NODES}/{node_id}", json=fields)
    assert response.status_code == code, response.text
    return response.json()


async def listing(client, **params):
    response = await client.get(NODES, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def seed_sources(db, user_id):
    goal = Goal(user_id=user_id, title="Reading", year=2024, quarter=2, accumulated_hours=5)
    db.add(goal)
    await db.flush()
    start = datetime(2024, 4, 1, 16, 20)
    logs = []
    for kind, status, end, running in [
        (TimeLogType.MANUAL, None, start + timedelta(hours=1), False),
        (TimeLogType.PLANNED, TimeLogStatus.COMPLETED, start + timedelta(hours=3), False),
        (TimeLogType.PLANNED, TimeLogStatus.PENDING, start + timedelta(hours=3), False),
        (TimeLogType.PLANNED, TimeLogStatus.NOT_COMPLETED, start + timedelta(hours=3), False),
        (TimeLogType.CLOCK_IN, None, None, True),
        (TimeLogType.CLOCK_IN, None, start + timedelta(minutes=15), False),
    ]:
        logs.append(TimeLog(user_id=user_id, goal_id=goal.id, log_type=kind, status=status, start_time=start,
                            end_time=end, is_running=running, note="Original text"))
    activity = DailyActivity(user_id=user_id, category="daily", note="Walking reflection", start_time=start,
                             end_time=start + timedelta(minutes=15))
    db.add_all([*logs, activity])
    await db.commit()
    return goal.id, [row.id for row in logs], activity.id


async def test_tree_inbox_search_pagination_and_archive(authenticated_client):
    c = authenticated_client
    topic, nested, book, insight, loose = [str(uuid4()) for _ in range(5)]
    await put(c, topic, {"kind": "topic", "title": "  阅读与工作  "})
    await put(c, nested, {"kind": "topic", "title": "设计", "parent_id": topic})
    created = await put(c, book, {"kind": "book", "title": "Thinking", "author": "Alice",
                                  "parent_id": nested, "body": "example 100%_"})
    assert created["book_status"] == "to_read" and created["source_count"] == 0
    assert created["created_at"].endswith("Z")
    await put(c, insight, {"kind": "insight", "title": "由读书想到的", "parent_id": book})
    await put(c, loose, {"kind": "insight", "title": "未整理的想法"})
    assert [row["id"] for row in await listing(c, inbox="true")] == [loose]
    assert {row["id"] for row in await listing(c, roots_only="true")} == {topic, loose}
    assert [row["id"] for row in await listing(c, parent_id=nested, kind="book")] == [book]
    for search in ("alice", "%_", "thinking"):
        assert [row["id"] for row in await listing(c, q=search)] == [book]
    assert (await listing(c, q="想到"))[0]["id"] == insight
    full = (await listing(c, q="%_"))[0]
    compact = (await listing(c, q="%_", view="summary"))[0]
    assert compact == {k: v for k, v in full.items() if k != "body"}
    rows = await listing(c)
    assert rows == await listing(c, limit=2) + await listing(c, skip=2)
    assert (await c.get(NODES, params={"limit": 101})).status_code == 422
    assert (await c.get(NODES, params={"source_type": "timelog"})).status_code == 422
    await put(c, topic, {"expected_version": 1, "parent_id": nested}, 409)
    await put(c, nested, {"expected_version": 1, "parent_id": nested}, 422)
    await put(c, nested, {"expected_version": 1, "parent_id": book}, 422)
    await put(c, uuid4(), {"kind": "book", "title": "Wrong parent", "parent_id": insight}, 422)
    await put(c, topic, {"expected_version": 1, "archived": True}, 409)
    await put(c, insight, {"expected_version": 1, "archived": True})
    await put(c, book, {"expected_version": 1, "archived": True})
    assert {r["id"] for r in await listing(c, archived="archived")} == {book, insight}
    assert len(await listing(c, archived="all")) == 5
    await put(c, insight, {"expected_version": 2, "archived": False}, 409)
    await put(c, uuid4(), {"kind": "insight", "title": "Child", "parent_id": book}, 409)
    await put(c, book, {"expected_version": 2, "title": "Blocked"}, 409)
    moved = await put(c, insight, {"expected_version": 2, "archived": False, "parent_id": None})
    assert moved["id"] == insight and moved["version"] == 3
    assert {r["id"] for r in await listing(c, inbox="true")} == {loose, insight}


async def test_idempotent_creation_versioned_edits_and_input_validation(authenticated_client):
    c, node = authenticated_client, str(uuid4())
    create = {"kind": "book", "title": "The Art of Learning"}
    before = await put(c, node, create)
    assert await put(c, node, {**create, "book_status": "to_read", "body": ""}) == before
    changed = await put(c, node, {"version": 1, "book_status": "reading", "body": "第 1 章"})
    assert changed["version"] == 2
    assert [r["id"] for r in await listing(c, book_status="reading", q="learning", kind="book")] == [node]
    assert await listing(c, book_status="finished") == []
    assert await listing(c, book_status="reading", kind="topic") == []
    assert await put(c, node, {"expected_version": 1, "body": "第 1 章", "book_status": "reading"}) == changed
    assert await put(c, node, create) == changed
    assert await put(c, node, {"version": 2, "title": create["title"]}) == changed
    await put(c, node, {"expected_version": 1, "title": "Conflicting draft"}, 409)
    await put(c, node, {"kind": "book", "title": "Different initial request"}, 409)
    await put(c, node, {"version": 2, "book_status": None}, 422)
    await put(c, node, {"version": 2, "kind": "topic"}, 422)
    await put(c, node, {"expected_version": 2, "title": None}, 422)
    await put(c, uuid4(), {"kind": "insight", "title": "Idea", "author": "Incorrect"}, 422)
    await put(c, uuid4(), {"kind": "topic", "title": "  "}, 422)
    await put(c, uuid4(), {"kind": "insight", "title": "test", "source_type": "activity"}, 422)
    await put(c, uuid4(), {"version": 1, "title": "No such node"}, 404)
    assert (await c.get(f"{NODES}/{node}")).json() == changed


async def test_multiple_sources_and_insights_preserve_the_originals(authenticated_client, db_session, test_user):
    c, db = authenticated_client, db_session
    goal, logs, activity = await seed_sources(db, test_user.id)
    book, a_note, b_note = [str(uuid4()) for _ in range(3)]
    create = {"kind": "book", "title": "Deep Work", "source_type": "timelog", "source_id": str(logs[0])}
    first = await put(c, book, create)
    assert first["source_id"] == str(logs[0]) and first["book_status"] == "to_read"
    for typ, source, expected_count in [("timelog", logs[1], 2), ("activity", activity, 3), ("timelog", logs[5], 4)]:
        url = f"{NODES}/{book}/sources/{typ}/{source}"
        response = await c.put(url)
        assert response.status_code == 200, response.text
        assert response.json()["source_count"] == expected_count
        assert (await c.put(url)).json() == response.json()
    for node, title in [(a_note, "Inferences"), (b_note, "Questions for next time")]:
        await put(c, node, {"kind": "insight", "title": title, "parent_id": book,
                            "source_type": "timelog", "source_id": str(logs[0])})
    backlinks = await listing(c, source_type="timelog", source_id=str(logs[0]))
    assert {r["id"] for r in backlinks} == {book, a_note, b_note}
    assert [r["id"] for r in await listing(c, source_type="activity", source_id=str(activity))] == [book]
    sources = (await c.get(f"{NODES}/{book}/sources")).json()
    assert len(sources) == 4
    assert sources[0] == {"source_type": "timelog", "source_id": str(logs[0]), "available": True,
                          "day": "2024-04-02", "start_time": "2024-04-01T16:20:00Z",
                          "end_time": "2024-04-01T17:20:00Z", "note": "Original text",
                          "goal_id": str(goal), "goal_title": "Reading", "year": 2024, "quarter": 2}
    assert (await c.get(f"{NODES}/{book}/sources", params={"skip": 1, "limit": 1})).json() == sources[1:2]
    for source in logs[2:5]:
        assert (await c.put(f"{NODES}/{book}/sources/timelog/{source}")).status_code == 409
        await put(c, uuid4(), {"kind": "insight", "title": "Unconfirmed", "source_type": "timelog",
                               "source_id": str(source)}, 409)
    assert (await db.get(Goal, goal)).accumulated_hours == 5
    assert await db.scalar(select(func.count()).select_from(TimeLog)) == 6
    assert await db.scalar(select(func.count()).select_from(DailyActivity)) == 1
    assert await db.scalar(select(func.count()).select_from(KnowledgeNode)) == 3
    assert (await db.get(TimeLog, logs[0])).note == "Original text"
    await db.delete(await db.get(DailyActivity, activity))
    planned = await db.get(TimeLog, logs[1])
    planned.status = TimeLogStatus.NOT_COMPLETED
    await db.commit()
    after = (await c.get(f"{NODES}/{book}/sources")).json()
    assert [row["available"] for row in after] == [True, False, False, True]
    assert all(row["day"] is None and row["note"] is None for row in after if not row["available"])
    assert (await c.get(f"{NODES}/{book}")).json()["book_status"] == "to_read"


async def test_owner_isolation(authenticated_client, db_session, test_user):
    c, db = authenticated_client, db_session
    personal_node, topic = str(uuid4()), str(uuid4())
    await put(c, personal_node, {"kind": "topic", "title": "Private"})
    other = User(username="someone", email="someone@example.test", hashed_password="unused", is_active=True)
    db.add(other)
    await db.commit()
    other_id = other.id
    _, their_logs, their_activity = await seed_sources(db, other_id)
    await knowledge.put_node(db, other_id, UUID(topic), KnowledgeWrite(kind="topic", title="Another person's topic"))
    await db.commit()
    assert (await c.get(f"{NODES}/{topic}")).status_code == 404
    assert (await c.get(f"{NODES}/{topic}/sources")).status_code == 404
    await put(c, topic, {"kind": "topic", "title": "Reused id"}, 404)
    await put(c, personal_node, {"version": 1, "parent_id": topic}, 404)
    for typ, foreign in [("activity", their_activity), ("timelog", their_logs[0])]:
        assert (await c.put(f"{NODES}/{personal_node}/sources/{typ}/{foreign}")).status_code == 404
        assert await listing(c, source_type=typ, source_id=str(foreign)) == []
    header = {"Authorization": f"Bearer {create_access_token(data={'sub': str(other_id)})}"}
    assert (await c.get(f"{NODES}/{personal_node}", headers=header)).status_code == 404
    assert [row["id"] for row in (await c.get(NODES, headers=header)).json()] == [topic]
    assert (await c.get(NODES, headers={"Authorization": ""})).status_code == 401


async def test_composed_write_rolls_back_with_the_callers_transaction(db_session, test_user):
    db, owner, node_id = db_session, test_user.id, uuid4()
    await knowledge.put_node(db, owner, node_id, KnowledgeWrite(kind="insight", title="Draft"))
    with pytest.raises(HTTPException):
        await knowledge.add_source(db, owner, node_id, "activity", uuid4())
    await db.rollback()
    assert await db.get(KnowledgeNode, node_id) is None
    assert await db.scalar(select(func.count()).select_from(KnowledgeSource)) == 0


async def test_concurrent_moves_cannot_create_a_cycle(async_engine, test_user):
    owner = test_user.id
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)
    x, y = uuid4(), uuid4()
    async with sessions.begin() as db:
        for node in (x, y):
            await knowledge.put_node(db, owner, node, KnowledgeWrite(kind="topic", title=str(node)))

    async def move(node, parent):
        try:
            async with sessions.begin() as session:
                await knowledge.put_node(session, owner, node, KnowledgeWrite(expected_version=1, parent_id=parent))
            return 200
        except HTTPException as exc:
            return exc.status_code

    assert sorted(await asyncio.gather(move(x, y), move(y, x))) == [200, 409]
    async with sessions() as db:
        rows = await knowledge.list_nodes(db, owner)
        assert sum(row.parent_id is not None for row in rows) == 1


async def test_same_concurrent_creates_and_citations_have_one_effect(async_engine, db_session, test_user):
    owner, node_id = test_user.id, uuid4()
    _, logs, activity = await seed_sources(db_session, owner)
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)

    async def create():
        async with sessions.begin() as db:
            return await knowledge.put_node(db, owner, node_id, KnowledgeWrite(
                kind="book", title="One book", source_type="timelog", source_id=logs[0]))

    async def cite(source_type, source_id):
        async with sessions.begin() as db:
            return await knowledge.add_source(db, owner, node_id, source_type, source_id)

    first, second = await asyncio.gather(create(), create())
    assert first == second and first.version == 1
    await asyncio.gather(cite("activity", activity), cite("activity", activity), cite("timelog", logs[1]))
    node = await knowledge.get_node(db_session, owner, node_id)
    assert node.version == 3 and node.source_count == 3 and node.source_id == logs[0]
    assert len(await knowledge.list_sources(db_session, owner, node_id)) == 3


@pytest.mark.parametrize("startup_created_tables", [False, True])
async def test_migration_preserves_version_005_data(tmp_path, monkeypatch, startup_created_tables):
    backend = Path(__file__).resolve().parents[2]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    url = f"sqlite+aiosqlite:///{tmp_path / 'prior.db'}"
    monkeypatch.setattr(settings, "DATABASE_URL", url)
    await asyncio.to_thread(migrations.upgrade, config, "005_deliverables")
    engine = make_database_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    node_id = uuid4()
    try:
        async with sessions() as db:
            old_user = User(username="legacy", email="legacy@example.test", hashed_password="unused")
            db.add(old_user)
            await db.flush()
            owner = old_user.id
            _, logs, _ = await seed_sources(db, owner)
        tables = ("users", "goals", "time_logs", "daily_activities")

        def records(connection):
            return [connection.execute(text(f"SELECT * FROM {name} ORDER BY id")).all() for name in tables]

        async with engine.begin() as conn:
            original = await conn.run_sync(records)
            if startup_created_tables:
                await conn.run_sync(KnowledgeNode.__table__.create)
                await conn.run_sync(KnowledgeSource.__table__.create)
        if startup_created_tables:
            async with sessions.begin() as db:
                await knowledge.put_node(db, owner, node_id, KnowledgeWrite(kind="book", title="Persist this node"))
        await asyncio.to_thread(migrations.upgrade, config, "006_knowledge")
        async with engine.begin() as conn:
            assert await conn.run_sync(records) == original
            for table in (KnowledgeNode.__table__, KnowledgeSource.__table__):
                def verify(connection):
                    inspector = inspect(connection)
                    assert {c["name"] for c in inspector.get_columns(table.name)} == set(table.columns.keys())
                    assert {i["name"] for i in inspector.get_indexes(table.name)} == {i.name for i in table.indexes}
                    assert set(inspector.get_pk_constraint(table.name)["constrained_columns"]) == set(table.primary_key.columns.keys())
                await conn.run_sync(verify)
        async with sessions.begin() as db:
            node = await knowledge.put_node(db, owner, node_id, KnowledgeWrite(kind="book", title="Persist this node"))
            assert node.version == 1
            await knowledge.add_source(db, owner, node_id, "timelog", logs[0])
        await asyncio.to_thread(migrations.downgrade, config, "005_deliverables")
        async with engine.begin() as conn:
            assert await conn.run_sync(records) == original
            assert not await conn.run_sync(lambda sync: inspect(sync).has_table("knowledge_nodes"))
    finally:
        await engine.dispose()


async def test_review_separates_knowledge_and_source_dates_and_preserves_archives(
        authenticated_client, db_session, test_user):
    c, db, owner = authenticated_client, db_session, test_user.id
    _, logs, activity = await seed_sources(db, owner)
    endpoint = "/api/v1/journal"
    params = {"kind": "week", "anchor": "2024-04-02"}
    original = (await c.get(endpoint + "/review", params=params)).json()["report"]
    assert "knowledge" not in original
    original_archive = (await c.post(endpoint + "/archives", json={
        **params, "base_version": 0, "fingerprint": original["fingerprint"], "evaluated_at": original["evaluated_at"],
    })).json()
    registration = datetime(2024, 4, 7, 16)  # Monday April 8 in Beijing
    book, idea = uuid4(), uuid4()
    await knowledge.put_node(db, owner, book, KnowledgeWrite(kind="book", title="Thinking", source_type="timelog", source_id=logs[0]))
    await knowledge.add_source(db, owner, book, "activity", activity)
    await knowledge.add_source(db, owner, book, "timelog", logs[1])
    await knowledge.put_node(db, owner, idea, KnowledgeWrite(kind="insight", title="Reflection", parent_id=book,
                                                             source_type="timelog", source_id=logs[0]))
    await db.execute(update(KnowledgeNode).values(created_at=registration))
    await db.execute(update(KnowledgeSource).values(created_at=registration))
    await db.commit()
    after = (await c.get(endpoint + "/review", params=params)).json()["report"]
    assert after["knowledge"] == {"books": 0, "insights": 0, "linked_sources": 3, "items": [], "item_limit": 20}
    assert after["minutes"] == original["minutes"] and after["entries"] == original["entries"]
    assert after["fingerprint"] != original["fingerprint"]
    assert (await c.get(endpoint + "/archives/" + original_archive["id"])).json()["report"] == original
    cutoff = await build_review(db, owner, "week", date(2024, 4, 2), registration - timedelta(minutes=1))
    assert "knowledge" not in cutoff
    for kind in ("week", "month", "quarter", "year", "five_year"):
        report = await build_review(db, owner, kind, date(2024, 4, 8), datetime(2025, 12, 31, 10))
        facts = report["knowledge"]
        assert (facts["books"], facts["insights"], facts["linked_sources"]) == (1, 1, 0 if kind == "week" else 3)
        assert {item["id"] for item in facts["items"]} == {str(book), str(idea)}
        assert all(item["registered_day"] == "2024-04-08" for item in facts["items"])
    await db.delete(await db.get(DailyActivity, activity))
    planned = await db.get(TimeLog, logs[1])
    planned.status = TimeLogStatus.NOT_COMPLETED
    await db.commit()
    updated = (await c.get(endpoint + "/review", params=params)).json()["report"]["knowledge"]
    assert updated["linked_sources"] == 1


async def test_review_limits_items_counts_archived_and_excludes_other_users(db_session, test_user):
    db, owner = db_session, test_user.id
    other = User(email="other@example.test", username="other", hashed_password="unused")
    db.add(other)
    await db.flush()
    other_id = other.id
    start = datetime(2024, 4, 8, 1)
    for i in range(23):
        target = other_id if i == 22 else owner
        node_id = uuid4()
        await knowledge.put_node(db, target, node_id, KnowledgeWrite(kind="insight", title=f"Thought {i}", archived=i == 21))
        await db.execute(update(KnowledgeNode).where(KnowledgeNode.id == node_id).values(created_at=start + timedelta(minutes=i)))
    await db.commit()
    report = await build_review(db, owner, "month", date(2024, 4, 10), datetime(2024, 5, 12))
    knowledge_facts = report["knowledge"]
    assert (knowledge_facts["books"], knowledge_facts["insights"], knowledge_facts["linked_sources"]) == (0, 22, 0)
    assert len(knowledge_facts["items"]) == knowledge_facts["item_limit"] == 20
    assert knowledge_facts["items"][0]["title"] == "Thought 21"
    assert knowledge_facts["items"][-1]["title"] == "Thought 2"
    assert all(row["title"] != "Thought 22" for row in knowledge_facts["items"])


async def test_export_markdown_scope_escaping_sources_and_owner_isolation(authenticated_client, db_session, test_user):
    c, db, owner = authenticated_client, db_session, test_user.id
    _, logs, activity = await seed_sources(db, owner)
    root, book, note = [str(uuid4()) for _ in range(3)]
    await put(c, root, {"kind": "topic", "title": "我的知识"})
    await put(c, book, {"kind": "book", "title": "[危险](javascript:alert) <b>",
                         "author": "A [x]!", "book_status": "reading", "parent_id": root})
    await put(c, note, {"kind": "insight", "title": "一次经验", "body": "第一行\n```\n<img src=x>\n第二行", "parent_id": book})
    for typ, source in [("activity", activity), ("timelog", logs[0]), ("timelog", logs[1])]:
        assert (await c.put(f"{NODES}/{note}/sources/{typ}/{source}")).status_code == 200
    other = User(email="export@example.com", username="export", hashed_password="unused")
    db.add(other)
    await db.flush()
    other_id, other_node = other.id, uuid4()
    await knowledge.put_node(db, other_id, other_node, KnowledgeWrite(kind="book", title="Other reader's book"))
    _, foreign_logs, _ = await seed_sources(db, other_id)
    foreign_source = await db.get(TimeLog, foreign_logs[0])
    foreign_source.note = "Other reader's original words"
    # Model a stale imported relationship. A private attachment must never leak even if persisted incorrectly.
    db.add(KnowledgeSource(node_id=UUID(note), source_type="timelog", source_id=foreign_logs[0]))
    owned_note = await db.get(KnowledgeNode, UUID(note))
    owned_note.source_count += 1
    stale = await db.get(TimeLog, logs[1])
    stale.note, stale.status = "Withdrawn original words", TimeLogStatus.NOT_COMPLETED
    await db.commit()
    path = f"{NODES}/{root}/export"
    single = await c.get(path)
    assert single.status_code == 200 and "一次经验" not in single.text
    branch = await c.get(path, params={"scope": "branch"})
    assert branch.status_code == 200 and branch.headers["content-type"].startswith("text/markdown")
    assert branch.headers["cache-control"] == "private, no-store"
    assert f"knowledge-{root}.md" in branch.headers["content-disposition"]
    assert branch.content == (await c.get(path, params={"scope": "branch"})).content
    assert branch.text.startswith("# 我的知识\n") and "### 一次经验" in branch.text
    assert r"\[危险\]\(javascript:alert\) &lt;b&gt;" in branch.text
    assert "书籍 · 在读" in branch.text and r"作者　A \[x\]\!" in branch.text
    assert "````text\n第一行\n```\n<img src=x>\n第二行\n````" in branch.text
    assert "2024-04-02 00:20" in branch.text and f"https://time.trackinbal.win/tracker?day=2024-04-02#log-{logs[0]}" in branch.text
    assert f"https://time.trackinbal.win/dashboard?day=2024-04-02#entry-{activity}" in branch.text
    assert "Withdrawn original" not in branch.text and "Other reader" not in branch.text
    assert "2 条原始记录已不可用" in branch.text
    assert (await c.get(f"{NODES}/{other_node}/export?scope=branch")).status_code == 404
    assert (await c.get(path, headers={"Authorization": ""})).status_code == 401


async def test_export_complete_deep_tree_and_more_than_one_page_of_sources(authenticated_client, db_session, test_user):
    c, db, owner = authenticated_client, db_session, test_user.id
    ids = [uuid4() for _ in range(1050)]
    start = datetime(2024, 5, 1, 3)
    db.add_all([KnowledgeNode(id=node_id, user_id=owner, kind="topic", parent_id=ids[i - 1] if i else None,
                              title=f"Level {i}", source_count=112 if i == len(ids) - 1 else 0,
                              create_fingerprint="0" * 64) for i, node_id in enumerate(ids)])
    await db.flush()
    activities = [DailyActivity(user_id=owner, category="daily", note=f"Source {i:03}", start_time=start,
                                end_time=start + timedelta(minutes=15)) for i in range(112)]
    db.add_all(activities)
    await db.flush()
    db.add_all([KnowledgeSource(node_id=ids[-1], source_type="activity", source_id=a.id) for a in activities])
    await db.commit()
    response = await c.get(f"{NODES}/{ids[0]}/export?scope=branch")
    assert response.status_code == 200
    assert response.text.count("在知识树中查看") == 1050 and response.text.count("#entry-") == 112
    assert "第 1050 层" in response.text and "Source 111" in response.text


async def test_unlink_corrects_review_and_main_reference_without_deleting_time(authenticated_client, db_session, test_user):
    c, db, owner = authenticated_client, db_session, test_user.id
    _, logs, activity = await seed_sources(db, owner)
    node = str(uuid4())
    body = {"kind": "insight", "title": "An observation", "body": "Keep this learning",
            "source_type": "timelog", "source_id": str(logs[0])}
    await put(c, node, body)
    first = f"{NODES}/{node}/sources/timelog/{logs[0]}"
    second = f"{NODES}/{node}/sources/activity/{activity}"
    assert (await c.put(second, params={"expected_version": 1})).json()["version"] == 2
    review_params = {"kind": "week", "anchor": "2024-04-02"}
    preview = (await c.get("/api/v1/journal/review", params=review_params)).json()["report"]
    assert preview["knowledge"]["linked_sources"] == 2
    archived = (await c.post("/api/v1/journal/archives", json={
        **review_params, "base_version": 0, "fingerprint": preview["fingerprint"],
        "evaluated_at": preview["evaluated_at"],
    })).json()
    assert (await c.delete(first)).status_code == 422
    assert (await c.delete(first, params={"expected_version": 1})).status_code == 409
    assert (await c.delete(first, headers={"Authorization": ""}, params={"expected_version": 2})).status_code == 401
    response = await c.delete(first, params={"expected_version": 2})
    assert response.status_code == 200
    cleaned = response.json()
    assert (cleaned["source_count"], cleaned["source_type"], cleaned["source_id"], cleaned["version"]) == (
        1, "activity", str(activity), 3,
    )
    assert cleaned["body"] == body["body"]
    assert (await c.delete(first, params={"expected_version": 2})).json() == cleaned
    assert (await c.put(first, params={"expected_version": 1})).status_code == 409
    current = (await c.get("/api/v1/journal/review", params=review_params)).json()["report"]
    assert current["knowledge"]["linked_sources"] == 1 and current["minutes"] == preview["minutes"]
    assert (await c.get("/api/v1/journal/archives/" + archived["id"])).json()["report"] == preview
    assert (await c.put(first, params={"expected_version": 3})).json()["version"] == 4
    assert (await c.delete(first, params={"expected_version": 2})).status_code == 409
    await put(c, node, {"version": 4, "archived": True})
    assert (await c.delete(first, params={"expected_version": 5})).status_code == 409
    await put(c, node, {"version": 5, "archived": False})
    await db.delete(await db.get(DailyActivity, activity))
    await db.commit()
    assert (await c.delete(second, params={"expected_version": 6})).json()["source_id"] == str(logs[0])
    last = (await c.delete(first, params={"expected_version": 7})).json()
    assert (last["source_count"], last["source_type"], last["source_id"]) == (0, None, None)
    assert (await db.get(TimeLog, logs[0])).note == "Original text"
    assert (await c.put(f"{NODES}/{node}", json=body)).json() == last
    other = User(username="other_editor", email="editor@example.com", hashed_password="unused")
    db.add(other)
    await db.commit()
    other_header = {"Authorization": f"Bearer {create_access_token(data={'sub': str(other.id)})}"}
    assert (await c.delete(first, headers=other_header, params={"expected_version": 8})).status_code == 404


async def test_source_discovery_beijing_window_filters_paging_and_ownership(authenticated_client, db_session, test_user):
    c, db, owner = authenticated_client, db_session, test_user.id
    _, logs, activity = await seed_sources(db, owner)
    sources = "/api/v1/knowledge/sources"
    # Legacy exports sometimes stored padded mixed-case type/status names.
    for source_id, state in [(logs[1], " CoMpLeTeD "), (logs[2], " PeNdInG ")]:
        await db.execute(text("UPDATE time_logs SET log_type = ' pLaNnEd ', status = :state WHERE id = :id"),
                         {"state": state, "id": str(source_id)})
    await db.commit()
    params = {"from_day": "2024-04-02", "to_day": "2024-04-02"}
    daily = await c.get(f"{sources}/activity/{activity}")
    assert daily.status_code == 200 and daily.json()["note"] == "Walking reflection"
    assert (await c.get(f"{sources}/timelog/{logs[0]}")).json()["day"] == "2024-04-02"
    for pending in logs[2:5]:
        assert (await c.get(f"{sources}/timelog/{pending}")).status_code == 409
    all_records = (await c.get(sources, params=params)).json()
    assert {r["source_id"] for r in all_records} == {str(id_) for id_ in (logs[0], logs[1], logs[5], activity)}
    assert all(r["available"] for r in all_records)
    assert (await c.get(sources, params={**params, "source_type": "activity"})).json() == [daily.json()]
    assert (await c.get(sources, params={**params, "limit": 2})).json() + (
        await c.get(sources, params={**params, "skip": 2})).json() == all_records
    for invalid in ({"from_day": "2024-04-01", "to_day": "2024-05-02"}, {**params, "limit": 51},
                    {"from_day": "2024-05-10", "to_day": "2024-05-09"}):
        assert (await c.get(sources, params=invalid)).status_code == 422
    assert (await c.get(sources, params={"from_day": "2024-04-01", "to_day": "2024-04-01"})).json() == []
    node = str(uuid4())
    await put(c, node, {"kind": "insight", "title": "Walking", "source_id": str(activity), "source_type": "activity"})
    assert (await c.get(sources, params={**params, "source_type": "activity"})).json() == []
    assert (await c.get(sources, params={**params, "source_type": "activity", "unlinked": "false"})).json() == [daily.json()]
    other = User(username="outside", email="outside@example.com", hashed_password="unused")
    db.add(other)
    await db.commit()
    header = {"Authorization": f"Bearer {create_access_token(data={'sub': str(other.id)})}"}
    assert (await c.get(sources, params={**params, "unlinked": "false"}, headers=header)).json() == []
    assert (await c.get(f"{sources}/activity/{activity}", headers=header)).status_code == 404
    assert (await c.get(f"{sources}/timelog/{logs[2]}", headers=header)).status_code == 404
    assert (await c.get(f"{sources}/activity/{uuid4()}")).status_code == 404
    assert (await c.get(sources, params=params, headers={"Authorization": ""})).status_code == 401
    assert await db.scalar(select(func.count()).select_from(KnowledgeNode)) == 1


async def test_knowledge_by_goal_scopes_and_source_metadata(authenticated_client, db_session, test_user):
    client, db, owner = authenticated_client, db_session, test_user.id
    quarter, logs, activity = await seed_sources(db, owner)
    year = Goal(id=uuid4(), user_id=owner, year=2024, goal_type=GoalType.YEARLY, title="Technology", is_archived=True)
    unrelated = Goal(id=uuid4(), user_id=owner, year=2024, goal_type=GoalType.YEARLY, title="Technology")
    sibling = Goal(id=uuid4(), user_id=owner, year=2024, quarter=3, title="Project", parent_id=year.id)
    wrong_year = Goal(id=uuid4(), user_id=owner, year=2023, quarter=3, title="Old import", parent_id=year.id)
    other = User(id=uuid4(), username="another_reader", email="another_reader@example.com", hashed_password="unused")
    foreign = Goal(id=uuid4(), user_id=other.id, year=2024, quarter=2, title="Private foreign title", parent_id=year.id)
    db.add_all([year, unrelated, sibling, wrong_year, other, foreign])
    await db.flush()
    parented = await db.get(Goal, quarter)
    parented.parent_id, parented.is_archived = year.id, True

    def log(goal_id, actor=owner):
        return TimeLog(id=uuid4(), user_id=actor, goal_id=goal_id, log_type=TimeLogType.MANUAL,
                       start_time=datetime(2024, 4, 1, 18), end_time=datetime(2024, 4, 1, 19))

    third, invalid_year, orphan, private = log(sibling.id), log(wrong_year.id), log(foreign.id), log(quarter, other.id)
    db.add_all([third, invalid_year, orphan, private])
    await db.commit()
    a, b, c, mismatch, life, pending = [str(uuid4()) for _ in range(6)]

    async def capture(node, title, source, kind="insight", typ="timelog"):
        return await put(client, node, {"kind": kind, "title": title, "source_type": typ, "source_id": str(source)})

    await capture(a, "Design book", logs[0], "book")
    assert (await client.put(f"{NODES}/{a}/sources/timelog/{logs[5]}")).status_code == 200
    await capture(b, "Design insight", logs[0])
    await capture(c, "Q3 insight", third.id)
    await capture(mismatch, "Outside year", invalid_year.id)
    await capture(life, "Life insight", activity, typ="activity")
    await capture(pending, "Withdrawn source", logs[1])
    await db.execute(update(TimeLog).where(TimeLog.id == logs[1]).values(status=TimeLogStatus.NOT_COMPLETED))
    await db.commit()
    assert [x["id"] for x in await listing(client, goal_id=str(quarter))] == [a, b]
    assert {x["id"] for x in await listing(client, goal_id=str(year.id))} == {a, b, c}
    assert await listing(client, goal_id=str(unrelated.id)) == []
    assert [x["id"] for x in await listing(client, goal_id=str(quarter), q="Design", kind="insight", view="summary")] == [b]
    assert [x["id"] for x in await listing(client, goal_id=str(quarter), source_type="timelog", source_id=str(logs[5]))] == [a]
    assert [x["id"] for x in await listing(client, goal_id=str(year.id), limit=1, skip=1)] == [b]
    await put(client, b, {"version": 1, "archived": True})
    assert [x["id"] for x in await listing(client, goal_id=str(quarter))] == [a]
    assert [x["id"] for x in await listing(client, goal_id=str(quarter), archived="all")] == [a, b]
    for inaccessible in (foreign.id, uuid4()):
        assert (await client.get(NODES, params={"goal_id": str(inaccessible)})).status_code == 404

    metadata_fields = ("goal_id", "goal_title", "year", "quarter")
    source_api = "/api/v1/knowledge/sources"
    metadata = (str(quarter), "Reading", 2024, 2)
    by_id = (await client.get(f"{source_api}/timelog/{logs[0]}")).json()
    candidates = (await client.get(source_api, params={"from_day": "2024-04-02", "to_day": "2024-04-02",
                                                       "unlinked": "false", "limit": 50})).json()
    by_node = (await client.get(f"{NODES}/{a}/sources")).json()
    for row in (by_id, next(r for r in candidates if r["source_id"] == str(logs[0])), *by_node):
        assert tuple(row[k] for k in metadata_fields) == metadata
    withdrawn = (await client.get(f"{NODES}/{pending}/sources")).json()[0]
    assert not withdrawn["available"] and all(withdrawn[k] is None for k in metadata_fields)
    assert all(r["source_id"] != str(private.id) for r in candidates)
    for original in (orphan.id, activity):
        row = next(r for r in candidates if r["source_id"] == str(original))
        assert all(row[k] is None for k in metadata_fields)


async def test_period_by_source_finds_late_reflections_using_one_owned_original(authenticated_client, db_session, test_user):
    client, db, owner = authenticated_client, db_session, test_user.id
    other = User(id=uuid4(), username="other_week", email="other_week@example.com", hashed_password="unused")
    design = Goal(id=uuid4(), user_id=owner, year=2024, quarter=2, title="Design")
    study = Goal(id=uuid4(), user_id=owner, year=2024, quarter=2, title="Study")
    foreign_goal = Goal(id=uuid4(), user_id=other.id, year=2024, quarter=2, title="Someone else's goal")
    db.add_all([other, design, study, foreign_goal])
    await db.flush()
    lower, upper = datetime(2024, 3, 31, 16), datetime(2024, 4, 7, 16)

    def session(start, goal, uid=None, *, planned=False):
        return TimeLog(id=uid or uuid4(), user_id=goal.user_id, goal_id=goal.id, start_time=start,
                       end_time=start + timedelta(minutes=10), log_type=TimeLogType.PLANNED if planned else TimeLogType.MANUAL,
                       status=TimeLogStatus.COMPLETED if planned else None)

    shared_id = uuid4()  # A typed source identifier is required even if both tables contain this UUID.
    before, at_open = session(lower - timedelta(seconds=1), design), session(lower, design)
    last, next_week = session(upper - timedelta(seconds=1), design), session(upper, study, shared_id)
    skipped, foreign = session(lower, study, planned=True), session(lower, foreign_goal)
    life = DailyActivity(id=shared_id, user_id=owner, category="daily", note="Walk", start_time=lower,
                         end_time=lower + timedelta(minutes=5))
    db.add_all([before, at_open, last, next_week, skipped, foreign, life])
    await db.flush()

    async def capture(kind, title, source, typ="timelog", who=owner):
        node_id = uuid4()
        await knowledge.put_node(db, who, node_id, KnowledgeWrite(kind=kind, title=title, source_type=typ, source_id=source.id))
        # Deliberately file all reflections the following Wednesday.
        await db.execute(update(KnowledgeNode).where(KnowledgeNode.id == node_id).values(created_at=upper + timedelta(days=2)))
        return node_id

    book = await capture("book", "Design lessons", at_open)
    await knowledge.add_source(db, owner, book, "timelog", last.id)
    await knowledge.add_source(db, owner, book, "timelog", next_week.id)
    walk = await capture("insight", "Design during a walk", life, "activity")
    await knowledge.add_source(db, owner, walk, "timelog", next_week.id)
    archived = await capture("insight", "Archive me", last)
    await knowledge.put_node(db, owner, archived, KnowledgeWrite(expected_version=1, archived=True))
    await capture("topic", "Design branch", last)
    await capture("insight", "Started before midnight", before)
    await capture("insight", "Withdrawn plan", skipped)
    await capture("insight", "Private", foreign, who=other.id)
    corrupt = await capture("insight", "Mismatched import", before)
    db.add(KnowledgeSource(node_id=corrupt, source_type="timelog", source_id=foreign.id))
    skipped.status = TimeLogStatus.NOT_COMPLETED
    await db.commit()

    dates = {"from_day": "2024-04-01", "to_day": "2024-04-07"}
    period = {**dates, "period_basis": "source"}
    assert await listing(client, **dates, period_basis="added", archived="all") == []
    page = await listing(client, **period)
    assert {r["id"] for r in page} == {str(book), str(walk)}
    assert await listing(client, **period, limit=1) + await listing(client, **period, skip=1) == page
    assert {r["id"] for r in await listing(client, **period, archived="all")} == {str(book), str(walk), str(archived)}
    assert [r["id"] for r in await listing(client, **period, q="lessons", kind="book", view="summary")] == [str(book)]
    assert await listing(client, **period, kind="topic") == []
    assert [r["id"] for r in await listing(client, **period, goal_id=str(design.id))] == [str(book)]
    assert await listing(client, **period, goal_id=str(study.id)) == []
    assert await listing(client, **period, source_type="timelog", source_id=str(shared_id)) == []
    assert [r["id"] for r in await listing(client, **period, source_type="activity", source_id=str(shared_id))] == [str(walk)]
    assert await listing(client, **period, goal_id=str(design.id), source_type="activity", source_id=str(shared_id)) == []
    assert await listing(client, **period, goal_id=str(study.id), source_type="timelog", source_id=str(at_open.id)) == []
    assert [r["id"] for r in await listing(client, **period, source_type="activity")] == [str(walk)]
    assert [r["id"] for r in await listing(client, **period, source_type="timelog")] == [str(book)]
    assert await listing(client, **period, source_type="timelog", source_id=str(foreign.id)) == []
    assert (await client.get(NODES, params={**period, "goal_id": str(foreign_goal.id)})).status_code == 404
    assert (await client.get(NODES, params=period, headers={"Authorization": ""})).status_code == 401
    weekly_after = {"period_basis": "source", "from_day": "2024-04-08", "to_day": "2024-04-14"}
    assert {r["id"] for r in await listing(client, **weekly_after, goal_id=str(study.id))} == {str(book), str(walk)}
    assert await db.scalar(select(func.count()).select_from(ReviewSnapshot)) == 0


async def test_period_arguments_and_five_year_beijing_registration_window(authenticated_client, db_session, test_user):
    client, db, owner = authenticated_client, db_session, test_user.id
    lower, upper = datetime(2020, 12, 31, 16), datetime(2025, 12, 31, 16)
    moment = timedelta(microseconds=1)
    nodes = []
    for kind, stamp in [("book", lower - moment), ("book", lower), ("insight", upper - moment),
                        ("insight", upper), ("topic", lower)]:
        node = uuid4()
        await knowledge.put_node(db, owner, node, KnowledgeWrite(kind=kind, title="Period item"))
        await db.execute(update(KnowledgeNode).where(KnowledgeNode.id == node).values(created_at=stamp))
        nodes.append(str(node))
    await db.commit()
    period = {"period_basis": "added", "from_day": "2021-01-01", "to_day": "2025-12-31"}
    assert [r["id"] for r in await listing(client, **period)] == nodes[1:3]
    assert [r["id"] for r in await listing(client, **{**period, "from_day": "2025-12-31"})] == [nodes[2]]
    assert await listing(client, **{**period, "period_basis": "source"}) == []
    for partial in ({"period_basis": "added"}, {"from_day": "2021-01-01"}, {"to_day": "2025-12-31"},
                    {"period_basis": "source", "to_day": "2025-12-31"}, {"from_day": "2021-01-01", "to_day": "2025-12-31"},
                    {**period, "period_basis": "other"}, {**period, "from_day": "2026-01-01"},
                    {**period, "from_day": "1899-12-31"}, {**period, "to_day": "2201-01-01"},
                    {**period, "period_basis": "source", "source_id": str(uuid4())}):
        assert (await client.get(NODES, params=partial)).status_code == 422
