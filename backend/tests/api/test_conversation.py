"""Exercise the production conversation routes against throwaway, account-scoped data."""
import asyncio
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.security import create_access_token
from app.models.conversation import ConversationMessage
from app.models.goal import Goal, GoalType
from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.time_log import TimeLog, TimeLogStatus
from app.models.user import User
from app.schemas.conversation import MessageIn
from app.services import conversation

URL = "/api/v1/conversation/messages"


async def say(client, text, *, msg_id=None, **context):
    response = await client.post(URL, json=dict(client_message_id=str(msg_id or uuid4()), text=text, **context))
    assert response.status_code == 200, response.text
    return response.json()


def add_goal(db, owner, title="Read English Books Consistently"):
    goal = Goal(user_id=owner.id, goal_type=GoalType.QUARTERLY, title=title, year=2025, quarter=1, target_hours=10)
    db.add(goal)
    return goal


@pytest.mark.asyncio
async def test_authenticated_commands_hierarchy_and_retry(authenticated_client, db_session):
    client = authenticated_client
    request = uuid4()
    topic = await say(client, "建立主题 系统设计", msg_id=request)
    assert topic == await say(client, "建立主题 系统设计", msg_id=request)
    assert topic["created_at"].endswith("Z")
    assert topic["reply"]["status"] == "saved"
    conflict = await client.post(URL, json={"client_message_id": str(request), "text": "建立主题 项目管理"})
    assert conflict.status_code == 409

    topic_id = topic["reply"]["context_node_id"]
    book = await say(client, "在系统设计下添加书《设计数据密集型应用》")
    book_id = book["reply"]["context_node_id"]
    assert book["reply"]["links"][0]["href"] == f"/knowledge?node={book_id}"
    assert str((await db_session.get(KnowledgeNode, UUID(book_id))).parent_id) == topic_id
    assert (await say(client, "在系统设计下添加书《设计数据密集型应用》"))["reply"]["status"] == "answer"
    assert (await say(client, "把《设计数据密集型应用》标为在读"))["reply"]["status"] == "saved"
    assert "在读" in (await say(client, "这本书的状态是什么？"))["reply"]["message"]
    note = await say(client, "我的经验是：\n先量化读写比例，再选方案。", context_node_id=book_id)
    node = await db_session.get(KnowledgeNode, UUID(note["reply"]["context_node_id"]))
    assert node.body == "先量化读写比例，再选方案。"
    assert str(node.parent_id) == book_id
    assert "在读" in (await say(client, "查看书架"))["reply"]["message"]
    assert "系统设计" in (await say(client, "列出主题"))["reply"]["message"]
    assert len((await say(client, "搜索知识：量化"))["reply"]["links"]) == 1

    latest = (await client.get(URL, params={"limit": 3})).json()
    assert latest["has_more"]
    ids = [item["id"] for item in latest["items"]]
    assert ids == sorted(ids)
    older = (await client.get(URL, params={"before": ids[0], "limit": 30})).json()
    assert older["items"][0] == topic
    assert older["items"][-1]["id"] < ids[0]
    assert not older["has_more"]


@pytest.mark.asyncio
async def test_ambiguous_and_conditional_commands_do_not_write(authenticated_client, db_session):
    client = authenticated_client
    for t in ("数据库", "架构"):
        await say(client, f"建立主题 {t}")
        await say(client, f"在{t}下添加书《分布式系统》")
    ambiguous = await say(client, "把《分布式系统》标为已读")
    assert ambiguous["reply"]["status"] == "clarify"
    assert len(ambiguous["reply"]["links"]) == 2
    for text in ("把《分布式系统》标为已读？", "不要把《分布式系统》标为已读", "添加书《第一本》《第二本》", "介绍一下作者"):
        assert (await say(client, text))["reply"]["status"] == "clarify"
    assert set(await db_session.scalars(select(KnowledgeNode.book_status).where(KnowledgeNode.kind == "book"))) == {"to_read"}
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 4


@pytest.mark.asyncio
async def test_source_bound_insight_and_account_isolation(authenticated_client, db_session, test_user):
    client = authenticated_client
    activity = DailyActivity(user_id=test_user.id, category="other", note="Design review",
                             start_time=datetime(2025, 2, 4, 0), end_time=datetime(2025, 2, 4, 1))
    db_session.add(activity)
    other = User(email="other@example.test", username="other", hashed_password="unused")
    db_session.add(other)
    await db_session.commit()
    source = {"context_source_type": "activity", "context_source_id": str(activity.id)}
    turn = await say(client, "记一条经验：先明确接口。", **source)
    node_id = turn["reply"]["context_node_id"]
    link = await db_session.get(KnowledgeSource, (UUID(node_id), "activity", activity.id))
    assert link is not None
    another = await say(client, "从2025-02-04 08:00–09:00 的工作中提炼一条心得：先写验收条件。")
    assert another["reply"]["status"] == "saved"
    assert await db_session.get(KnowledgeSource, (UUID(another["reply"]["context_node_id"]), "activity", activity.id))

    client.headers["Authorization"] = f"Bearer {create_access_token(data={'sub': str(other.id)})}"
    assert (await client.get(URL)).json() == {"items": [], "has_more": False}
    assert (await say(client, "记一条经验：a", **source))["reply"]["status"] == "clarify"
    assert (await say(client, "记一条经验：b", context_node_id=node_id))["reply"]["status"] == "clarify"
    own = await say(client, "建立主题 自己的主题", msg_id=turn["client_message_id"])
    assert own["reply"]["status"] == "saved"
    assert (await say(client, "搜索知识：接口"))["reply"]["links"] == []
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode).where(KnowledgeNode.user_id == other.id)) == 1


@pytest.mark.asyncio
async def test_time_receipt_completion_correction_and_pending_source(authenticated_client, db_session, test_user):
    client = authenticated_client
    goal = add_goal(db_session, test_user)
    await db_session.commit()
    actual = await say(client, "记录 2025-02-04 08:00–08:45 阅读")
    assert actual["reply"]["status"] == "saved"
    assert "45 分钟" in actual["reply"]["message"]
    assert (await say(client, "记录 2025-02-04 08:00–08:45 reading"))["reply"]["status"] == "answer"
    assert (await say(client, "记录 2025-02-04 08:40–08:50 reading"))["reply"]["status"] == "clarify"
    planned = await say(client, "计划 2025-02-04 12:00–12:45 阅读")
    assert planned["reply"]["status"] == "saved"
    plan_id = planned["reply"]["context_source_id"]
    ctx = dict(context_source_type="timelog", context_source_id=plan_id)
    assert (await say(client, "我的心得是计划尚未完成", **ctx))["reply"]["status"] == "clarify"
    await db_session.refresh(goal)
    assert float(goal.accumulated_hours) == .75
    await say(client, "查找2025-02-04 12:00–12:45的记录")
    confirm = await say(client, "计划已完成，实际12:00–12:30")
    assert confirm["reply"]["status"] == "saved"
    assert confirm["reply"]["context_source_id"] == plan_id
    row = await db_session.get(TimeLog, UUID(plan_id))
    assert row.status == TimeLogStatus.COMPLETED
    await db_session.refresh(goal)
    assert float(goal.accumulated_hours) == 1.25
    assert (await say(client, "更正时段为12:00–12:15", **ctx))["reply"]["status"] == "saved"
    await db_session.refresh(goal)
    assert float(goal.accumulated_hours) == 1
    assert (await say(client, "记一条经验：先理解术语", **ctx))["reply"]["status"] == "saved"
    assert await db_session.scalar(select(func.count()).select_from(TimeLog)) == 2


@pytest.mark.asyncio
async def test_time_goal_choice_and_day_queries(authenticated_client, db_session, test_user):
    client = authenticated_client
    for title in ("Reading discovery", "Reading notes", "Practice English Regularly"):
        add_goal(db_session, test_user, title)
    await db_session.commit()
    choice = await say(client, "记录 2025-02-04 08:00-08:45 reading")
    assert choice["reply"]["status"] == "clarify"
    assert "Reading notes" in choice["reply"]["message"]
    picked = await say(client, "归到「Reading notes」")
    assert picked["reply"]["status"] == "saved"
    en = await say(client, "2025-02-04 09：00-09：30 学英语")
    assert en["reply"]["status"] == "saved"
    assert "English study" in en["reply"]["message"]
    for query, href in (("查看今天的记录", "/dashboard?day="), ("查看本周目标", "/deliverables?kind=week"),
                        ("本周复盘", "/reviews?kind=week")):
        result = (await say(client, query))["reply"]
        assert result["status"] == "answer"
        assert any(link["href"].startswith(href) for link in result["links"])
    assert (await say(client, "记录 2025-02-30 08:00-08:45 reading"))["reply"]["status"] == "clarify"
    assert (await say(client, "记录 2025-02-04 08:45-08:00 reading"))["reply"]["status"] == "clarify"


@pytest.mark.asyncio
async def test_unauthed_invalid_input_and_scope(client, test_user, auth_headers):
    assert (await client.get(URL)).status_code == 401
    for extra in ({"text": "   "}, {"context_source_type": "timelog"}, {"user_id": str(test_user.id)},
                  {"context_source_type": "bogus", "context_source_id": str(uuid4())}, {"text": "x" * 4001}):
        response = await client.post(URL, headers=auth_headers, json={"client_message_id": str(uuid4()), "text": "查看书架", **extra})
        assert response.status_code == 422
    assert (await client.get(URL, headers=auth_headers, params={"limit": 0})).status_code == 422


@pytest.mark.asyncio
async def test_concurrent_replay_and_transaction_rollback(db_session, async_engine, test_user, monkeypatch):
    goal = add_goal(db_session, test_user)
    await db_session.commit()
    factory = async_sessionmaker(async_engine, expire_on_commit=False)
    request = MessageIn(client_message_id=uuid4(), text="记录 2025-02-04 08:00–08:45 reading")

    async def do_send():
        async with factory() as session:
            return await conversation.send(session, test_user, request)
    first, second = await asyncio.gather(do_send(), do_send())
    assert first == second
    assert await db_session.scalar(select(func.count()).select_from(TimeLog)) == 1
    assert await db_session.scalar(select(func.count()).select_from(ConversationMessage)) == 1

    async def fail_receipt():
        raise RuntimeError("simulated write failure")
    monkeypatch.setattr(db_session, "flush", fail_receipt)
    with pytest.raises(RuntimeError, match="simulated write failure"):
        await conversation.send(db_session, test_user, MessageIn(client_message_id=uuid4(), text="记录 2025-02-04 10:00–11:00 reading"))
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(TimeLog)) == 1
        assert await session.scalar(select(func.count()).select_from(ConversationMessage)) == 1
        assert float(await session.scalar(select(Goal.accumulated_hours))) == .75
