"""Exercise FastAPI, its HTTP bridge, and the Atlas file contract in a disposable workspace."""
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

import httpx


async def verify(root):
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / "backend"), str(repo / "codex-bridge")]
    os.environ.update(DATABASE_URL=f"sqlite+aiosqlite:///{root}/qa.db", SECRET_KEY=secrets.token_hex(32),
                      HERMES_API_KEY="", CODEX_BRIDGE_TOKEN_FILE="", CODEX_BRIDGE_TOKEN=secrets.token_hex(32))
    from app.core.config import settings
    from app.main import app
    from bridge import Adapter, make_server

    project, thread = "time-qa", str(uuid4())
    control, live = root / "control", root / "live"
    live.mkdir()
    for directory in ("requests", "jobs"):
        (control / directory).mkdir(parents=True)
    # Two container mount points expose the same host inbox. The bridge must use
    # its configured writable view and verify that Atlas can see its marker.
    inbox = root / "mounted-inbox"
    inbox.symlink_to(control / "requests", target_is_directory=True)

    now = datetime.now(timezone.utc)
    (control / "status.json").write_text(json.dumps(dict(version=1, online=True,
        accountKey="a" * 64, updatedAt=int(now.timestamp() * 1000))))
    (live / "health.json").write_text(json.dumps(dict(state="ok", revision="qa", account_scope="qa",
        sidebar_owner="qa", checked_at=now.isoformat())))
    (live / "snapshot.json").write_text(json.dumps(dict(revision="qa", account_scope="qa", data=dict(
        projects=[dict(host_id="local", project_id=project, label="QA")],
        chats=[dict(host_id="local", project_id=project, thread_id=thread, cwd="/qa", title="QA chat")]))))

    server = make_server(("127.0.0.1", 0), Adapter(control, live, root / "state", [project], request_dir=inbox),
                         settings.CODEX_BRIDGE_TOKEN)
    runner = Thread(target=server.serve_forever, daemon=True)
    runner.start()
    settings.CODEX_BRIDGE_URL = f"http://127.0.0.1:{server.server_port}"
    try:
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://qa/api/v1/"
        ) as client:
            async def call(method, path, **kwargs):
                result = await client.request(method, path, **kwargs)
                result.raise_for_status()
                return result.json()

            user = dict(email="time-qa@example.com", username="time-qa", password=secrets.token_hex(18))
            account = await call("POST", "auth/register", json=user)
            settings.CODEX_BRIDGE_USER_ID = account["id"]
            token = await call("POST", "auth/login", data=dict(username=user["email"], password=user["password"]))
            client.headers["Authorization"] = "Bearer " + token["access_token"]
            prefix = "conversation/codex/"
            selected = await call("PUT", prefix + "binding", json=dict(project_id=project,
                                  thread_id=thread, expected_binding_id=None))
            command = dict(binding_id=selected["binding"]["id"], client_message_id=str(uuid4()),
                           text="记录 08:00–08:45 阅读")
            inbox.unlink()
            state = await call("GET", prefix + "binding")
            assert state["host_online"] and not state["online"] and state["unavailable_reason"] == "inbox_unavailable"
            rejected = await client.post(prefix + "messages", json=command)
            assert rejected.status_code == 503 and rejected.json()["detail"]["code"] == "inbox_unavailable"
            inbox.symlink_to(control / "requests", target_is_directory=True)
            assert (await call("GET", prefix + "binding"))["online"]
            assert not (await call("GET", prefix + "messages", params={"binding_id": command["binding_id"]}))["items"]
            assert not list((control / "requests").glob("*.json"))
            for _ in range(2):
                assert (await call("POST", prefix + "messages", json=command))["status"] == "pending"

            # Only the native worker is simulated. Its time record is created through the real API.
            jobfile, = (control / "requests").glob("*.json")
            job = json.loads(jobfile.read_text())
            assert (job["action"], job["projectId"], job["threadId"], job["text"]) == (
                "send", project, thread, command["text"])
            jobfile.unlink()
            vision = await call("POST", "visions", json=dict(title="Reading"))
            annual = await call("POST", "goals", json=dict(title="Reading", goal_type="yearly",
                                year=2025, vision_id=vision["id"]))
            goal = await call("POST", "goals", json=dict(title="Reading", goal_type="quarterly",
                              year=2025, quarter=4, parent_id=annual["id"]))
            log = await call("POST", "timelogs", json=dict(goal_id=goal["id"], note="Reading",
                             start_time="2025-12-01T00:00:00Z", end_time="2025-12-01T00:45:00Z"))
            link = "/tracker?day=2025-12-01#log-" + log["id"]
            reply = "已记录 45 分钟。" + link
            (control / "jobs" / jobfile.name).write_text(json.dumps(dict(id=job["id"], action="send",
                projectId=project, threadId=thread, turnId=str(uuid4()), state="done", text=reply)))
            result = await call("GET", prefix + "messages/" + command["client_message_id"])
            assert result["status"] == "completed" and result["reply"] == reply
            assert result["links"] == [{"href": "/dashboard", "label": "查看今日"}]
            assert await call("POST", prefix + "messages", json=command) == result
            assert not list((control / "requests").glob("*.json"))
            assert [row["id"] for row in await call("GET", "timelogs")] == [log["id"]]
            params = {"binding_id": command["binding_id"]}
            assert (await call("GET", prefix + "history", params=params))["status"] == "pending"
            lookup, = (control / "requests").glob("*.json")
            query = json.loads(lookup.read_text())
            assert (query["action"], query["projectId"], query["threadId"]) == ("history", project, thread)
            native_turn = json.loads((control / "jobs" / jobfile.name).read_text())["turnId"]
            native = [dict(role="user", text=command["text"], turnId=native_turn),
                      dict(role="assistant", text=reply, turnId=native_turn),
                      dict(role="user", text="Follow-up from desktop", turnId="next-turn")]
            (control / "jobs" / lookup.name).write_text(json.dumps(dict(query, state="done", messages=native)))
            synchronized = await call("GET", prefix + "history", params=params)
            assert synchronized["status"] == "ready"
            assert [m["client_message_id"] for m in synchronized["items"]] == [
                command["client_message_id"], command["client_message_id"], None]
            assert synchronized["items"][-1]["text"] == "Follow-up from desktop"
            before = await call("GET", "journal/day", params={"day": "2025-12-01"})
            plan = await call("POST", "timelogs/planned", json=dict(goal_id=goal["id"], note="Plan",
                              start_time="2025-12-01T03:00:00Z", end_time="2025-12-01T03:30:00Z"))
            lookup.unlink()
            request = dict(command, client_message_id=str(uuid4()), text="保存计划")
            assert (await call("POST", prefix + "messages", json=request))["status"] == "pending"
            plan_file, = (control / "requests").glob("*.json")
            job = json.loads(plan_file.read_text())
            plan_reply = f"已保存计划。[查看今日](https://time.trackinbal.win/dashboard#log-{plan['id']})"
            (control / "jobs" / plan_file.name).write_text(json.dumps(dict(id=job["id"], action="send",
                projectId=project, threadId=thread, turnId=str(uuid4()), state="done", text=plan_reply)))
            saved = await call("GET", prefix + "messages/" + request["client_message_id"])
            assert (saved["reply"], saved["links"]) == ("已保存计划", [{"label": "查看今日", "href": "/dashboard"}])
            assert (await call("GET", "timelogs/" + plan["id"]))["status"] == "pending"
            after = await call("GET", "journal/day", params={"day": "2025-12-01"})
            assert after["actual_minutes"] == before["actual_minutes"] == 45
            print("PASS: saved plan opens today, remains pending, adds zero actual minutes")
            print("PASS: native history reconciliation and desktop follow-up")
            print("PASS: unavailable inbox, manual recovery, one native submission, verified record and reply")
    finally:
        server.shutdown()
        runner.join()
        server.server_close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(verify(Path(directory)))
