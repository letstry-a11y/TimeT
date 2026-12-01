"""Authentic chat requests over a disposable multi-tenant SQLite journal."""
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.security import create_access_token
from app.models.goal import Goal, GoalType
from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.time_log import TimeLog, TimeLogType, TimeLogStatus
from app.models.user import User
from app.schemas.knowledge import KnowledgeWrite
from app.services import conversation_recall as recall, knowledge


async def ask(client, text, parent=None, selected=None):
    payload = {"client_message_id": str(uuid4()), "reply_to_id": parent, "text": text}
    if selected:
        payload["context_node_id"] = str(selected)
    result = await client.post("/api/v1/conversation/messages", json=payload)
    assert result.status_code == 200, result.text
    return result.json()


async def save(db, uid, kind, title, **fields):
    return await knowledge.put_node(db, uid, uuid4(), KnowledgeWrite(kind=kind, title=title, **fields))


def nodes(turn):
    return [parse_qs(urlsplit(link["href"]).query)["node"][0] for link in turn["reply"]["links"]
            if link["href"].startswith("/knowledge?node=")]


async def snapshot(db):
    return [set((await db.execute(select(*model.__table__.columns))).all())
            for model in (KnowledgeNode, KnowledgeSource, TimeLog, DailyActivity, Goal)]


@pytest.mark.asyncio
async def test_recall_owned_evidence_and_late_excerpt_with_safe_sources(authenticated_client, db_session, test_user):
    client, db, uid = authenticated_client, db_session, test_user.id
    other = User(email="other@example.com", username="other", hashed_password="synthetic")
    goal = Goal(id=uuid4(), user_id=uid, title="Engineering", year=2025, quarter=1, goal_type=GoalType.QUARTERLY)
    db.add_all([other, goal])
    await db.flush()
    stamp, end = datetime(2025, 1, 1, 16), datetime(2025, 1, 1, 17)
    activity = DailyActivity(id=uuid4(), user_id=uid, category="other", start_time=stamp, end_time=end, note="Review the draft")
    record = TimeLog(id=uuid4(), user_id=uid, goal_id=goal.id, log_type=TimeLogType.MANUAL, start_time=stamp, end_time=end)
    changed = TimeLog(id=uuid4(), user_id=uid, goal_id=goal.id, log_type=TimeLogType.PLANNED, status=TimeLogStatus.COMPLETED,
                      start_time=stamp, end_time=end)
    foreign = DailyActivity(id=uuid4(), user_id=other.id, category="daily", start_time=stamp, end_time=end, note="Private")
    db.add_all([activity, record, changed, foreign])
    await db.flush()
    root = await save(db, uid, "topic", "项目评审 / Project review")
    sub = await save(db, uid, "topic", "需求讨论", parent_id=root.id)
    book = await save(db, uid, "book", "Engineering casebook", parent_id=sub.id)
    titled = await save(db, uid, "insight", "项目评审的开场", body="先列问题，再分配时间。", source_type="activity", source_id=activity.id)
    body = await save(db, uid, "insight", "早期笔记", body="前文。" * 130 + "项目评审要先对齐目标。")
    via_book = await save(db, uid, "insight", "用事实区分两种观点", parent_id=book.id, body="我先核对了测试结果。",
                          source_type="timelog", source_id=changed.id)
    await knowledge.add_source(db, uid, via_book.id, "timelog", record.id, expected_version=via_book.version)
    changed.status = TimeLogStatus.NOT_COMPLETED
    archived = await save(db, uid, "insight", "Archived lesson", parent_id=root.id)
    await knowledge.put_node(db, uid, archived.id, KnowledgeWrite(archived=True, expected_version=archived.version))
    await save(db, other.id, "insight", "项目评审 private account", source_type="activity", source_id=foreign.id)
    await save(db, uid, "insight", "Unrelated advice", body="General trivia")
    # A damaged imported link into another account must not become a source or disclose its ID.
    db.add(KnowledgeSource(node_id=body.id, source_type="activity", source_id=foreign.id))
    await db.commit()
    original = await snapshot(db)
    for question in ("我要做项目评审，以前有哪些经验可以参考？", "之前关于项目评审有哪些心得？"):
        turn = await ask(client, question)
        assert turn["reply"]["status"] == "answer", turn["reply"]
        assert nodes(turn) == list(map(str, [titled.id, body.id, via_book.id]))
        assert "项目评审要先对齐目标。" in turn["reply"]["message"] and "前文。" * 50 not in turn["reply"]["message"]
        assert "我先核对了测试结果。" in turn["reply"]["message"] and book.title in turn["reply"]["message"]
        links = [item["href"] for item in turn["reply"]["links"]]
        assert f"/dashboard?day=2025-01-02#entry-{activity.id}" in links
        assert f"/tracker?day=2025-01-02#log-{record.id}" in links
        assert str(changed.id) not in str(turn["reply"]) and str(foreign.id) not in str(turn["reply"])
        assert "private account" not in str(turn["reply"]) and "General trivia" not in str(turn["reply"])
    english = await ask(client, "What did I learn about project reviews?")
    assert nodes(english) == [str(via_book.id)] and english["reply"]["message"].startswith("Your saved lessons")
    assert nodes(await ask(client, "I'm preparing for a project review. What past lessons can I use?")) == nodes(english)
    extra = await ask(client, "关于项目评审有哪些心得（含归档）？")
    assert str(archived.id) in nodes(extra) and "已归档" in extra["reply"]["message"]
    only = await ask(client, "What archived lessons do I have about project reviews?")
    assert nodes(only) == [str(archived.id)]
    empty = await ask(client, "之前关于海底测绘有哪些心得？")
    assert "没有找到" in empty["reply"]["message"] and not empty["reply"]["links"]
    assert await snapshot(db) == original


@pytest.mark.asyncio
async def test_namesake_branch_selection_pagination_and_permissions(authenticated_client, db_session, test_user):
    client, db, uid = authenticated_client, db_session, test_user.id
    other = User(email="private@example.com", username="private", hashed_password="synthetic")
    db.add(other)
    await db.flush()
    root1 = await save(db, uid, "topic", "业余课程")
    root2 = await save(db, uid, "topic", "项目")
    one = await save(db, uid, "book", "会议", parent_id=root1.id, author="李")
    two = await save(db, uid, "book", "会议", parent_id=root2.id, author="陈")
    same = await save(db, other.id, "book", "会议")
    await save(db, other.id, "insight", "Private cross-account", parent_id=same.id)
    await save(db, uid, "insight", "书一的心得", parent_id=one.id)
    ids = [(await save(db, uid, "insight", f"同名心得 {i}", parent_id=two.id)).id for i in range(recall.PAGE + 2)]
    await save(db, uid, "insight", "会议", body="有相同文本但属于收件箱")
    await db.commit()
    before = await snapshot(db)
    opts = await ask(client, "之前关于《会议》有哪些心得？")
    assert opts["reply"]["status"] == "clarify" and nodes(opts) == [str(one.id), str(two.id)]
    assert "业余课程" in opts["reply"]["links"][0]["label"] and "陈" in opts["reply"]["links"][1]["label"]
    first = await ask(client, "第二本", opts["id"])
    second = await ask(client, "下一页", first["id"])
    assert nodes(first) + nodes(second) == list(map(str, reversed(ids)))
    assert nodes(await ask(client, "What have I learned from the book “会议”?", selected=two.id)) == list(map(str, reversed(ids)))[:recall.PAGE]
    assert "收件箱" not in str(first["reply"]) and "书一的心得" not in str(first["reply"])
    client.headers["Authorization"] = f"Bearer {create_access_token({'sub':str(other.id)})}"
    assert (await ask(client, "下一页", first["id"]))["reply"]["status"] == "clarify"
    foreign = await ask(client, "What did I learn from the book 会议?", selected=two.id)
    assert foreign["reply"]["status"] == "clarify" and not foreign["reply"]["links"]
    assert before == await snapshot(db)


@pytest.mark.asyncio
async def test_literal_queries_and_period_review_precedence(authenticated_client, db_session, test_user):
    db, uid = db_session, test_user.id
    hit = await save(db, uid, "insight", "验收_50%")
    await save(db, uid, "insight", "验收X50分")
    await db.commit()
    assert nodes(await ask(authenticated_client, "关于验收_50%有哪些心得？")) == [str(hit.id)]
    dated = await ask(authenticated_client, "上周新登记的心得有哪些？")
    assert any(link["href"].startswith("/knowledge?period_basis=added") or link["href"].startswith("/reviews?")
               for link in dated["reply"]["links"]), dated["reply"]


@pytest.mark.asyncio
async def test_inherited_matches_require_ownership_at_each_hop_and_choice_is_revalidated(authenticated_client, db_session, test_user):
    db, uid = db_session, test_user.id
    other = User(email="foreign@example.com", username="foreign", hashed_password="unused")
    db.add(other)
    await db.flush()
    root = await save(db, other.id, "topic", "隔离分支")
    # Simulate a legacy foreign parent and an origin that was deleted after the citation was saved.
    orphan = await save(db, uid, "insight", "无关标题")
    (await db.get(KnowledgeNode, orphan.id)).parent_id = root.id
    missing = uuid4()
    db.add(KnowledgeSource(node_id=orphan.id, source_type="activity", source_id=missing))
    await save(db, uid, "topic", "验收准备")
    second = await save(db, uid, "topic", "验收准备")
    await db.commit()
    assert not nodes(await ask(authenticated_client, "之前关于隔离分支有哪些心得？"))
    direct = await ask(authenticated_client, "关于无关标题有哪些经验？")
    assert nodes(direct) == [str(orphan.id)] and "隔离分支" not in str(direct["reply"]) and str(missing) not in str(direct["reply"])
    choice = await ask(authenticated_client, "关于主题「验收准备」有哪些心得？")
    assert choice["reply"]["status"] == "clarify"
    await knowledge.put_node(db, uid, second.id, KnowledgeWrite(expected_version=second.version, archived=True))
    await db.commit()
    closed = await ask(authenticated_client, "第二项", choice["id"])
    assert "没有找到" in closed["reply"]["message"] and not nodes(closed)


@pytest.mark.parametrize("text", ["记录 8:00–8:45 阅读", "记一条心得：之前关于项目评审有哪些心得？", "查看上周复盘",
    "What lessons did I add this week?", "Save a lesson: What did I learn about apples?", "查看本周目标"])
def test_unrelated_commands_do_not_trigger_recall(text):
    assert recall.parse(text) is None
