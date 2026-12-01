from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.models.goal import Goal, GoalType
from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.time_log import TimeLog
from app.models.user import User
from app.services import conversation_book_history as history


async def say(client, text, previous=None, request=None, **ctx):
    result = await client.post("/api/v1/conversation/messages", json={
        "text": text, "client_message_id": str(request or uuid4()), "reply_to_id": previous, **ctx})
    assert result.status_code == 200, result.text
    return result.json()


def original(db, owner, note, start=None):
    start = start or datetime(2022, 1, 15, 16, 15)
    row = DailyActivity(user_id=owner, category="other", note=note, start_time=start,
                        end_time=start + timedelta(minutes=30))
    db.add(row)
    return row


@pytest.mark.parametrize("note,expected", [
    ('Reading: Thinking in Systems', 'Thinking in Systems'),
    ('阅读《昨日的世界》', '昨日的世界'), ('Reading “Deep Work”', 'Deep Work'),
    ('读书：一本书', None), ('Reading', None), ('Reading for half an hour', None),
    ('Read chapter 2', None), ('Discussed “Deep Work”', None),
    ('Reading: Book', None), ('阅读《甲》和《乙》', None), ('Reading: chapter 1', None),
    ('Reading: 45 minutes', None), ("Reading: 'First' and 'Second'", None),
    ('Reading the book “Explicit Name”', 'Explicit Name'), ('Reading ‘The Book’.', 'The Book'),
])
def test_explicit_title_only(note, expected):
    assert history.title_from(note) == expected


async def test_owned_confirmed_reading_preserves_time_and_requires_status_and_confirmation(authenticated_client, db_session, test_user):
    c = authenticated_client
    other = User(email="book-history-other@example.test", username="book-history-other", hashed_password="unused")
    goal = Goal(user_id=test_user.id, title="Read books", goal_type=GoalType.QUARTERLY, year=2022, quarter=1)
    db_session.add_all([other, goal])
    await db_session.flush()
    now = datetime.utcnow()
    valid = TimeLog(user_id=test_user.id, goal_id=goal.id, log_type="manual", note="Reading: Explicit Title",
                    start_time=datetime(2022, 1, 15, 16, 30), end_time=datetime(2022, 1, 15, 17, 15),
                    duration_minutes=45)
    db_session.add(valid)
    for typ, status, running, label in [("planned", "pending", False, "计划书"), ("clock_in", None, True, "仍在计时")]:
        db_session.add(TimeLog(user_id=test_user.id, goal_id=goal.id, log_type=typ, status=status, is_running=running,
                               note=f"阅读《{label}》", start_time=now - timedelta(days=2), end_time=now-timedelta(days=1)))
    original(db_session, other.id, "Reading: Other account")
    original(db_session, test_user.id, "Reading something important")
    original(db_session, test_user.id, "阅读《未来的书》", now + timedelta(days=1))
    await db_session.commit()
    inputs = (valid.start_time, valid.end_time, valid.duration_minutes, valid.note)
    menu = await say(c, "从历史阅读记录找书")
    assert len(menu["reply"]["links"]) == 1 and "2022-01-16 00:30–01:15" in menu["reply"]["message"]
    selected = await say(c, "第一本", menu["id"])
    assert "Explicit Title" in selected["reply"]["message"]
    no_state = await say(c, "确认加入书架", selected["id"])
    state = await say(c, "在读", no_state["id"])
    assert (await db_session.scalar(select(func.count()).select_from(KnowledgeNode))) == 0
    req = uuid4()
    saved = await say(c, "确认加入书架", state["id"], request=req)
    assert saved == await say(c, "确认加入书架", state["id"], request=req)
    assert (await say(c, "确认加入书架", state["id"]))["reply"]["status"] == "clarify"
    node = await db_session.get(KnowledgeNode, UUID(saved["reply"]["context_node_id"]))
    assert (node.kind, node.book_status, node.title, node.source_count) == ("book", "reading", "Explicit Title", 1)
    assert await db_session.get(KnowledgeSource, (node.id, "timelog", valid.id))
    await db_session.refresh(valid)
    assert (valid.start_time, valid.end_time, valid.duration_minutes, valid.note) == inputs
    assert await db_session.scalar(select(func.count()).select_from(TimeLog)) == 3
    assert (await say(c, "从历史阅读记录找书"))["reply"]["links"] == []


async def test_same_name_across_branches_preserves_chosen_book_and_source_version(authenticated_client, db_session, test_user):
    c = authenticated_client
    src = original(db_session, test_user.id, 'Reading "Same Title"')
    await db_session.commit()
    first = second = None
    for name in ("技术", "管理"):
        await say(c, "建立主题 " + name)
        b = await say(c, f"在{name}下添加书《Same Title》")
        if name == "技术":
            first = UUID(b["reply"]["context_node_id"])
        else:
            second = UUID(b["reply"]["context_node_id"])
    menu = await say(c, "Find books in my reading history")
    named = await say(c, "pick 1", menu["id"])
    assert "管理" in named["reply"]["message"] and "技术" in named["reply"]["message"]
    index = next(i+1 for i, link in enumerate(named["reply"]["links"]) if str(second) in link["href"])
    preview = await say(c, f"pick {index}", named["id"])
    assert "existing shelf status" in preview["reply"]["message"]
    assert (await say(c, "Cancel", preview["id"]))["reply"]["status"] == "answer"
    assert (await say(c, "Confirm link", preview["id"]))["reply"]["status"] == "clarify"
    assert not await db_session.get(KnowledgeSource, (second, "activity", src.id))

    menu = await say(c, "Find books in my reading history")
    named = await say(c, "first book", menu["id"])
    preview = await say(c, f"select {index}", named["id"])
    before = await db_session.get(KnowledgeNode, second)
    state = before.book_status
    saved = await say(c, "Confirm link", preview["id"])
    assert saved["reply"]["context_node_id"] == str(second)
    await db_session.refresh(before)
    assert before.book_status == state and before.source_count == 1
    assert not await db_session.get(KnowledgeSource, (first, "activity", src.id))
    assert await db_session.get(KnowledgeSource, (second, "activity", src.id))
    assert await db_session.scalar(select(func.count(KnowledgeNode.id)).where(KnowledgeNode.kind == "book")) == 2


async def test_source_edit_and_new_shelf_duplicate_invalidate_earlier_confirmation(authenticated_client, db_session, test_user):
    c = authenticated_client
    row = original(db_session, test_user.id, "阅读《原书名》")
    await db_session.commit()
    menu = await say(c, "从历史阅读记录找书")
    draft = await say(c, "第一本", menu["id"])
    row.note = "阅读《修正后的书》"
    await db_session.commit()
    assert (await say(c, "确认加入书架，已读", draft["id"]))["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 0

    menu = await say(c, "Find books in my reading history")
    draft = await say(c, "first", menu["id"])
    already = await say(c, "添加书《修正后的书》")
    assert (await say(c, "Confirm as finished", draft["id"]))["reply"]["status"] == "clarify"
    book = await db_session.get(KnowledgeNode, UUID(already["reply"]["context_node_id"]))
    assert book.book_status == "to_read" and book.source_count == 0
    menu = await say(c, "Find books in my reading history")
    draft = await say(c, "first", menu["id"])
    await db_session.delete(row)
    await db_session.commit()
    assert (await say(c, "Confirm link", draft["id"]))["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeSource)) == 0


async def test_bounded_cursor_handles_equal_times_and_many_untitled_notes(authenticated_client, db_session, test_user, monkeypatch):
    monkeypatch.setattr(history, "SCAN", 3)
    c = authenticated_client
    for n in range(8):
        original(db_session, test_user.id, f"Reading: Explicit Book {n}")
    for n in range(3):
        original(db_session, test_user.id, "Reading chapter " + str(n), datetime(2023,1,1))
    await db_session.commit()
    page = await say(c, "Find books in my reading history")
    assert not page["reply"]["links"] and "next page" in page["reply"]["message"]
    links = []
    for _ in range(3):
        page = await say(c, "next page", page["id"])
        links.extend(link["href"] for link in page["reply"]["links"])
    assert len(set(links)) == len(links) == 8
    assert "next page" not in page["reply"]["message"]


async def test_shelf_revision_or_archive_requires_new_decision(authenticated_client, db_session, test_user):
    c = authenticated_client
    original(db_session, test_user.id, "阅读《被修改的书》")
    await db_session.commit()
    saved = await say(c, "添加书《被修改的书》")
    book_id = UUID(saved["reply"]["context_node_id"])
    menu = await say(c, "从历史阅读记录找书")
    choice = await say(c, "第一本", menu["id"])
    book = await db_session.get(KnowledgeNode, book_id)
    book.version += 1
    book.archived = True
    await db_session.commit()
    assert (await say(c, "确认关联", choice["id"]))["reply"]["status"] == "clarify"
    menu = await say(c, "从历史阅读记录找书")
    notice = await say(c, "第一本", menu["id"])
    assert "已归档" in notice["reply"]["message"]
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 1
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeSource)) == 0

async def test_insight_citation_keeps_source_discoverable_but_book_link_from_other_device_suppresses_it(
        authenticated_client, db_session, test_user):
    c = authenticated_client
    source = original(db_session, test_user.id, 'Read《精读》')
    await db_session.commit()
    context = {"context_source_type": "activity", "context_source_id": str(source.id)}
    await say(c, "记一条心得：先读目录。", **context)
    menu = await say(c, "从历史阅读记录找书")
    assert "精读" in menu["reply"]["message"] and len(menu["reply"]["links"]) == 1
    draft = await say(c, "第一本", menu["id"])
    book = await say(c, "添加书《另一个版本》")
    await say(c, "关联这本书与这条记录", context_node_id=book["reply"]["context_node_id"], **context)
    stale = await say(c, "确认加入书架，在读", draft["id"])
    assert stale["reply"]["status"] == "answer" and "已经关联" in stale["reply"]["message"]
    assert (await say(c, "从历史阅读记录找书"))["reply"]["links"] == []
    assert await db_session.scalar(select(func.count(KnowledgeNode.id)).where(KnowledgeNode.kind == "book")) == 1
