import errno
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from bridge import Adapter, Problem, make_server


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.control = self.root / "control"
        self.live = self.root / "live"
        self.live.mkdir()
        for name in ("requests", "jobs"):
            (self.control / name).mkdir(parents=True)
        self.tid, self.rid = str(uuid.uuid4()), str(uuid.uuid4())
        self.host = dict(version=1, online=True, updatedAt=int(time.time()*1000),
                         accountKey="a"*64, alignment={"state":"matched", "binding":"workspace"})
        self.write(self.control / "status.json", self.host)
        self.health = dict(state="ok", revision="fresh", checked_at=datetime.now(timezone.utc).isoformat(),
                           account_scope="original", sidebar_owner="owner")
        self.write(self.live / "health.json", self.health)
        projects = [dict(host_id="local", project_id=p, label=p.capitalize()) for p in ("work", "personal")]
        chats = [dict(host_id="local", project_id="work", thread_id=self.tid, cwd="/work",
                      codex_title="Chosen"), dict(host_id="local", project_id="personal",
                      thread_id=str(uuid.uuid4()), cwd="/private", title="Private")]
        self.snapshot = dict(account_scope="original", revision="fresh", data=dict(projects=projects, chats=chats))
        self.write(self.live / "snapshot.json", self.snapshot)
        self.adapter = self.connect()
        self.message = dict(request_id=self.rid, project_id="work", thread_id=self.tid, text="查一下我的时间")

    def connect(self):
        return Adapter(self.control, self.live, self.root/"state", ["work"])

    def write(self, path, document):
        path.write_text(json.dumps(document), encoding="utf-8")

    def host_accept(self):
        (request_path,) = (self.control / "requests").glob("*.json")
        sent = json.loads(request_path.read_text())
        request_path.unlink()
        self.assertEqual(sent["action"], "send")
        self.assertEqual(sent["threadId"], self.tid)
        self.assertEqual(sent["projectId"], "work")
        self.assertEqual(sent["alignmentBinding"], "workspace")
        self.assertEqual(sent["text"], self.message["text"])
        return self.control / "jobs" / request_path.name, dict(id=sent["id"], action="send", threadId=self.tid)

    def test_exact_reply_and_concurrent_single_delivery(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(lambda _: self.adapter.submit(self.message), range(16)))
        self.assertTrue(all(r["status"] == "pending" for r in receipts))
        path, job = self.host_accept()
        self.write(path, dict(job, turnId="original", state="running", text="draft"))
        self.assertIsNone(self.adapter.get(self.rid)["reply"])
        self.write(path, dict(job, turnId="original", state="done", text="原聊天的最终回复"))
        # The collector saves the real final receipt even without an open page.
        stop = threading.Event()
        collector = threading.Thread(target=self.adapter.collect, args=(stop,))
        collector.start()
        try:
            for _ in range(40):
                with closing(sqlite3.connect(self.adapter.database)) as db:
                    if db.execute("SELECT status FROM delivery").fetchone()[0] == "completed":
                        break
                time.sleep(.1)
            else:
                self.fail("collector never saved the final reply")
        finally:
            stop.set()
            collector.join()
        path.unlink()
        result = self.connect().submit(self.message)
        self.assertEqual((result["status"], result["turn_id"], result["reply"]), ("completed", "original", "原聊天的最终回复"))
        self.assertEqual(list((self.control / "requests").glob("*.json")), [])

    def test_redacted_receipt_uses_same_turn_only(self):
        self.adapter.submit(self.message)
        path, job = self.host_accept()
        self.write(path, dict(job, turnId="original", state="done", redacted=True))
        self.assertEqual(self.adapter.get(self.rid)["status"], "uncertain")
        (lookup,) = (self.control/"requests").glob("*.json")
        history = json.loads(lookup.read_text())
        self.assertEqual(history["action"], "history")
        self.assertEqual(history["threadId"], self.tid)
        messages = [dict(role="assistant", text="正确", final=True, turnId="original"),
                    dict(role="assistant", text="Different", final=True, turnId="newer"),
                    dict(role="user", text="Different", turnId="original"),
                    dict(role="assistant", text="Draft", final=False, turnId="original")]
        self.write(self.control/"jobs"/lookup.name, dict(id=history["id"], action="history", threadId=self.tid,
                                                        state="done", messages=messages))
        self.assertEqual(self.adapter.get(self.rid)["reply"], "正确")

    def test_id_conflict_and_lost_publication_never_resends(self):
        self.adapter.submit(self.message)
        with self.assertRaises(Problem) as conflict:
            self.adapter.submit(dict(self.message, text="another command"))
        self.assertEqual(conflict.exception.status, 409)
        self.host_accept()
        with closing(sqlite3.connect(self.adapter.database)) as db, db:
            db.execute("UPDATE delivery SET created=0")
        self.assertEqual(self.connect().submit(self.message)["status"], "uncertain")
        self.assertFalse(list((self.control/"requests").glob("*.json")))

    def test_separate_writable_mount_is_the_host_inbox(self):
        inbox = self.root / "inbox"
        host_path = self.control / "requests"
        host_path.rename(inbox)
        host_path.symlink_to(inbox, target_is_directory=True)
        adapter = Adapter(self.control, self.live, self.root / "state", ["work"], request_dir=inbox)
        self.assertEqual(len(adapter.catalog()[1]), 1)
        self.assertEqual(list(host_path.iterdir()), [])
        self.assertEqual(adapter.submit(self.message)["status"], "pending")
        self.host_accept()

        other_dir = self.root / "unrelated"
        other_dir.mkdir()
        wrong_adapter = Adapter(self.control, self.live, self.root / "state", ["work"], request_dir=other_dir)
        with self.assertRaises(Problem) as wrong_mount:
            wrong_adapter.catalog()
        self.assertEqual((wrong_mount.exception.status, wrong_mount.exception.code), (503, "inbox_unavailable"))
        self.assertEqual(list(other_dir.iterdir()), [])
        self.assertEqual(wrong_adapter.submit(self.message)["status"], "pending")
        self.assertFalse(list(host_path.iterdir()))

    def test_read_only_inbox_refuses_before_enqueuing_and_allows_manual_retry(self):
        with patch("bridge.tempfile.mkstemp", side_effect=OSError(errno.EROFS, "read only")):
            for check in (self.adapter.catalog, lambda: self.adapter.submit(self.message)):
                with self.assertRaises(Problem) as failed:
                    check()
                self.assertEqual((failed.exception.status, failed.exception.code), (503, "inbox_unavailable"))
        with self.assertRaises(Problem) as missing:
            self.adapter.get(self.rid)
        self.assertEqual(missing.exception.status, 404)

        # The mount probe can succeed just before actual staging fails.
        with patch("bridge.os.fsync", side_effect=[None, OSError(errno.ENOSPC, "full")]):
            with self.assertRaises(Problem) as failed:
                self.adapter.submit(self.message)
        self.assertEqual(failed.exception.code, "inbox_unavailable")
        self.assertEqual(list((self.control / "requests").iterdir()), [])
        self.assertEqual(self.adapter.submit(self.message)["status"], "pending")
        self.host_accept()

    def test_rename_with_lost_acknowledgment_keeps_exactly_one_job(self):
        rename = Path.rename
        def rename_with_lost_ack(source, target):
            rename(source, target)
            if Path(target).suffix == ".json":
                raise OSError(errno.EIO, "lost response after publish")
        with patch.object(Path, "rename", rename_with_lost_ack):
            self.assertEqual(self.adapter.submit(self.message)["status"], "uncertain")
        restarted = self.connect()
        with patch("bridge.tempfile.mkstemp", side_effect=OSError(errno.EROFS, "read only")):
            self.assertEqual(restarted.submit(self.message)["status"], "uncertain")
            path, job = self.host_accept()
            self.write(path, dict(job, turnId="original", state="done", text="ok"))
            self.assertEqual(restarted.get(self.rid)["reply"], "ok")

    def test_native_history_is_read_only_coalesced_and_target_scoped(self):
        target = dict(project_id="work", thread_id=self.tid)
        self.adapter.submit(self.message)
        _, sent = self.host_accept()
        for _ in range(2):
            self.assertEqual(self.adapter.recent(target), {"status": "pending", "items": []})
        (path,) = (self.control / "requests").glob("*.json")
        request = json.loads(path.read_text())
        self.assertEqual(request["action"], "history")
        self.assertNotIn("text", request)
        messages = [dict(role="user", turnId="native", text="same"),
                    dict(role="user", turnId="web", text="same", clientId=str(uuid.UUID(sent["id"]))),
                    dict(role="assistant", turnId="web", text="working", final=False),
                    dict(role="assistant", turnId="web", text="done", final=True)]
        self.write(self.control / "jobs" / path.name, dict(request, state="done", messages=messages))
        items = self.adapter.recent(target)["items"]
        self.assertEqual([i["request_id"] for i in items], [None, self.rid, self.rid])
        self.assertEqual([i["text"] for i in items], ["same", "same", "done"])
        self.write(self.control / "jobs" / path.name, dict(request, threadId="other", state="done", messages=messages))
        with self.assertRaises(Problem):
            self.adapter.recent(target)
        self.write(self.control / "status.json", dict(self.host, accountKey="b"*64))
        with self.assertRaises(Problem):
            self.adapter.recent(target)

    def test_catalog_rejects_wrong_binding_stale_or_switched_host(self):
        expected = [{"id":"work","title":"Work","threads":[{"id":self.tid,"title":"Chosen"}]}]
        self.assertEqual(self.adapter.catalog()[1], expected)
        with self.assertRaises(Problem) as denied:
            self.adapter.submit(dict(self.message, project_id="personal"))
        self.assertEqual(denied.exception.status, 404)
        for changed in (dict(self.host, online=False), dict(self.host, updatedAt=0),
                        dict(self.host, accountKey="b"*64), dict(self.host, alignment={"state":"mismatch"})):
            self.write(self.control/"status.json", changed)
            with self.assertRaises(Problem) as unavailable:
                self.adapter.submit(self.message)
            self.assertEqual(unavailable.exception.status, 503)
        self.write(self.control/"status.json", self.host)
        for health in (dict(self.health, revision="older"), dict(self.health, sidebar_owner="other")):
            self.write(self.live/"health.json", health)
            with self.assertRaises(Problem):
                self.adapter.submit(self.message)
        self.assertFalse(list((self.control/"requests").glob("*.json")))

    def test_http_contract_and_auth(self):
        token = "test-" * 9
        server = make_server(("127.0.0.1", 0), self.adapter, token)
        runner = threading.Thread(target=server.serve_forever)
        runner.start()
        self.addCleanup(runner.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def send(method, path, body=None, headers=None):
            with closing(HTTPConnection(*server.server_address, timeout=4)) as client:
                client.request(method, path, body, headers or {})
                resp = client.getresponse()
                return resp.status, json.loads(resp.read())
        auth = {"Authorization":"Bearer "+token, "Content-Type":"application/json"}
        self.assertEqual(send("GET", "/v1/catalog")[0], 401)
        self.assertEqual(send("POST", "/v1/messages", json.dumps(self.message), dict(auth, Origin="https://example.org"))[0], 401)
        self.assertEqual(send("GET", "/v1/catalog", headers=auth)[1]["projects"][0]["id"], "work")
        with patch("bridge.tempfile.mkstemp", side_effect=OSError(errno.EROFS, "read only")):
            unavailable = (503, {"error": "inbox_unavailable"})
            self.assertEqual(send("GET", "/v1/catalog", headers=auth), unavailable)
            self.assertEqual(send("POST", "/v1/messages", json.dumps(self.message), auth), unavailable)
        status, submitted = send("POST", "/v1/messages", json.dumps(self.message), auth)
        self.assertEqual(status, 200)
        self.assertEqual(send("GET", "/v1/messages/"+self.rid, headers=auth), (200, submitted))
        self.assertEqual(send("GET", "/v1/messages/"+str(uuid.uuid4()), headers=auth)[0], 404)


if __name__ == "__main__":
    unittest.main()
