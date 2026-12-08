from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.models.conversation import ConversationMessage
from app.models.goal import Goal, GoalType
from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode
from app.models.time_log import TimeLog, TimeLogStatus
from app.services import journal

URL = "/api/v1/conversation/messages"


async def send(client, text, **context):
    response = await client.post(URL, json={"client_message_id": str(uuid4()), "text": text, **context})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_independent_tabs_target_the_visible_turn(authenticated_client, db_session, test_user):
    c = authenticated_client
    db_session.add(Goal(user_id=test_user.id, title="Reading", goal_type=GoalType.QUARTERLY, year=2025, quarter=1))
    await db_session.commit()
    mobile = await send(c, "计划 2025-02-04 09:00–09:45 阅读", reply_to_id=None)
    desktop = await send(c, "计划 2025-02-04 12:00–12:45 阅读", reply_to_id=None)
    m_id = UUID(mobile["reply"]["context_source_id"])
    d_id = UUID(desktop["reply"]["context_source_id"])

    for ref in (None, max(mobile["id"], desktop["id"]) + 1000000):
        assert (await send(c, "计划已完成", reply_to_id=ref))["reply"]["status"] == "clarify"
    confirmed = await send(c, "计划已完成", reply_to_id=mobile["id"])
    assert confirmed["reply"]["status"] == "saved"
    assert (await db_session.get(TimeLog, m_id)).status == TimeLogStatus.COMPLETED
    assert (await db_session.get(TimeLog, d_id)).status == TimeLogStatus.PENDING
    conflicting = await send(c, "完成了", reply_to_id=mobile["id"], context_source_type="timelog",
                             context_source_id=str(d_id))
    assert conflicting["reply"]["status"] == "clarify"
    message = await db_session.get(ConversationMessage, desktop["id"])
    message.created_at = datetime.utcnow() - timedelta(hours=13)
    await db_session.commit()
    assert (await send(c, "计划已完成", reply_to_id=desktop["id"]))["reply"]["status"] == "clarify"
    assert (await db_session.get(TimeLog, d_id)).status == TimeLogStatus.PENDING


@pytest.mark.asyncio
async def test_selected_knowledge_details_edits_and_archive(authenticated_client, db_session):
    c = authenticated_client
    branch = await send(c, "建立主题 系统设计")
    b = await send(c, "在系统设计下添加书《方法》")
    note = await send(c, "记一条心得：先定义问题与核心目标。", context_node_id=b["reply"]["context_node_id"])
    current = dict(context_node_id=note["reply"]["context_node_id"], reply_to_id=None)
    assert "先定义问题" in (await send(c, "查看当前条目的正文", **current))["reply"]["message"]
    assert (await send(c, "把这条心得的正文改为先定义目标。", **current))["reply"]["status"] == "saved"
    assert (await send(c, "把这个条目改名为「定义目标」", **current))["reply"]["status"] == "saved"
    assert (await send(c, "把这个条目移动到「系统设计」下", **current))["reply"]["status"] == "saved"
    data = await db_session.get(KnowledgeNode, UUID(current["context_node_id"]))
    assert str(data.parent_id) == branch["reply"]["context_node_id"]
    assert data.title == "定义目标" and data.body == "先定义目标。"
    assert (await send(c, "归档这条心得", **current))["reply"]["status"] == "saved"
    assert (await send(c, "恢复这条心得", **current))["reply"]["status"] == "saved"
    assert (await send(c, "查看主题「系统设计」"))["reply"]["status"] == "answer"
    assert (await send(c, "归档这个主题", context_node_id=branch["reply"]["context_node_id"]))["reply"]["status"] == "clarify"


@pytest.mark.asyncio
async def test_english_quick_actions_provenance_and_timestamp_links(authenticated_client, db_session, test_user):
    c = authenticated_client
    day = journal.local_day(datetime.utcnow())
    start = journal.midnight_utc(day)
    activity = DailyActivity(user_id=test_user.id, category="other", note="Review", start_time=start,
                             end_time=start + timedelta(minutes=15))
    earlier = DailyActivity(user_id=test_user.id, category="other", note="Design review",
                            start_time=start - timedelta(hours=2), end_time=start - timedelta(hours=1))
    db_session.add_all([activity, earlier])
    await db_session.commit()
    day_turn = await send(c, "Show today’s records")
    assert "recorded minutes" in day_turn["reply"]["message"]
    assert f"/dashboard?day={day}#entry-{activity.id}" in [x["href"] for x in day_turn["reply"]["links"]]
    topic = await send(c, "Create a topic: Engineering")
    book = await send(c, "Add a book: Designing Systems", context_node_id=topic["reply"]["context_node_id"])
    assert "Saved the book" in book["reply"]["message"]
    assert "is marked reading" in (await send(c, 'Mark "Designing Systems" as reading'))["reply"]["message"]
    assert "Designing Systems · Reading" in (await send(c, "Show my bookshelf"))["reply"]["message"]
    assert len((await send(c, "Search topics: Engineering"))["reply"]["links"]) == 1
    s = await send(c, "Save a lesson: Keep acceptance criteria visible.",
                   context_source_type="activity", context_source_id=str(earlier.id))
    assert s["reply"]["status"] == "saved" and "original time record" in s["reply"]["message"]
    assert (await db_session.get(KnowledgeNode, UUID(s["reply"]["context_node_id"]))).body == "Keep acceptance criteria visible."


@pytest.mark.asyncio
async def test_spoken_beijing_intervals_and_ambiguous_hours(authenticated_client, db_session, test_user):
    c = authenticated_client
    for title in ("Reading", "Fitness"):
        db_session.add(Goal(user_id=test_user.id, title=title, goal_type=GoalType.QUARTERLY, year=2025, quarter=1))
    await db_session.commit()
    for text, interval in (("记录 2025-02-04 早上八点到八点四十五，我读书", "08:00–08:45"),
                           ("2025-02-04 下午两点到四点半，打羽毛球", "14:00–16:30")):
        reply = (await send(c, text))["reply"]
        assert reply["status"] == "saved", reply
        assert interval in reply["message"]
    assert (await send(c, "2025-02-04 八点到九点阅读"))["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(TimeLog)) == 2


@pytest.mark.asyncio
async def test_old_plan_times_and_old_item_edits_require_a_new_confirmation(authenticated_client, db_session, test_user):
    c = authenticated_client
    db_session.add(Goal(user_id=test_user.id, title="Reading", goal_type=GoalType.QUARTERLY, year=2025, quarter=1))
    await db_session.commit()
    plan = await send(c, "计划 2025-02-04 09:00–09:45 阅读", reply_to_id=None)
    record_id = plan["reply"]["context_source_id"]
    await send(c, "更正时段为10:00–10:30", context_source_type="timelog", context_source_id=record_id, reply_to_id=None)
    stale = await send(c, "完成了", reply_to_id=plan["id"])
    assert stale["reply"]["status"] == "clarify" and "10:00–10:30" in stale["reply"]["message"]
    assert (await db_session.get(TimeLog, UUID(record_id))).status == TimeLogStatus.PENDING
    confirmed = await send(c, "完成了", reply_to_id=stale["id"])
    assert confirmed["reply"]["status"] == "saved"
    book = await send(c, "添加书《方法》", reply_to_id=None)
    node = book["reply"]["context_node_id"]
    await send(c, "把这本书改名为新版方法", context_node_id=node, reply_to_id=None)
    old = await send(c, "把这本书改名为旧设备名称", reply_to_id=book["id"])
    assert old["reply"]["status"] == "clarify" and "新版方法" in old["reply"]["message"]
    assert (await db_session.get(KnowledgeNode, UUID(node))).title == "新版方法"


@pytest.mark.asyncio
async def test_batch_commit_or_rollback_and_date_inheritance(authenticated_client, db_session, test_user):
    c = authenticated_client
    goal = Goal(user_id=test_user.id, title="Reading", goal_type=GoalType.QUARTERLY, year=2025, quarter=1)
    db_session.add(goal)
    await db_session.commit()
    turn = await send(c, "记录 2025-02-04 08:00–08:45 阅读，09:00–09:30 阅读")
    assert turn["reply"]["status"] == "saved"
    assert "45 分钟" in turn["reply"]["message"] and "30 分钟" in turn["reply"]["message"]
    assert len(turn["reply"]["links"]) == 2
    await db_session.refresh(goal)
    assert float(goal.accumulated_hours) == 1.25
    for command in ("2025-02-04 10:00–11:00 阅读，11:30–12:45 健身",
                    "2025-02-04 10:00–11:00 阅读，08:15–08:45 阅读"):
        failed = await send(c, command)
        assert failed["reply"]["status"] == "clarify" and "第 2 段" in failed["reply"]["message"]
        assert await db_session.scalar(select(func.count()).select_from(TimeLog)) == 2
        await db_session.refresh(goal)
        assert float(goal.accumulated_hours) == 1.25
    plans = await send(c, "计划 2025-02-04 13:00–13:45 阅读；14:00–14:30 阅读")
    assert plans["reply"]["status"] == "saved" and "计划" in plans["reply"]["message"]
    assert plans["reply"]["context_source_id"] is None
    assert [link["href"] for link in plans["reply"]["links"]].count("/dashboard") == 1
    await db_session.refresh(goal)
    assert float(goal.accumulated_hours) == 1.25
