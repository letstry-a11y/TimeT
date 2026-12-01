from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.models.journal import DailyActivity
from app.models.goal import Goal, GoalType
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.user import User
from app.services import journal

URL = "/api/v1/conversation/messages"


async def send(client, text, **context):
    result = await client.post(URL, json={"client_message_id": str(uuid4()), "text": text, **context})
    assert result.status_code == 200, result.text
    return result.json()


async def add_source(db, owner, note):
    row = DailyActivity(user_id=owner.id, category="other", note=note,
                        start_time=datetime.utcnow() - timedelta(hours=3), end_time=datetime.utcnow() - timedelta(hours=2))
    db.add(row)
    await db.commit()
    return row, {"context_source_type": "activity", "context_source_id": str(row.id)}


@pytest.mark.asyncio
async def test_sparse_source_prompts_and_only_approved_revision_is_saved(authenticated_client, db_session, test_user):
    c = authenticated_client
    row, ctx = await add_source(db_session, test_user, "Agent use")
    choices = await send(c, "找最近可记心得的记录")
    assert any(str(row.id) in link["href"] for link in choices["reply"]["links"])
    first = await send(c, "帮我从这段工作提炼一条经验", **ctx)
    assert first["reply"]["status"] == "clarify" and "具体做法" in first["reply"]["message"]
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 0
    preview = await send(c, "先核对输入，再运行测试。", reply_to_id=first["id"])
    assert preview["reply"]["status"] == "clarify" and "保存这条" in preview["reply"]["message"]
    revised = await send(c, "改成：先记录输入，再验证输出。", reply_to_id=preview["id"])
    assert "先记录输入，再验证输出。" in revised["reply"]["message"]
    old_device = await send(c, "保存这条", reply_to_id=preview["id"])
    assert old_device["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 0
    stored = await send(c, "保存这条", reply_to_id=revised["id"])
    assert stored["reply"]["status"] == "saved"
    node_id = UUID(stored["reply"]["context_node_id"])
    node = await db_session.get(KnowledgeNode, node_id)
    assert node.body == "先记录输入，再验证输出。"
    assert await db_session.get(KnowledgeSource, (node_id, "activity", row.id))
    assert (await send(c, "保存这条", reply_to_id=revised["id"]))["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 1


@pytest.mark.asyncio
async def test_explicit_outcome_requotes_changed_source_and_honors_cancel(authenticated_client, db_session, test_user):
    c = authenticated_client
    row, ctx = await add_source(db_session, test_user, "Agent session; Result: Tests passed with the revised input.")
    draft = await send(c, "Draft a lesson from this record", **ctx)
    assert "Tests passed with the revised input." in draft["reply"]["message"]
    assert "Save this lesson" in draft["reply"]["message"]
    row.note = "Agent session; Result: The test is still pending."
    await db_session.commit()
    changed = await send(c, "Save this lesson", reply_to_id=draft["id"])
    assert changed["reply"]["status"] == "clarify" and "source changed" in changed["reply"]["message"]
    assert "still pending" in changed["reply"]["message"]
    cancelled = await send(c, "Discard this draft", reply_to_id=changed["id"])
    assert cancelled["reply"]["status"] == "answer"
    assert (await send(c, "Save this lesson", reply_to_id=changed["id"]))["reply"]["status"] == "clarify"
    deleted = await send(c, "从这段工作提炼一条经验", **ctx)
    await db_session.delete(row)
    await db_session.commit()
    assert (await send(c, "保存这条", reply_to_id=deleted["id"]))["reply"]["status"] == "clarify"
    assert (await send(c, "取消草稿", reply_to_id=deleted["id"], **ctx))["reply"]["status"] == "answer"
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 0


@pytest.mark.asyncio
async def test_unlink_removed_source_preserves_lesson(authenticated_client, db_session, test_user):
    c = authenticated_client
    row, ctx = await add_source(db_session, test_user, "Review")
    saved = await send(c, "记一条经验：先核对依赖。", **ctx)
    node = saved["reply"]["context_node_id"]
    await db_session.delete(row)
    await db_session.commit()
    assert (await send(c, "解除这条来源关联", context_node_id=node, **ctx))["reply"]["status"] == "saved"
    assert (await send(c, "解除这条来源关联", context_node_id=node, **ctx))["reply"]["status"] == "answer"
    kept = await db_session.get(KnowledgeNode, UUID(node))
    assert kept.body == "先核对依赖。" and kept.source_count == 0


@pytest.mark.asyncio
async def test_reading_followup_lives_in_the_exported_book_branch(authenticated_client, db_session, test_user):
    c = authenticated_client
    db_session.add(Goal(user_id=test_user.id, title="Read books", goal_type=GoalType.QUARTERLY, year=2025, quarter=1))
    await db_session.commit()
    await send(c, "建立主题 阅读方法")
    book = await send(c, "在阅读方法下添加书《测试书》")
    book_id = book["reply"]["context_node_id"]
    reading = await send(c, "记录 2025-02-04 08:00–08:45 阅读《测试书》", reply_to_id=None)
    source = reading["reply"]["context_source_id"]
    direct = await send(c, "记一条心得：先用自己的话复述。", reply_to_id=reading["id"])
    preview = await send(c, "从这段工作提炼一条经验", reply_to_id=reading["id"])
    candidate = await send(c, "改成：合上书后画出概念关系。", reply_to_id=preview["id"])
    reflection = await send(c, "保存这条", reply_to_id=candidate["id"])
    for turn in (direct, reflection):
        assert turn["reply"]["status"] == "saved"
        n = (await c.get(f"/api/v1/knowledge/nodes/{turn['reply']['context_node_id']}")).json()
        assert n["source_count"] == 1 and n["source_id"] == source
        assert n["parent_id"] == book_id
    document = await c.get(f"/api/v1/knowledge/nodes/{book_id}/export?scope=branch")
    assert document.status_code == 200
    for body in ("先用自己的话复述。", "合上书后画出概念关系。"):
        assert body in document.text
    loose = await send(c, "记一条心得：独立想法。", reply_to_id=None)
    loose_id = loose["reply"]["context_node_id"]
    node = (await c.get(f"/api/v1/knowledge/nodes/{loose_id}")).json()
    assert node["source_count"] == 0 and node["parent_id"] is None
    moved = await send(c, "把这条心得移到《测试书》", context_node_id=loose_id, reply_to_id=None)
    assert moved["reply"]["status"] == "saved"
    assert (await c.get(f"/api/v1/knowledge/nodes/{loose_id}")).json()["parent_id"] == book_id


@pytest.mark.asyncio
async def test_multiple_source_books_require_explicit_destination_and_work_keeps_its_source(authenticated_client, db_session, test_user):
    c = authenticated_client
    row, ctx = await add_source(db_session, test_user, "Architecture meeting")
    work = await send(c, "记一条经验：先核对验收条件。", reply_to_id=None, **ctx)
    work_id = work["reply"]["context_node_id"]
    detail = (await c.get(f"/api/v1/knowledge/nodes/{work_id}")).json()
    assert detail["source_id"] == str(row.id) and detail["parent_id"] is None
    books = []
    for title in ("研究", "实践"):
        await send(c, f"建立主题 {title}", reply_to_id=None)
        book = await send(c, f"在{title}下添加书《同名》", reply_to_id=None)
        book_id = book["reply"]["context_node_id"]
        books.append(book_id)
        assert (await send(c, "关联这本书与这条记录", context_node_id=book_id, reply_to_id=None, **ctx))["reply"]["status"] == "saved"
    another = await send(c, "记一条经验：共享来源不决定归属。", reply_to_id=None, **ctx)
    extra = (await c.get(f"/api/v1/knowledge/nodes/{another['reply']['context_node_id']}")).json()
    assert extra["source_id"] == str(row.id) and extra["parent_id"] is None
    choice = await send(c, "把这条心得移到《同名》", context_node_id=work_id, reply_to_id=None)
    assert choice["reply"]["status"] == "clarify" and "研究" in choice["reply"]["message"] and "实践" in choice["reply"]["message"]
    selected = [i for i, link in enumerate(choice["reply"]["links"], 1) if books[1] in link["href"]][0]
    moved = await send(c, f"移到第 {selected} 项", reply_to_id=choice["id"])
    assert moved["reply"]["status"] == "saved"
    assert (await c.get(f"/api/v1/knowledge/nodes/{work_id}")).json()["parent_id"] == books[1]


@pytest.mark.asyncio
async def test_spoken_date_and_number_choose_one_owned_source_and_reuse_book(authenticated_client, db_session, test_user):
    c = authenticated_client
    yesterday = journal.local_day(datetime.utcnow()) - timedelta(days=1)
    begin = journal.midnight_utc(yesterday)
    other = User(email="another@example.test", username="another-reader", hashed_password="unused")
    db_session.add(other)
    await db_session.flush()
    originals = []
    for hour in range(8):
        row = DailyActivity(user_id=test_user.id, category="other", note=f"Activity {hour}",
                            start_time=begin + timedelta(hours=hour), end_time=begin + timedelta(hours=hour, minutes=30))
        db_session.add(row)
        originals.append(row)
    for user_id, offset, note in ((other.id, 0, "Other account"), (test_user.id, -1, "Different Beijing day")):
        start = begin + timedelta(hours=offset)
        db_session.add(DailyActivity(user_id=user_id, category="other", note=note, start_time=start,
                                     end_time=start + timedelta(minutes=30)))
    await db_session.commit()
    book = await send(c, "添加书《实践记录》", reply_to_id=None)
    book_id = book["reply"]["context_node_id"]
    await send(c, "关联这本书与这条记录", context_node_id=book_id, context_source_type="activity",
               context_source_id=str(originals[0].id), reply_to_id=None)
    menu = await send(c, "从昨天的工作记录提炼一条经验", reply_to_id=None)
    assert len(menu["reply"]["links"]) == 6 and "下一页" in menu["reply"]["message"]
    next_page = await send(c, "下一页", reply_to_id=menu["id"])
    choices = next_page["reply"]
    assert len(choices["links"]) == 2
    assert str(originals[0].id) in choices["links"][1]["href"]
    assert "00:00–00:30" in choices["message"]
    assert all(word not in (choices["message"] + menu["reply"]["message"])
               for word in ("Other account", "Different Beijing day"))
    assert "最新" in (await send(c, "第一条", reply_to_id=menu["id"]))["reply"]["message"]
    invalid = await send(c, "第九条", reply_to_id=next_page["id"])
    assert invalid["reply"]["status"] == "clarify"
    draft = await send(c, "就选第二条吧", reply_to_id=invalid["id"])
    assert draft["reply"]["context_source_id"] == str(originals[0].id)
    assert draft["reply"]["context_node_id"] == book_id and "具体做法" in draft["reply"]["message"]
    assert (await send(c, "第一条", reply_to_id=next_page["id"]))["reply"]["status"] == "clarify"
    counted = select(func.count()).select_from(KnowledgeNode).where(KnowledgeNode.kind == "insight")
    assert await db_session.scalar(counted) == 0
    revised = await send(c, "先记录假设再验证。", reply_to_id=draft["id"])
    saved = await send(c, "保存这条", reply_to_id=revised["id"])
    assert saved["reply"]["status"] == "saved"
    node = await db_session.get(KnowledgeNode, UUID(saved["reply"]["context_node_id"]))
    assert node.parent_id == UUID(book_id) and node.source_id == originals[0].id
    assert await db_session.scalar(counted) == 1
    assert await db_session.scalar(select(func.count()).select_from(DailyActivity)) == 10


@pytest.mark.asyncio
async def test_dated_choices_recheck_changed_date_and_allow_cancellation(authenticated_client, db_session, test_user):
    c = authenticated_client
    first = datetime(2024, 2, 28, 16)
    row = DailyActivity(user_id=test_user.id, category="other", note="Result: Verified the assumption.",
                        start_time=first, end_time=first + timedelta(minutes=30))
    db_session.add(row)
    await db_session.commit()
    invalid = await send(c, "从2024-02-30的工作记录提炼一条经验", reply_to_id=None)
    assert invalid["reply"]["status"] == "clarify" and not invalid["reply"]["links"]
    menu = await send(c, "Draft a lesson from 2024-02-29 work records", reply_to_id=None)
    assert str(row.id) in menu["reply"]["links"][0]["href"]
    assert "2024-02-29 00:00" in menu["reply"]["message"]
    row.start_time += timedelta(days=1)
    row.end_time += timedelta(days=1)
    await db_session.commit()
    changed = await send(c, "choose 1", reply_to_id=menu["id"])
    assert changed["reply"]["status"] == "clarify" and "date" in changed["reply"]["message"]
    empty = await send(c, "从2024-02-29的工作中提炼一条经验", reply_to_id=None)
    assert not empty["reply"]["links"] and "没有" in empty["reply"]["message"]
    current = await send(c, "从2024-03-01的记录提炼心得", reply_to_id=None)
    assert (await send(c, "取消", reply_to_id=current["id"]))["reply"]["status"] == "answer"
    assert "结束" in (await send(c, "第一条", reply_to_id=current["id"]))["reply"]["message"]
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 0
