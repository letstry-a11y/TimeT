from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.security import create_access_token, create_refresh_token
from app.models.codex import CodexMessage
from app.models.goal import Goal
from app.models.time_log import TimeLog, TimeLogType
from app.models.user import User
from app.services import codex_transport as bridge

URL = "/api/v1/conversation/codex"
LEGACY = "/api/v1/conversation/messages"
CATALOG = {"projects": [{"id": "p", "title": "TimeTracker", "threads": [
    {"id": "a", "title": "Daily records"}, {"id": "b", "title": "Review"}]}]}


@pytest.fixture
def host(monkeypatch, test_user):
    monkeypatch.setattr(settings, "CODEX_BRIDGE_URL", "http://localhost:18701")
    monkeypatch.setattr(settings, "CODEX_BRIDGE_TOKEN", "private-test-value")
    monkeypatch.setattr(settings, "CODEX_BRIDGE_USER_ID", str(test_user.id))
    state = {"online": True, "sent": [], "reply": "ok", "receipt_status": "completed"}

    async def catalog():
        if not state["online"]:
            raise bridge.BridgeOffline
        if state.get("inbox_unavailable"):
            raise bridge.BridgeInboxUnavailable
        return bridge.Catalog.model_validate(CATALOG)

    async def read(row):
        if not state["online"]:
            raise bridge.BridgeOffline
        return bridge.Receipt(request_id=state.get("other_id", row.request_id), project_id=row.project_id,
                              thread_id=row.thread_id, status=state["receipt_status"], turn_id="turn-1",
                              reply=state["reply"])

    async def send(row):
        if not state["online"]:
            raise bridge.BridgeOffline
        if state.get("inbox_unavailable"):
            raise bridge.BridgeInboxUnavailable
        state["sent"].append(row.request_id)
        if state.get("timeout"):
            raise bridge.BridgeUnknown
        return await read(row)

    monkeypatch.setattr(bridge, "catalog", catalog)
    monkeypatch.setattr(bridge, "send", send)
    monkeypatch.setattr(bridge, "read", read)
    return state


async def bind(client, thread="a", expected=None):
    return await client.put(URL + "/binding", json={"project_id": "p", "thread_id": thread,
                            "expected_binding_id": expected})


def message(binding, text="记录这段阅读"):
    return {"binding_id": binding, "client_message_id": str(uuid4()), "text": text}


@pytest.mark.asyncio
async def test_account_and_target_selection(authenticated_client, db_session, test_user, host):
    c = authenticated_client
    assert (await c.get(URL + "/binding")).json() == {"enabled": True, "host_online": True, "online": True,
                                                       "unavailable_reason": None, "binding": None}
    assert (await c.get(URL + "/projects")).json() == {"items": [{"name": "TimeTracker", "id": "p"}]}
    assert (await c.get(URL + "/projects/p/threads")).json()["items"][0]["name"] == "Daily records"
    assert (await bind(c, "forged")).status_code == 404
    old = (await bind(c)).json()["binding"]["id"]
    assert (await bind(c, "b")).status_code == 409
    assert (await bind(c, "a", old)).json()["binding"]["id"] == old
    new = (await bind(c, "b", old)).json()["binding"]["id"]
    assert old != new
    assert (await c.post(URL + "/messages", json=message(old))).status_code == 409
    assert (await c.delete(URL + "/binding", params={"expected_binding_id": old})).status_code == 409
    other = User(email="peer@example.org", username="peer", hashed_password="unused")
    db_session.add(other)
    await db_session.commit()
    auth = {"Authorization": "Bearer " + create_access_token(data={"sub": str(other.id)})}
    assert (await c.get(URL + "/binding", headers=auth)).json() == {"enabled": False, "host_online": False, "online": False,
                                                                    "unavailable_reason": None, "binding": None}
    assert (await c.get(URL + "/projects", headers=auth)).status_code == 403
    assert (await c.post(URL + "/messages", json=message(new), headers=auth)).status_code == 403
    assert (await c.get(URL + "/projects", headers={"Authorization": ""})).status_code == 401
    assert (await c.get(URL + "/projects", headers={"X-API-Key": "test"})).status_code == 403
    refresh = {"Authorization": "Bearer " + create_refresh_token({"sub": str(test_user.id)})}
    assert (await c.get(URL + "/projects", headers=refresh)).status_code == 401
    assert not host["sent"]


@pytest.mark.asyncio
async def test_exactly_one_dispatch_across_replay_and_modes(authenticated_client, host, db_session):
    c = authenticated_client
    binding = (await bind(c)).json()["binding"]["id"]
    command = message(binding)
    legacy = {k: v for k, v in command.items() if k != "binding_id"}
    assert (await c.post(LEGACY, json=legacy)).status_code == 409
    first = (await c.post(URL + "/messages", json=command)).json()
    assert first["reply"] == "ok" and first["status"] == "completed"
    assert (await c.post(URL + "/messages", json=command)).json() == first
    assert (await c.get(URL + "/messages", params={"binding_id": binding})).json()["items"] == [first]
    assert (await c.post(URL + "/messages", json={**command, "text": "changed"})).status_code == 409
    assert (await c.delete(URL + "/binding", params={"expected_binding_id": binding})).status_code == 200
    assert (await c.post(LEGACY, json=legacy)).status_code == 409
    assert (await c.post(LEGACY, json={**legacy, "client_message_id": str(uuid4())})).status_code == 200
    assert len(host["sent"]) == await db_session.scalar(select(func.count()).select_from(CodexMessage)) == 1


@pytest.mark.asyncio
async def test_offline_and_lost_response(authenticated_client, host, db_session):
    c = authenticated_client
    binding = (await bind(c)).json()["binding"]["id"]
    command = message(binding)
    host["online"] = False
    state = (await c.get(URL + "/binding")).json()
    assert not state["online"] and state["binding"]["id"] == binding
    refused = await c.post(URL + "/messages", json=command)
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "codex_offline"
    assert await db_session.scalar(select(func.count()).select_from(CodexMessage)) == 0
    host.update(online=True, timeout=True)
    assert (await c.post(URL + "/messages", json=command)).json()["status"] == "unknown"
    host["other_id"] = uuid4()
    target = URL + "/messages/" + command["client_message_id"]
    assert (await c.get(target)).json()["status"] == "unknown"
    del host["other_id"]
    host["reply"] = "finished after reconnect"
    assert (await c.post(URL + "/messages", json=command)).json()["reply"] == host["reply"]
    assert len(host["sent"]) == 1


@pytest.mark.asyncio
async def test_unwritable_inbox_rejects_new_turns_preserves_existing_receipts(authenticated_client, host):
    client = authenticated_client
    binding = (await bind(client)).json()["binding"]["id"]
    prior = message(binding, "earlier turn")
    host["timeout"] = True
    assert (await client.post(URL + "/messages", json=prior)).json()["status"] == "unknown"
    host["inbox_unavailable"] = True
    state = (await client.get(URL + "/binding")).json()
    assert state["host_online"] and not state["online"] and state["binding"]["id"] == binding
    assert state["unavailable_reason"] == "inbox_unavailable"
    new = message(binding)
    refused = await client.post(URL + "/messages", json=new)
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "inbox_unavailable"
    assert (await client.get(URL + "/messages/" + new["client_message_id"])).status_code == 404
    assert (await client.get(URL + "/messages/" + prior["client_message_id"])).json()["status"] == "completed"
    assert len(host["sent"]) == 1
    host.update(inbox_unavailable=False, timeout=False)
    assert (await client.get(URL + "/binding")).json()["online"] and len(host["sent"]) == 1
    assert (await client.post(URL + "/messages", json=new)).json()["status"] == "completed"
    assert len(host["sent"]) == 2


@pytest.mark.asyncio
async def test_actual_record_links_are_owner_scoped(authenticated_client, host, db_session, test_user):
    c = authenticated_client
    other = User(email="outsider@example.org", username="outsider", hashed_password="unused")
    db_session.add(other)
    await db_session.flush()
    logs = []
    for owner in (test_user.id, other.id):
        goal = Goal(user_id=owner, title="Reading", year=2026)
        db_session.add(goal)
        await db_session.flush()
        log = TimeLog(user_id=owner, goal_id=goal.id, log_type=TimeLogType.MANUAL, note="Reading",
                      start_time=datetime(2026, 12, 2, 23), end_time=datetime(2026, 12, 3), duration_minutes=60)
        db_session.add(log)
        logs.append(log)
    await db_session.commit()
    host.update(reply=" ".join(f"/tracker#log-{id}" for id in (logs[0].id, logs[1].id, uuid4())))
    binding = (await bind(c)).json()["binding"]["id"]
    command = message(binding)
    result = (await c.post(URL + "/messages", json=command)).json()
    assert [link["href"] for link in result["links"]] == [f"/tracker?day=2026-12-03#log-{logs[0].id}"]
    auth = {"Authorization": "Bearer " + create_access_token(data={"sub": str(other.id)})}
    assert (await c.get(URL + "/messages/" + command["client_message_id"], headers=auth)).status_code == 403


@pytest.mark.parametrize("url", ["https://public.example.com", "http://user:pass@localhost", "https://8.8.8.8",
                                 "http://127.0.0.1/?token=x", "file:///tmp/test"])
def test_transport_never_forwards_tokens_to_external_urls(monkeypatch, url):
    monkeypatch.setattr(settings, "CODEX_BRIDGE_URL", url)
    with pytest.raises(bridge.BridgeOffline):
        bridge.endpoint()

@pytest.mark.asyncio
async def test_reopen_same_thread_shows_original_web_turn(authenticated_client, host):
    c = authenticated_client
    first = (await bind(c)).json()["binding"]["id"]
    command = message(first)
    turn = (await c.post(URL + "/messages", json=command)).json()
    other = (await bind(c, "b", first)).json()["binding"]["id"]
    assert (await c.get(URL + "/messages/" + command["client_message_id"])).status_code == 404
    reopened = (await bind(c, "a", other)).json()["binding"]["id"]
    assert reopened != first
    expected = {**turn, "binding_id": reopened}
    assert (await c.get(URL + "/messages", params={"binding_id": reopened})).json()["items"] == [expected]
    assert (await c.get(URL + "/messages/" + command["client_message_id"])).json() == expected
    assert (await c.post(URL + "/messages", json=command)).status_code == 409
    assert len(host["sent"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("body,error", [(b'{"error":"unavailable"}', bridge.BridgeUnknown),
                                       (b"<html>proxy unavailable</html>", bridge.BridgeUnknown),
                                       (b'{"error":"inbox_unavailable"}', bridge.BridgeInboxUnavailable),
                                       (b'{"error":"offline"}', bridge.BridgeOffline)])
async def test_ambiguous_post_503_is_never_safe_to_resubmit(monkeypatch, body, error):
    import httpx
    monkeypatch.setattr(settings, "CODEX_BRIDGE_URL", "http://localhost")
    monkeypatch.setattr(settings, "CODEX_BRIDGE_TOKEN", "local-test")
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda req: httpx.Response(status_code=503, content=body))
    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    with pytest.raises(error):
        await bridge.request("POST", "/v1/messages", bridge.Receipt, {})

@pytest.mark.asyncio
async def test_two_devices_retry_while_dispatch_in_flight(authenticated_client, test_user, async_engine,
                                                          host, monkeypatch):
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.schemas.codex import SendMessage
    from app.services import codex_chat

    sessions = async_sessionmaker(async_engine, expire_on_commit=False)
    chosen = (await bind(authenticated_client)).json()["binding"]["id"]
    request = SendMessage.model_validate(message(chosen))
    entered, release = asyncio.Event(), asyncio.Event()
    deliver = bridge.send

    async def delayed(row):
        entered.set()
        await release.wait()
        return await deliver(row)

    monkeypatch.setattr(bridge, "send", delayed)
    host["receipt_status"] = "pending"
    async with sessions() as first, sessions() as second:
        first_task = asyncio.create_task(codex_chat.send(first, test_user.id, request))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            duplicate = await codex_chat.send(second, test_user.id, request)
            assert duplicate.status == "pending"
            host["receipt_status"] = "completed"
        finally:
            release.set()
        completed = await first_task
        assert completed.status == "completed"
        assert len(host["sent"]) == 1
        assert (await codex_chat.poll(second, test_user.id, request.client_message_id)).status == "completed"


@pytest.mark.asyncio
async def test_temporary_target_history_and_pinned_send(authenticated_client, host, monkeypatch):
    client = authenticated_client
    home = (await bind(client)).json()["binding"]["id"]
    target = {"project_id": "p", "thread_id": "b"}
    params = {**target, "binding_id": home}
    preview = await client.post(URL + "/preview", json={**target, "expected_binding_id": home})
    assert preview.json()["thread_id"] == "b"
    command = {**message(home), "target": target}
    assert (await client.post(URL + "/messages", json=command)).json()["status"] == "completed"
    assert (await client.post(URL + "/messages", json={**command, "target": None})).status_code == 409
    assert (await client.get(URL + "/messages", params={"binding_id": home})).json()["items"] == []
    assert (await client.get(URL + "/messages", params=params)).json()["items"][0]["text"] == command["text"]
    poll = URL + "/messages/" + command["client_message_id"]
    assert (await client.get(poll)).status_code == 404
    assert (await client.get(poll, params=params)).status_code == 200
    assert (await client.get(URL + "/binding")).json()["binding"]["thread_id"] == "a"

    async def recent(project, thread):
        assert (project, thread) == ("p", "b")
        return bridge.HistorySnapshot(status="ready", items=[
            bridge.HistoryItem(role="user", text="identical", turn_id="desktop"),
            bridge.HistoryItem(role="user", text="identical", turn_id="web", request_id=host["sent"][0])])

    monkeypatch.setattr(bridge, "recent", recent)
    rows = (await client.get(URL + "/history", params=params)).json()["items"]
    assert [x["client_message_id"] for x in rows] == [None, command["client_message_id"]]
    assert (await client.get(URL + "/history", params={**params, "thread_id": "other"})).status_code == 404
    assert (await bind(client, "b", home)).status_code == 200
    assert (await client.post(URL + "/messages", json=command)).status_code == 409
    assert len(host["sent"]) == 1


@pytest.mark.asyncio
async def test_today_receipt_for_completed_logs_and_daily_activity(authenticated_client, host, db_session, test_user, monkeypatch):
    from app.models.journal import DailyActivity
    from app.services import codex_chat

    owner = test_user.id
    goal = Goal(user_id=owner, title="Reading", year=2026)
    db_session.add(goal)
    await db_session.flush()
    interval = dict(start_time=datetime(2026, 12, 7, 1), end_time=datetime(2026, 12, 7, 2))
    log = TimeLog(user_id=owner, goal_id=goal.id, log_type=TimeLogType.MANUAL, **interval)
    life = DailyActivity(user_id=owner, category="daily", note="Family", **interval)
    plan = TimeLog(user_id=owner, goal_id=goal.id, log_type=TimeLogType.PLANNED, **interval)
    db_session.add_all([log, life, plan])
    await db_session.commit()
    def link(kind, value):
        return f"[查看今日](https://time.trackinbal.win/dashboard#{kind}-{value})"
    receipt = "已记录。" + link("log", log.id) + " " + link("entry", life.id)
    for invalid in ("已记录。", "已记录。" + link("log", plan.id), receipt + " " + link("entry", uuid4())):
        assert not await codex_chat.verified_today_receipt(db_session, owner, invalid)
    assert not await codex_chat.verified_today_receipt(db_session, uuid4(), receipt)

    plan_receipt = "已保存计划。" + link("log", plan.id)
    assert await codex_chat.verified_today_receipt(db_session, owner, plan_receipt) == "已保存计划"
    assert not await codex_chat.verified_today_receipt(db_session, uuid4(), plan_receipt)
    for invalid in (link("log", log.id), link("entry", life.id), link("log", uuid4())):
        assert not await codex_chat.verified_today_receipt(db_session, owner, plan_receipt + " " + invalid)

    host["reply"] = receipt
    binding = (await bind(authenticated_client)).json()["binding"]["id"]
    row = (await authenticated_client.post(URL + "/messages", json=message(binding))).json()
    expected = [{"label": "查看今日", "href": "/dashboard"}]
    assert (row["reply"], row["links"]) == ("已记录", expected)
    async def recent(project, thread):
        return bridge.HistorySnapshot(status="ready", items=[
            bridge.HistoryItem(role=role, text=receipt, turn_id="one") for role in ("user", "assistant")] + [
                bridge.HistoryItem(role="assistant", text=plan_receipt, turn_id="two")])
    monkeypatch.setattr(bridge, "recent", recent)
    native = (await authenticated_client.get(URL + "/history", params={"binding_id": binding})).json()["items"]
    assert native[0]["text"] == receipt and not native[0]["links"]
    assert (native[1]["text"], native[1]["links"]) == ("已记录", expected)
    assert (native[2]["text"], native[2]["links"]) == ("已保存计划", expected)
