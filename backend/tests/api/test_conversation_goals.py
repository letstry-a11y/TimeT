from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.models.deliverable import Deliverable
from app.models.goal import Goal, GoalType
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.task import Task, TaskStatus
from app.models.time_log import TimeLog
from app.services import journal

URL = "/api/v1/conversation/messages"


async def send(client, text, **extra):
    response = await client.post(URL, json={"client_message_id": str(uuid4()), "text": text, **extra})
    assert response.status_code == 200, response.text
    return response.json()["reply"]


async def current_goal(db, owner):
    today = journal.local_day(datetime.utcnow())
    q = Goal(user_id=owner.id, title="Advance Technical Capabilities", year=today.year,
             quarter=(today.month - 1) // 3 + 1, goal_type=GoalType.QUARTERLY)
    db.add(q)
    await db.commit()
    return q


@pytest.mark.asyncio
async def test_draft_weekly_goal_and_evidence(authenticated_client, db_session, test_user):
    client = authenticated_client
    goal = await current_goal(db_session, test_user)
    reply = await send(client, "新建本周目标")
    assert reply["status"] == "clarify" and "英文标题" in reply["message"]
    assert (await send(client, "英文标题：Send the comparison table"))["status"] == "clarify"
    reply = await send(client, "季度目标：技术")
    assert "验收" in reply["message"]
    assert await db_session.scalar(select(func.count()).select_from(Deliverable)) == 0
    reply = await send(client, "验收：对照表已发送")
    assert reply["status"] == "saved"
    assert "The comparison table has been sent" in reply["message"]
    goal_link = reply["links"][0]["href"]
    task_id = UUID(goal_link.split("#task-")[1])
    row = await db_session.get(Task, task_id)
    assert row.goal_id == goal.id and row.status == TaskStatus.TODO

    reply = await send(client, "更新周目标「Send the comparison table」，进展：已完成初稿")
    assert reply["status"] == "saved"
    assert (await db_session.get(Deliverable, task_id)).progress_note == "The first draft is complete"
    await db_session.refresh(row)
    assert row.status == TaskStatus.IN_PROGRESS
    for command in ("完成周目标「Send the comparison table」", "证据：Done", "证据：Not yet sent"):
        reply = await send(client, command)
        assert reply["status"] == "clarify"
        assert "证据" in reply["message"]
    reply = await send(client, "证据：Sent the comparison table to the US reviewers by email.")
    assert reply["status"] == "saved"
    assert reply["links"][0]["href"] == goal_link
    await db_session.refresh(row)
    assert row.status == TaskStatus.DONE
    assert (await send(client, "查看本周目标"))["message"].endswith("（已完成）")
    detail = (await client.get(f"/api/v1/deliverables/{task_id}")).json()
    assert detail["history"][-1]["changes"]["progress_note"]["after"].startswith("Sent the comparison")


@pytest.mark.asyncio
async def test_single_turn_month_goal_and_cancel_draft(authenticated_client, db_session, test_user):
    client = authenticated_client
    await current_goal(db_session, test_user)
    text = "建立月度目标：Publish an article；季度目标：Advance Technical Capabilities；验收：Article is published"
    new = await send(client, text)
    assert new["status"] == "saved" and "kind=month" in new["links"][0]["href"]
    assert (await send(client, text))["status"] == "answer"
    assert (await send(client, text.replace("Article is published", "Reviewer approval received")))["status"] == "clarify"
    missing = await send(client, "创建周目标：Send report；季度目标：技术；验收：初版待经理核对")
    assert missing["status"] == "clarify" and "英文" in missing["message"]
    assert (await send(client, "取消草稿"))["status"] == "answer"
    assert (await send(client, "验收：Approved."))["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(Deliverable)) == 1


@pytest.mark.asyncio
async def test_reading_named_book_links_time_only(authenticated_client, db_session, test_user):
    client = authenticated_client
    db_session.add(Goal(user_id=test_user.id, title="Read English Books", year=2025, quarter=1,
                        goal_type=GoalType.QUARTERLY, target_hours=10))
    await db_session.commit()
    book = await send(client, "添加书《时间管理》")
    book_id = UUID(book["context_node_id"])
    turn = await send(client, "2025-02-04 8:00–8:45 读《时间管理》")
    assert turn["status"] == "saved"
    assert "已关联书架" in turn["message"]
    source = UUID(turn["context_source_id"])
    assert await db_session.get(KnowledgeSource, (book_id, "timelog", source))
    node = await db_session.get(KnowledgeNode, book_id)
    assert node.book_status == "to_read" and node.source_count == 1
    duplicate = await send(client, "2025-02-04 8:00–8:45 读《时间管理》")
    assert duplicate["status"] == "answer"
    assert await db_session.scalar(select(func.count()).select_from(TimeLog)) == 1
    unknown = await send(client, "2025-02-04 9:00–9:30 阅读《另一部》")
    assert unknown["status"] == "saved" and "暂无" in unknown["message"]
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == 1


@pytest.mark.asyncio
async def test_cancelled_goal_draft_and_changed_acceptance_require_a_fresh_reply(authenticated_client, db_session, test_user):
    c = authenticated_client
    await current_goal(db_session, test_user)
    async def turn(text, **context):
        payload = {"text": text, "client_message_id": str(uuid4()), **context}
        return (await c.post(URL, json=payload)).json()
    draft = await turn("新建周目标：Send table；季度目标：技术")
    await turn("取消草稿", reply_to_id=draft["id"])
    assert (await turn("验收：Sent.", reply_to_id=draft["id"]))["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(Deliverable)) == 0

    goal = await turn("新建周目标：Send table；季度目标：技术；验收：Sent to the reviewers")
    id = goal["reply"]["links"][0]["href"].split("#task-")[1]
    prompt = await turn("完成周目标「Send table」")
    patch = await c.patch(f"/api/v1/deliverables/{id}", json={"version": 1, "request_id": str(uuid4()),
                          "acceptance": "Reviewers have confirmed receipt"})
    assert patch.status_code == 200
    changed = await turn("证据：Sent the table to reviewers.", reply_to_id=prompt["id"])
    assert changed["reply"]["status"] == "clarify" and "confirmed receipt" in changed["reply"]["message"]
    assert (await c.get(f"/api/v1/deliverables/{id}")).json()["status"] == "todo"
    confirmed = await turn("证据：Reviewers confirmed receipt by email.", reply_to_id=changed["id"])
    assert confirmed["reply"]["status"] == "saved"
