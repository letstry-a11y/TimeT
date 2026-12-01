from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.models.journal import DailyActivity, ReviewSnapshot
from app.services.conversation_reviews import review_request
from app.services.journal import local_day, midnight_utc, period_window


async def say(client, text, *, reply=None, message_id=None):
    response = await client.post("/api/v1/conversation/messages", json={
        "client_message_id": str(message_id or uuid4()), "text": text, "reply_to_id": reply,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("text, expected", [
    ("看上周复盘", ("week", date(2025, 12, 28), False, False)),
    ("上个月的总结", ("month", date(2025, 12, 31), False, False)),
    ("归档本季度复盘", ("quarter", date(2026, 1, 1), False, True)),
    ("查看去年复盘", ("year", date(2025, 12, 31), False, False)),
    ("查看上一个五年周期复盘", ("five_year", date(2025, 12, 31), False, False)),
    ("Save the previous quarter review", ("quarter", date(2025, 12, 31), True, True)),
    ("Review the five-year period of 2024-01-01", ("five_year", date(2024, 1, 1), True, False)),
    ("2025年第三季度复盘", ("quarter", date(2025, 7, 1), False, False)),
    ("2025年11月复盘", ("month", date(2025, 11, 1), False, False)),
    ("查看 2025-12-01 所在周的复盘", ("week", date(2025, 12, 1), False, False)),
    ("查看 2025-13-01 所在周的复盘", None),
    ("本周的目标", None),
    ("过去五年", None),
])
def test_periods_and_bounds(text, expected):
    assert review_request(text, date(2026, 1, 1)) == expected


@pytest.mark.asyncio
async def test_edit_confirm_replay_and_read_saved_version(authenticated_client, db_session):
    c = authenticated_client
    async def count():
        return await db_session.scalar(select(func.count(ReviewSnapshot.id)))

    preview = await say(c, "2025年第四季度复盘")
    assert preview["reply"]["status"] == "answer" and "新登记 0 本书" in preview["reply"]["message"]
    assert await count() == 0
    reflection = await say(c, "反思：练习时先关掉通知。", reply=preview["id"])
    step = await say(c, "下一步：周三重读第一章。", reply=reflection["id"])
    stale = await say(c, "确认归档", reply=reflection["id"])
    assert stale["reply"]["status"] == "clarify" and await count() == 0
    message_id = uuid4()
    saved = await say(c, "确认归档", reply=step["id"], message_id=message_id)
    replay = await say(c, "确认归档", reply=step["id"], message_id=message_id)
    assert saved == replay and saved["reply"]["status"] == "saved" and await count() == 1
    archive_id = saved["reply"]["links"][0]["href"].split("=")[-1]
    body = (await c.get("/api/v1/journal/archives/" + archive_id)).json()
    assert body["start"] == "2025-10-01" and body["reflection"] == "练习时先关掉通知。"
    assert body["next_step"] == "周三重读第一章。" and body["version"] == 1
    fresh = await say(c, "查看 2025-11-01 所在季度的复盘")
    assert any(archive_id in link["href"] for link in fresh["reply"]["links"])
    same = await say(c, "确认归档", reply=fresh["id"])
    assert same["reply"]["links"] == saved["reply"]["links"] and await count() == 1


@pytest.mark.asyncio
async def test_preview_rejects_changed_facts_and_cancellation(authenticated_client, db_session, test_user):
    c = authenticated_client
    old = await say(c, "archive the week of 2025-01-03")
    assert old["reply"]["status"] == "clarify"
    db_session.add(DailyActivity(user_id=test_user.id, category="daily", note="Break",
                                 start_time=datetime(2025, 1, 2, 2), end_time=datetime(2025, 1, 2, 2, 30)))
    await db_session.commit()
    stale = await say(c, "Confirm archive", reply=old["id"])
    assert stale["reply"]["status"] == "clarify" and "changed" in stale["reply"]["message"]
    fresh = await say(c, "review the week of 2025-01-03")
    assert "30 minutes" in fresh["reply"]["message"] and "Daily activities" in fresh["reply"]["message"]
    assert (await say(c, "cancel archive", reply=fresh["id"]))["reply"]["status"] == "answer"
    assert (await say(c, "confirm archive", reply=fresh["id"]))["reply"]["status"] == "clarify"
    assert (await say(c, "confirm archive"))["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count(ReviewSnapshot.id))) == 0

@pytest.mark.asyncio
async def test_knowledge_added_this_week_can_come_from_last_weeks_work(authenticated_client, db_session, test_user):
    c = authenticated_client
    this_week, _ = period_window("week", local_day(datetime.utcnow()))
    stamp = midnight_utc(this_week - timedelta(days=2)) + timedelta(hours=10)
    source = DailyActivity(user_id=test_user.id, category="daily", note="Discuss how to review the project",
                           start_time=stamp, end_time=stamp + timedelta(minutes=30))
    db_session.add(source)
    await db_session.commit()
    insight_id = uuid4()
    response = await c.put(f"/api/v1/knowledge/nodes/{insight_id}", json={
        "kind": "insight", "title": "State the acceptance criteria", "source_type": "activity",
        "source_id": str(source.id),
    })
    assert response.status_code == 200, response.text
    for question, basis in (("这周新写了哪些心得？", "added"), ("上周的工作后来留下了哪些经验？", "source"),
                            ("Which insights came from my work last week?", "source")):
        answer = (await say(c, question))["reply"]
        assert answer["status"] == "answer" and "State the acceptance criteria" in answer["message"]
        assert all(f"period_basis={basis}" in link["href"] and "kind=insight" in link["href"] for link in answer["links"])
    unrelated = (await say(c, "上周新增了哪些心得？"))["reply"]
    assert unrelated["status"] == "answer" and "State the acceptance criteria" not in unrelated["message"]
    assert await db_session.scalar(select(func.count(ReviewSnapshot.id))) == 0
