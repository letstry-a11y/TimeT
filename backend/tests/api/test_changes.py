from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.security import create_access_token
from app.models.goal import Goal, GoalType
from app.models.user import User

CHANGES = "/api/v1/changes"
CHAT = "/api/v1/conversation/messages"


async def version(client):
    response = await client.get(CHANGES)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


@pytest.mark.asyncio
async def test_account_invalidation_and_external_agent_writes(client, test_user, db_session, auth_headers, monkeypatch):
    assert (await client.get(CHANGES)).status_code == 401
    client.headers.update(auth_headers)
    baseline = await version(client)
    assert baseline["generation"]
    assert baseline == await version(client)
    assert set(baseline["versions"]) == {"time", "goals", "knowledge", "conversation", "reviews"}

    other = User(username="separate", email="separate-changes@example.test", hashed_password="test")
    db_session.add(other)
    await db_session.commit()
    other_token = create_access_token(data={"sub": str(other.id)})
    other_before = (await client.get(CHANGES, headers={"Authorization": f"Bearer {other_token}"})).json()
    # This follows the very same authenticated API used by an external agent.
    monkeypatch.setattr(settings, "HERMES_USER_EMAIL", test_user.email)
    monkeypatch.setattr(settings, "HERMES_API_KEY", "changes-test-disposable-key")
    node = f"/api/v1/knowledge/nodes/{uuid4()}"
    body = {"kind": "topic", "title": "Design"}
    written = await client.put(node, json=body, headers={"X-API-Key": "changes-test-disposable-key", "Authorization": "Bearer invalid"})
    assert written.status_code in (200, 201), written.text
    after = await version(client)
    assert after["versions"] == {**baseline["versions"], "knowledge": baseline["versions"]["knowledge"] + 1,
                                 "reviews": baseline["versions"]["reviews"] + 1}
    assert (await client.get(CHANGES, headers={"Authorization": f"Bearer {other_token}"})).json() == other_before
    assert (await client.put(node, json=body)).status_code in (200, 201)
    assert await version(client) == after
    assert (await client.put(node, json={"kind": "topic", "title": "Wrong request"})).status_code == 409
    assert await version(client) == after

    request = {"client_message_id": str(uuid4()), "text": "查看书架"}
    assert (await client.post(CHAT, json=request)).status_code == 200
    read_turn = await version(client)
    assert read_turn["versions"] == {**after["versions"], "conversation": after["versions"]["conversation"] + 1}
    assert (await client.post(CHAT, json=request)).status_code == 200
    assert await version(client) == read_turn


@pytest.mark.asyncio
async def test_rolled_back_subtransaction_does_not_publish_time(authenticated_client, test_user, db_session):
    c = authenticated_client
    db_session.add(Goal(user_id=test_user.id, title="Reading", goal_type=GoalType.QUARTERLY, year=2025, quarter=1))
    await db_session.commit()
    before = (await version(c))["versions"]
    invalid = await c.post(CHAT, json={"client_message_id": str(uuid4()), "text":
                                      "2025-02-04 08:00–08:45 阅读，08:20–08:40 阅读"})
    assert invalid.json()["reply"]["status"] == "clarify"
    rolled = (await version(c))["versions"]
    assert rolled == {**before, "conversation": before["conversation"] + 1}
    real = await c.post(CHAT, json={"client_message_id": str(uuid4()), "text": "2025-02-04 08:00–08:45 阅读"})
    assert real.json()["reply"]["status"] == "saved"
    current = (await version(c))["versions"]
    assert current == {**rolled, "time": rolled["time"] + 1, "goals": rolled["goals"] + 1,
                       "conversation": rolled["conversation"] + 1, "reviews": rolled["reviews"] + 1}


@pytest.mark.asyncio
async def test_forward_history_cursor_never_jumps_over_intermediate_turns(authenticated_client):
    c = authenticated_client
    turns = []
    for title in ("First", "Second", "Third", "Fourth", "Fifth"):
        turn = await c.post(CHAT, json={"client_message_id": str(uuid4()), "text": "Create a topic: " + title})
        turns.append(turn.json()["id"])
    first = (await c.get(CHAT, params={"after": turns[0], "limit": 2})).json()
    initial = (await c.get(CHAT, params={"after": 0, "limit": 1})).json()
    assert initial["has_more"] and initial["items"][0]["id"] == turns[0]
    assert first["has_more"] and [r["id"] for r in first["items"]] == turns[1:3]
    second = (await c.get(CHAT, params={"after": first["items"][-1]["id"], "limit": 2})).json()
    assert not second["has_more"] and [r["id"] for r in second["items"]] == turns[3:]
    assert (await c.get(CHAT, params={"before": turns[-1], "after": turns[0]})).status_code == 422
