import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.session import get_db
from app.main import app
from app.models.goal import Goal, GoalStatus, GoalType
from app.models.journal import GoalReward
from app.models.user import User


async def say(client, text, previous=None, token=None):
    data = {"client_message_id": str(token or uuid4()), "text": text, "reply_to_id": previous}
    response = await client.post("/api/v1/conversation/messages", json=data)
    assert response.status_code == 200, response.text
    return response.json()


def quarter(owner, title, quarter=1, status=GoalStatus.COMPLETED):
    return Goal(user_id=owner.id, goal_type=GoalType.QUARTERLY, year=2025, quarter=quarter,
                title=title, status=status, target_hours=10, accumulated_hours=10)


@pytest.mark.asyncio
async def test_personal_reward_accepts_only_the_selected_completed_goal(authenticated_client, db_session, test_user):
    c = authenticated_client
    other = User(email="other-reward@example.test", username="otherreward", hashed_password="unused")
    db_session.add(other)
    await db_session.flush()
    first, second = quarter(test_user, "Reading"), quarter(test_user, "Reading", 2)
    incomplete = quarter(test_user, "Not explicitly completed", status=GoalStatus.IN_PROGRESS)
    db_session.add_all([first, second, incomplete, quarter(other, "Personal foreign goal")])
    await db_session.commit()
    listed = await say(c, "查看 2025 年可领取奖励的目标")
    body = listed["reply"]["message"]
    assert "2025 Q1 · Reading" in body and "2025 Q2 · Reading" in body
    assert "Not explicitly" not in body and "Personal foreign" not in body
    choice = await say(c, "第二项", listed["id"])
    assert choice["reply"]["status"] == "clarify"
    assert not (await c.get("/api/v1/journal/rewards")).json()
    invalid = await say(c, "奖励：" + "书" * 161, choice["id"])
    assert invalid["reply"]["status"] == "clarify"
    token, text = uuid4(), "奖励：逛一次书店；成果：收集了三份笔记。"
    saved = await say(c, text, invalid["id"], token)
    assert saved["reply"]["status"] == "saved"
    assert (await say(c, text, invalid["id"], token))["id"] == saved["id"]
    rewards = (await c.get("/api/v1/journal/rewards?year=2025")).json()
    assert len(rewards) == 1 and rewards[0]["goal_id"] == str(second.id)
    assert rewards[0]["reward"] == "逛一次书店" and rewards[0]["outcome"] == "收集了三份笔记。"
    history = await say(c, "查看2025年的完成奖励")
    assert "逛一次书店" in history["reply"]["message"]
    assert "Q2" not in (await say(c, "Show reward-eligible goals for 2025"))["reply"]["message"]
    await db_session.refresh(incomplete)
    assert incomplete.status == GoalStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_reward_rechecks_other_device_changes_and_honors_cancel(authenticated_client, db_session, test_user):
    c = authenticated_client
    goal = quarter(test_user, "One book")
    db_session.add(goal)
    await db_session.commit()

    async def choose():
        menu = await say(c, "Show reward-eligible goals for 2025")
        return await say(c, "Choose 1", menu["id"])

    first = await choose()
    goal.status = GoalStatus.IN_PROGRESS
    await db_session.commit()
    changed = await say(c, "Reward: Visit a bookshop", first["id"])
    assert changed["reply"]["status"] == "clarify" and "changed" in changed["reply"]["message"]
    goal.status = GoalStatus.COMPLETED
    await db_session.commit()
    cancelled = await choose()
    assert (await say(c, "Cancel", cancelled["id"]))["reply"]["status"] == "answer"
    assert (await say(c, "Reward: Old selection", cancelled["id"]))["reply"]["status"] == "clarify"
    assert (await say(c, "Reward: No selection"))["reply"]["status"] == "clarify"
    assert await db_session.scalar(select(func.count()).select_from(GoalReward)) == 0
    final = await choose()
    previously = await c.put(f"/api/v1/journal/rewards/{goal.id}", json={"reward": "Afternoon off", "outcome": "Done"})
    assert previously.status_code == 200
    same = await say(c, "Reward: Different request", final["id"])
    assert same["reply"]["status"] == "answer" and "Afternoon off" in same["reply"]["message"]
    assert "Different request" not in same["reply"]["message"]
    assert await db_session.scalar(select(func.count()).select_from(GoalReward)) == 1


@pytest.mark.asyncio
async def test_simultaneous_chat_and_goal_page_return_one_actual_reward(authenticated_client, async_engine, db_session, test_user):
    c = authenticated_client
    goal = quarter(test_user, "Complete the reading notes")
    db_session.add(goal)
    await db_session.commit()
    menu = await say(c, "Show reward-eligible goals for 2025")
    picks = [await say(c, "Pick 1", menu["id"]) for _ in range(2)]
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)

    async def independent_session():
        async with sessions() as session:
            yield session

    previous = app.dependency_overrides[get_db]
    app.dependency_overrides[get_db] = independent_session
    try:
        first, second, page = await asyncio.gather(
            say(c, "Reward: An evening off", picks[0]["id"]),
            say(c, "Reward: A library visit", picks[1]["id"]),
            c.put(f"/api/v1/journal/rewards/{goal.id}", json={"reward": "A long walk"}),
        )
    finally:
        app.dependency_overrides[get_db] = previous
    assert page.status_code == 200
    actual = page.json()["reward"]
    assert actual in {"An evening off", "A library visit", "A long walk"}
    assert all(actual in entry["reply"]["message"] for entry in (first, second))
    saves = sum(entry["reply"]["status"] == "saved" for entry in (first, second))
    assert saves == int(actual != "A long walk")
    assert await db_session.scalar(select(func.count()).select_from(GoalReward)) == 1
