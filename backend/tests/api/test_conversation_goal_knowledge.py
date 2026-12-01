"""Read-only goal-to-knowledge questions through the authenticated conversation API."""
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.security import create_access_token
from app.models.goal import Goal, GoalType
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.time_log import TimeLog, TimeLogStatus, TimeLogType
from app.models.user import User
from app.schemas.knowledge import KnowledgeWrite
from app.services import conversation_goal_knowledge as queries, conversation_time, knowledge


async def ask(client, text, reply_to=None):
    response = await client.post("/api/v1/conversation/messages", json={
        "client_message_id": str(uuid4()), "text": text, "reply_to_id": reply_to,
    })
    assert response.status_code == 200, response.text
    return response.json()


def goal(db, owner, title, year, quarter=None, *, parent=None, archived=False):
    row = Goal(id=uuid4(), user_id=owner, title=title, year=year, quarter=quarter,
               goal_type=GoalType.QUARTERLY if quarter else GoalType.YEARLY,
               parent_id=parent.id if parent else None, is_archived=archived)
    db.add(row)
    return row


async def source(db, target):
    row = TimeLog(id=uuid4(), user_id=target.user_id, goal_id=target.id, log_type=TimeLogType.MANUAL,
                  start_time=datetime(2024, 1, 3, 3), end_time=datetime(2024, 1, 3, 4))
    db.add(row)
    await db.flush()
    return row


async def node(db, owner, kind, title, original=None):
    context = {"source_type": "timelog", "source_id": original.id} if original else {}
    row = await knowledge.put_node(db, owner, uuid4(), KnowledgeWrite(kind=kind, title=title, **context))
    return str(row.id)


def page_nodes(turn):
    assert turn["reply"]["status"] == "answer", turn["reply"]
    result = []
    for link in turn["reply"]["links"]:
        params = parse_qs(urlsplit(link["href"]).query)
        if "node" in params:
            result.append(params["node"][0])
    return result


async def domain_snapshot(db):
    result = []
    for table in (Goal, TimeLog, KnowledgeNode, KnowledgeSource):
        result.append(set((await db.execute(select(*table.__table__.columns))).all()))
    return result


@pytest.mark.asyncio
async def test_scoped_queries_follow_beijing_new_year_and_real_sources(authenticated_client, db_session, test_user, monkeypatch):
    class AtShanghaiNewYear(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 31, 16, 2)

    monkeypatch.setattr(conversation_time, "datetime", AtShanghaiNewYear)
    db, uid = db_session, test_user.id
    previous = goal(db, uid, "Technological advancement", 2026, 4)
    current = goal(db, uid, "Technical practice", 2027, 1)
    reading = goal(db, uid, "Read books", 2027)
    quarter = goal(db, uid, "Book discussions", 2027, 1, parent=reading)
    wrong_year = goal(db, uid, "Earlier Reading", 2026, 1, parent=reading)
    early = await node(db, uid, "insight", "Measure before tuning", await source(db, previous))
    latest = await node(db, uid, "insight", "Start with a thin slice", await source(db, current))
    book = await node(db, uid, "book", "A source-backed book", await source(db, quarter))
    await node(db, uid, "book", "Another year", await source(db, wrong_year))
    await node(db, uid, "book", "Read books")
    await db.commit()
    before = await domain_snapshot(db)

    for text, expected, target in (
        ("上季度技术目标留下哪些经验？", [early], previous),
        ("这个季度技术目标留下哪些经验/知识或书？", [latest], current),
        ("今年阅读目标关联了哪些书？", [book], reading),
        ("Which books are linked to my reading goal this year?", [book], reading),
        ("What lessons came from last quarter’s technical goal?", [early], previous),
        ("What insights did this quarter's technology goal yield?", [latest], current),
    ):
        turn = await ask(authenticated_client, text)
        assert page_nodes(turn) == expected
        assert all(f"goal_id={target.id}" in link["href"] for link in turn["reply"]["links"])
    assert before == await domain_snapshot(db)


@pytest.mark.asyncio
async def test_goal_ambiguity_archives_and_empty_results(authenticated_client, db_session, test_user):
    db, uid = db_session, test_user.id
    first = goal(db, uid, "Technical practice", 2025, 4)
    archived = goal(db, uid, "Technical practice", 2025, 4, archived=True)
    other_period = goal(db, uid, "Technical practice", 2026, 4)
    active_book = await node(db, uid, "book", "Working notes", await source(db, archived))
    archived_book = await knowledge.put_node(db, uid, uuid4(), KnowledgeWrite(
        kind="book", title="Retired book", source_type="timelog", source_id=(await source(db, archived)).id))
    await knowledge.put_node(db, uid, archived_book.id, KnowledgeWrite(expected_version=1, archived=True))
    await db.commit()
    before = await domain_snapshot(db)

    choice = await ask(authenticated_client, "2025年第四季度技术目标留下哪些知识？")
    turn = choice["reply"]
    assert turn["status"] == "clarify"
    candidates = {link["href"]: link["label"] for link in turn["links"]}
    assert set(candidates) == {f"/knowledge?goal_id={first.id}", f"/knowledge?goal_id={archived.id}", "/goals?year=2025&quarter=4"}
    assert all("2025 Q4" in label for label in candidates.values())
    assert "已归档目标" in candidates[f"/knowledge?goal_id={archived.id}"]
    exact = await ask(authenticated_client, "Technical practice", choice["id"])
    assert exact["reply"]["status"] == "clarify" and "同名" in exact["reply"]["message"]
    pick = candidates[f"/knowledge?goal_id={archived.id}"].split(".")[0]
    assert page_nodes(await ask(authenticated_client, f"第{pick}个", exact["id"])) == [active_book]
    assert (await ask(authenticated_client, "第9个", choice["id"]))["reply"]["status"] == "clarify"
    only_archive = await ask(authenticated_client, "2025年第4季度已归档的技术目标关联了哪些已归档的书？")
    assert page_nodes(only_archive) == [str(archived_book.id)]
    assert "已归档目标" in only_archive["reply"]["message"]
    assert all("view=archive" in link["href"] for link in only_archive["reply"]["links"])
    current_items = await ask(authenticated_client, "Which books are linked to the archived technical goal in Q4 2025?")
    assert page_nodes(current_items) == [active_book]
    empty = await ask(authenticated_client, "2026Q4技术目标关联了哪些书？")
    assert page_nodes(empty) == [] and "没有" in empty["reply"]["message"]
    assert f"goal_id={other_period.id}" in empty["reply"]["links"][0]["href"]
    for text in ("技术目标留下哪些知识？", "「Read books 2025」目标关联了哪些书？", "2025年还是2026年阅读目标关联了哪些书？"):
        assert (await ask(authenticated_client, text))["reply"]["status"] == "clarify"
    period = await ask(authenticated_client, "技术目标留下哪些知识？")
    assert page_nodes(await ask(authenticated_client, "2026年第4季度", period["id"])) == []
    assert before == await domain_snapshot(db)


@pytest.mark.asyncio
async def test_paginated_mixed_kinds_exclude_other_accounts_withdrawn_and_unlinked(authenticated_client, db_session, test_user):
    db, uid, client = db_session, test_user.id, authenticated_client
    other = User(id=uuid4(), username="private", email="private@example.test", hashed_password="unused")
    db.add(other)
    selected = goal(db, uid, "Tech delivery", 2025, 2)
    unrelated = goal(db, uid, "Education", 2025, 2)
    foreign = goal(db, other.id, "Tech delivery", 2025, 2)
    source_log = await source(db, selected)
    wanted = [await node(db, uid, "book" if i % 3 == 0 else "insight", f"Kept {i}", source_log)
              for i in range(queries.PAGE + 4)]
    await node(db, uid, "topic", "Topic excluded by kind", source_log)
    await node(db, uid, "book", "Tech delivery", await source(db, unrelated))
    await node(db, uid, "insight", "Tech delivery")
    retired = await source(db, selected)
    await node(db, uid, "insight", "Withdrawn evidence", retired)
    retired.log_type, retired.status = TimeLogType.PLANNED, TimeLogStatus.PENDING
    private_node = await node(db, other.id, "book", "Private title", await source(db, foreign))
    await db.commit()
    before = await domain_snapshot(db)

    first = await ask(client, "Q2 2025技术目标留下哪些经验和书？")
    second = await ask(client, "下一页", first["id"])
    assert len(page_nodes(first)) == queries.PAGE
    assert page_nodes(first) + page_nodes(second) == wanted
    assert all(f"goal_id={selected.id}" in link["href"] for turn in (first, second) for link in turn["reply"]["links"])
    assert "最后一页" in (await ask(client, "下一页", second["id"]))["reply"]["message"]
    assert (await ask(client, "下一页"))["reply"]["status"] == "clarify"

    client.headers["Authorization"] = f"Bearer {create_access_token(data={'sub': str(other.id)})}"
    stolen = (await ask(client, "next page", first["id"]))["reply"]
    assert stolen["status"] == "clarify" and not stolen["links"]
    private_turn = await ask(client, "What books and insights are linked to my Q2 2025 technical goal?")
    assert page_nodes(private_turn) == [private_node]
    assert all(f"goal_id={foreign.id}" in link["href"] for link in private_turn["reply"]["links"])
    assert before == await domain_snapshot(db)


@pytest.mark.parametrize("text", ["记录 8:00-8:45 阅读", "我正在读哪些书？", "查看本周目标", "设置季度技术目标",
                                 "Show my bookshelf", "记一条心得：今年阅读目标留下哪些经验？", "搜索知识：这个季度技术目标留下哪些经验"])
def test_existing_commands_are_not_claimed(text):
    assert queries.parse(text) is None
