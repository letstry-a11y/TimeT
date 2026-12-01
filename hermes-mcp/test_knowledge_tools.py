"""Exercise the public MCP protocol and a real FastAPI instance using only temporary synthetic data."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class KnowledgeProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def test_agent_to_temporary_application(self):
        root = Path(__file__).resolve().parents[1]
        python = os.environ.get("TIMETRACKER_TEST_BACKEND_PYTHON", sys.executable)
        with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            api = url + "/api/v1"
            key = secrets.token_hex(24)
            env = {"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1", "NO_PROXY": "127.0.0.1,localhost",
                   "PYTHONPATH": str(root / "backend"), "DATABASE_URL": f"sqlite+aiosqlite:///{directory}/isolated.db",
                   "SECRET_KEY": secrets.token_hex(32), "HERMES_USER_EMAIL": "reader@example.com", "HERMES_API_KEY": key}
            process = subprocess.Popen([python, "-m", "uvicorn", "app.main:app", "--fd", str(listener.fileno()),
                                        "--log-level", "warning"], cwd=directory, env=env, pass_fds=(listener.fileno(),))
            try:
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=2) as c:
                    for _ in range(80):
                        if process.poll() is not None:
                            self.fail("Temporary backend stopped. Set TIMETRACKER_TEST_BACKEND_PYTHON to its Python environment.")
                        try:
                            ready = await c.get("/health", timeout=0.2)
                            if ready.is_success:
                                break
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(0.05)
                    else:
                        self.fail("Temporary backend did not become ready")
                    register = await c.post("/api/v1/auth/register", json={"email": env["HERMES_USER_EMAIL"],
                                            "username": "reader", "password": secrets.token_urlsafe(18)})
                    register.raise_for_status()
                    activity = str(uuid4())
                    response = await c.put("/api/v1/journal/activities/" + activity, headers={"X-API-Key": key},
                                           json={"category": "daily", "start_time": "2024-04-02T09:00:00+08:00",
                                                 "end_time": "2024-04-02T09:30:00+08:00", "note": "Reading example"})
                    response.raise_for_status()
                    async def create(resource, **fields):
                        saved = await c.post("/api/v1/" + resource, headers={"X-API-Key": key}, json=fields)
                        saved.raise_for_status()
                        return saved.json()["id"]

                    vision = await create("visions", title="Learning")
                    year = await create("goals", title="Technical practice", year=2024, goal_type="yearly", vision_id=vision)
                    quarter = await create("goals", title="Design practice", year=2024, quarter=2,
                                           goal_type="quarterly", parent_id=year)
                    session_id = await create("timelogs", goal_id=quarter, start_time="2024-04-03T10:00:00+08:00",
                                              end_time="2024-04-03T10:30:00+08:00", note="Design practice")
                params = StdioServerParameters(command=sys.executable, args=[str(root / "hermes-mcp" / "server.py")],
                                               env={"TIMETRACKER_API_URL": api, "HERMES_API_KEY": key,
                                                    "NO_PROXY": "127.0.0.1,localhost", "PYTHONDONTWRITEBYTECODE": "1"})
                async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
                    await client.initialize()
                    names = {tool.name for tool in (await client.list_tools()).tools}
                    self.assertTrue({"search_knowledge", "read_knowledge", "write_knowledge",
                                     "link_knowledge_source", "unlink_knowledge_source", "send_conversation_message",
                                     "find_knowledge_sources", "read_knowledge_source"}.issubset(names))

                    async def call(name, **arguments):
                        result = await client.call_tool(name, arguments)
                        self.assertFalse(result.isError, result.content)
                        return json.loads(result.content[0].text)

                    book, idea = str(uuid4()), str(uuid4())
                    fields = {"kind": "book", "title": "Design Notes", "author": "A. Reader"}
                    saved = await call("write_knowledge", node_id=book, expected_version=0, fields=fields)
                    self.assertEqual(saved, await call("write_knowledge", node_id=book, expected_version=0, fields=fields))
                    await call("write_knowledge", node_id=idea, expected_version=0,
                               fields={"kind": "insight", "title": "Design principle", "parent_id": book, "body": "A detailed note"})
                    page = await call("search_knowledge", q="design", limit=1)
                    self.assertEqual((page["items"][0]["id"], page["next_skip"]), (book, 1))
                    self.assertNotIn("body", page["items"][0])
                    second = await call("search_knowledge", q="design", limit=1, skip=1)
                    self.assertEqual((second["items"][0]["id"], second["next_skip"]), (idea, None))
                    link_args = dict(node_id=book, source_type="activity", source_id=activity)
                    interval = {"from_day": "2024-04-02", "to_day": "2024-04-02"}
                    candidates = await call("find_knowledge_sources", **interval)
                    original = await call("read_knowledge_source", source_type="activity", source_id=activity)
                    self.assertEqual(candidates["items"], [original])
                    self.assertTrue(original["web_url"].startswith("https://time.trackinbal.win/dashboard?day=2024-04-02#entry-"))
                    attached = await call("link_knowledge_source", **link_args)
                    self.assertEqual(attached, await call("link_knowledge_source", **link_args))
                    self.assertEqual(attached["version"], 2)
                    self.assertEqual((await call("find_knowledge_sources", **interval))["items"], [])
                    detail = await call("read_knowledge", node_id=book)
                    self.assertEqual(detail["sources"][0]["start_time"], "2024-04-02 09:00")
                    self.assertEqual(detail["node"]["book_status"], "to_read")
                    filtered = await call("search_knowledge", source_type="activity", source_id=activity)
                    self.assertEqual([n["id"] for n in filtered["items"]], [book])
                    edited = await call("write_knowledge", node_id=book, expected_version=2, fields={"book_status": "reading"})
                    self.assertEqual(edited["version"], 3)
                    conflict = await client.call_tool("write_knowledge", {"node_id": book, "expected_version": 2,
                                                                          "fields": {"book_status": "finished"}})
                    self.assertTrue(conflict.isError)
                    self.assertIn("409", conflict.content[0].text)
                    cleared = await call("unlink_knowledge_source", **link_args, expected_version=3)
                    self.assertEqual((cleared["source_count"], cleared["version"]), (0, 4))
                    self.assertEqual(cleared, await call("unlink_knowledge_source", **link_args, expected_version=3))
                    self.assertEqual((await call("find_knowledge_sources", **interval))["items"], [original])
                    await call("link_knowledge_source", node_id=idea, source_type="timelog", source_id=session_id)
                    for target in (quarter, year):
                        captured = await call("search_knowledge", goal_id=target, kind="insight", q="Design")
                        self.assertEqual([node["id"] for node in captured["items"]], [idea])
                    day_of_work = dict(from_day="2024-04-03", to_day="2024-04-03", goal_id=quarter)
                    by_work = await call("search_knowledge", **day_of_work, period_basis="source", source_type="timelog")
                    self.assertEqual([node["id"] for node in by_work["items"]], [idea])
                    self.assertEqual((await call("search_knowledge", **day_of_work, period_basis="added"))["items"], [])
                    partial = await client.call_tool("search_knowledge", {"period_basis": "source", "from_day": "2024-04-03"})
                    self.assertTrue(partial.isError)
                    timed = await call("read_knowledge_source", source_type="timelog", source_id=session_id)
                    self.assertEqual((timed["goal_id"], timed["goal_title"], timed["year"], timed["quarter"]),
                                     (quarter, "Design practice", 2024, 2))
                    message = {"client_message_id": str(uuid4()), "text": "新建主题 音乐"}
                    receipt = await call("send_conversation_message", **message)
                    self.assertEqual(receipt["reply"]["status"], "saved")
                    self.assertEqual(receipt, await call("send_conversation_message", **message))
                    preview = await call("send_conversation_message", client_message_id=str(uuid4()), text="2024年第二季度复盘")
                    standalone = await call("send_conversation_message", client_message_id=str(uuid4()), text="确认归档")
                    self.assertEqual(standalone["reply"]["status"], "clarify")
                    recent = await call("read_conversation_history", after=receipt["id"], limit=3)
                    self.assertEqual([r["id"] for r in recent["items"]], [preview["id"], standalone["id"]])
                    followup = await call("send_conversation_message", client_message_id=str(uuid4()),
                                          reply_to_id=preview["id"], text="确认归档")
                    self.assertTrue(followup["reply"]["links"][0]["web_url"].startswith("https://time.trackinbal.win/reviews?saved="))

            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    unittest.main()
