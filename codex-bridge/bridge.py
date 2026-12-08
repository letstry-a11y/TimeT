"""Private TimeTracker adapter to the AgentsUse host chat IPC protocol."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import tempfile
import threading
import time
import uuid
from contextlib import closing, contextmanager, suppress
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Problem(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


@contextmanager
def staged_request(inbox, payload):
    """Prepare a complete host-readable file. Atlas only consumes *.json."""
    tmp = None
    try:
        try:
            fd, tmp = tempfile.mkstemp(dir=inbox, prefix=".timet-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                directory = inbox.stat()
                if directory.st_mode & stat.S_IWGRP:
                    if os.fstat(out.fileno()).st_gid != directory.st_gid:
                        os.fchown(out.fileno(), -1, directory.st_gid)
                    os.fchmod(out.fileno(), 0o640)
                json.dump(payload, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
        except OSError:
            # No worker-visible name exists yet. A deliberate retry is safe.
            raise Problem(503, "inbox_unavailable") from None
        yield Path(tmp)
    finally:
        if tmp is not None:
            with suppress(OSError):
                Path(tmp).unlink()


def check_inbox(inbox, host_path):
    """Check write, rename and host visibility without ever queuing a Codex action."""
    nonce = secrets.token_hex(16)
    target = inbox / (".timet-" + nonce + ".probe")
    try:
        with staged_request(inbox, nonce) as tmp:
            tmp.rename(target)
            try:
                marker = host_path / target.name
                directory = host_path.stat()
                if directory.st_mode & stat.S_IWGRP:
                    info = marker.stat()
                    if info.st_gid != directory.st_gid or not info.st_mode & stat.S_IRGRP:
                        raise Problem(503, "inbox_unavailable")
                if marker.read_bytes() != json.dumps(nonce).encode():
                    raise Problem(503, "inbox_unavailable")
            finally:
                target.unlink()
    except OSError:
        raise Problem(503, "inbox_unavailable") from None


def uuid_string(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def read_object(path, limit=1024 * 1024):
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("oversized document")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


class Adapter:
    def __init__(self, control, live, state, projects, threads=None, pinned_account=None, request_dir=None):
        if not projects:
            raise ValueError("Configure at least one explicitly permitted project")
        self.control, self.live = Path(control), Path(live)
        self.inbox = Path(request_dir) if request_dir else self.control / "requests"
        self.projects, self.threads = frozenset(projects), threads
        self.pinned_account = pinned_account
        self.history_jobs = {}
        self.history_lock = threading.Lock()
        state = Path(state)
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database = state / "deliveries.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS identity (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS delivery (
                    request_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, job_id TEXT UNIQUE NOT NULL, created REAL NOT NULL,
                    status TEXT NOT NULL, turn_id TEXT, reply TEXT, error TEXT, recovery_at REAL
                );
                CREATE INDEX IF NOT EXISTS delivery_pending ON delivery(status, created);
            """)

    def connect(self):
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def host(self, db):
        try:
            host = read_object(self.control / "status.json")
            health = read_object(self.live / "health.json")
            now = time.time()
            age = now - datetime.fromisoformat(health["checked_at"].replace("Z", "+00:00")).timestamp()
            if (host["version"] != 1 or host["online"] is not True or health["state"] != "ok"
                    or not -5 <= now - host["updatedAt"] / 1000 <= 30 or not -5 <= age <= 75):
                raise Problem(503, "offline")
            account = host["accountKey"]
            if not isinstance(account, str) or not re.fullmatch("[0-9a-f]{64}", account):
                raise Problem(503, "account_unavailable")
            if self.pinned_account and not hmac.compare_digest(self.pinned_account, account):
                raise Problem(503, "account_changed")
            alignment = host.get("alignment")
            if alignment is not None and (alignment.get("state") not in ("matched", "confirmed")
                                           or not alignment.get("binding")):
                raise Problem(503, "account_alignment")
            snapshot = read_object(self.live / "snapshot.json", 32 * 1024 * 1024)
            if (not health.get("revision") or snapshot.get("revision") != health["revision"]
                    or snapshot.get("account_scope") != health.get("account_scope")):
                raise Problem(503, "snapshot_changed")
            identity = json.dumps([account, health.get("account_scope"), health.get("sidebar_owner")])
            db.execute("INSERT OR IGNORE INTO identity VALUES (1,?)", (identity,))
            if db.execute("SELECT fingerprint FROM identity").fetchone()[0] != identity:
                raise Problem(503, "account_changed")
            return host, snapshot["data"]
        except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
            raise Problem(503, "offline") from None

    def catalog(self):
        with closing(self.connect()) as db, db:
            return self.read_catalog(db)

    def read_catalog(self, db):
        host, data = self.host(db)
        check_inbox(self.inbox, self.control / "requests")
        projects = {}
        for item in data.get("projects", []):
            pid = item.get("project_id")
            if (item.get("host_id") == "local" and pid in self.projects
                    and item.get("listed_in_codex") is not False):
                projects[pid] = {"id": pid, "title": item.get("label") or pid, "threads": []}
        seen = set()
        for chat in data.get("chats", []):
            pid, tid = chat.get("project_id"), chat.get("thread_id")
            if (chat.get("host_id") != "local" or pid not in projects or not uuid_string(tid)
                    or not chat.get("cwd") or (self.threads is not None and tid not in self.threads)):
                continue
            if tid in seen:
                raise Problem(503, "ambiguous_snapshot")
            seen.add(tid)
            projects[pid]["threads"].append({"id": tid, "title": chat.get("codex_title") or chat.get("title") or tid})
        return host, list(projects.values())

    def allowed(self, pid, tid, db):
        host, projects = self.read_catalog(db)
        if not any(p["id"] == pid and any(t["id"] == tid for t in p["threads"]) for p in projects):
            raise Problem(404, "unknown_binding")
        return host

    def submit(self, body):
        if not isinstance(body, dict) or set(body) != {"request_id", "project_id", "thread_id", "text"}:
            raise Problem(400, "invalid_message")
        rid, pid, tid, text = (body[k] for k in ("request_id", "project_id", "thread_id", "text"))
        if (not uuid_string(rid) or not uuid_string(tid) or not isinstance(pid, str) or not pid
                or len(pid) > 256 or not isinstance(text, str) or not text.strip() or len(text) > 8000):
            raise Problem(400, "invalid_message")
        fingerprint = hashlib.sha256(text.encode()).hexdigest()
        with closing(self.connect()) as db, db:
            # Serialize the readiness check and reservation. A failed check cannot cause a
            # concurrent replay of an already accepted request to be reported as unsent.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM delivery WHERE request_id=?", (rid,)).fetchone()
            if not row:
                host = self.allowed(pid, tid, db)
                job_id = secrets.token_hex(16)
                request = dict(id=job_id, action="send", threadId=tid, projectId=pid,
                               accountKey=host["accountKey"], text=text,
                               expiresAt=int(time.time()*1000)+60000)
                if host.get("alignment"):
                    request["alignmentBinding"] = host["alignment"]["binding"]
                with staged_request(self.inbox, request) as tmp:
                    db.execute("""INSERT INTO delivery
                        (request_id,project_id,thread_id,fingerprint,job_id,created,status)
                        VALUES (?,?,?,?,?,?,'pending')""",
                        (rid, pid, tid, fingerprint, job_id, time.time()))
                    db.commit()  # Durable before the native worker can see the .json job.
                    try:
                        tmp.rename(self.inbox / (job_id + ".json"))
                    except OSError:
                        # A host filesystem error can occur after publication. Never re-enqueue.
                        db.execute("UPDATE delivery SET status='uncertain',error='delivery_uncertain' WHERE request_id=? AND status='pending'", (rid,))
            elif (row["thread_id"], row["project_id"], row["fingerprint"]) != (tid, pid, fingerprint):
                raise Problem(409, "request_conflict")
        return self.get(rid)

    def recent(self, body):
        if not isinstance(body, dict) or set(body) != {"project_id", "thread_id"}:
            raise Problem(400, "invalid_target")
        pid, tid = body["project_id"], body["thread_id"]
        if not isinstance(pid, str) or not uuid_string(tid):
            raise Problem(400, "invalid_target")
        with closing(self.connect()) as db, db:
            host = self.allowed(pid, tid, db)
            key = (host["accountKey"], pid, tid)
            with self.history_lock:
                now = time.monotonic()
                self.history_jobs = {k: v for k, v in self.history_jobs.items() if now < v[1]}
                active = self.history_jobs.get(key)
                if not active:
                    job_id = secrets.token_hex(16)
                    request = dict(id=job_id, action="history", threadId=tid, projectId=pid,
                                   accountKey=host["accountKey"], expiresAt=int(time.time()*1000)+60000)
                    if host.get("alignment"):
                        request["alignmentBinding"] = host["alignment"]["binding"]
                    with staged_request(self.inbox, request) as tmp:
                        tmp.rename(self.inbox / (job_id + ".json"))
                    self.history_jobs[key] = (job_id, now + 65)
                    return {"status": "pending", "items": []}
                job_id, expires = active
                try:
                    job = read_object(self.control / "jobs" / (job_id + ".json"), 4 * 1024 * 1024)
                except FileNotFoundError:
                    return {"status": "pending", "items": []}
                if job.get("id") != job_id or job.get("threadId") != tid or job.get("action") != "history":
                    raise Problem(502, "history_mismatch")
                if job.get("state") in ("running", "pending"):
                    return {"status": "pending", "items": []}
                if job.get("state") != "done" or not isinstance(job.get("messages"), list):
                    self.history_jobs.pop(key, None)
                    raise Problem(503, "history_unavailable")
                self.history_jobs[key] = (job_id, min(expires, now + 12))
            messages = [m for m in job["messages"][-24:] if isinstance(m, dict)
                        and isinstance(m.get("turnId"), str) and isinstance(m.get("text"), str)
                        and m.get("role") in ("user", "assistant") and m.get("final", True)]
            # Recover the web receipt by native identity, including queue jobs whose
            # final receipt hasn't reached the collector yet. Identical text is valid.
            matched = {}
            for m in messages:
                turn = m["turnId"]
                if turn in matched:
                    continue
                client = m.get("clientId")
                job_key = uuid.UUID(client).hex if uuid_string(client) else None
                row = db.execute("""SELECT request_id FROM delivery WHERE project_id=? AND thread_id=?
                                  AND (job_id=? OR turn_id=?) LIMIT 1""", (pid, tid, job_key, turn)).fetchone()
                if row:
                    matched[turn] = row[0]
            return {"status": "ready", "items": [dict(role=m["role"], text=m["text"][:12000],
                    turn_id=m["turnId"], request_id=matched.get(m["turnId"])) for m in messages]}

    def recover_reply(self, db, row, turn):
        # A long adapter outage can outlast the host's three-minute reply retention.
        # Ask only for read-only history and accept only the final item of the exact native turn.
        history_id = hashlib.sha256(("timet-history-" + row["job_id"]).encode()).hexdigest()[:32]
        try:
            history = read_object(self.control / "jobs" / (history_id + ".json"), 4 * 1024 * 1024)
        except FileNotFoundError:
            history = {}
        except (ValueError, OSError):
            return None
        if history:
            if (history.get("id") != history_id or history.get("action") != "history"
                    or history.get("threadId") != row["thread_id"] or history.get("state") != "done"):
                return None
            for item in reversed(history.get("messages", [])):
                if (item.get("turnId") == turn and item.get("role") == "assistant"
                        and item.get("final", True) and isinstance(item.get("text"), str)):
                    # AgentsUse caps a history item at 12,000 characters; a capped item is ambiguous.
                    return item["text"] if len(item["text"]) < 12000 else None
            return None
        if row["recovery_at"] is not None:
            return None
        try:
            with db:
                host = self.allowed(row["project_id"], row["thread_id"], db)
        except Problem:
            return None
        with db:
            won = db.execute("UPDATE delivery SET recovery_at=? WHERE request_id=? AND recovery_at IS NULL",
                             (time.time(), row["request_id"])).rowcount
        if won:
            request = dict(id=history_id, action="history", threadId=row["thread_id"],
                           projectId=row["project_id"], accountKey=host["accountKey"],
                           expiresAt=int(time.time()*1000) + 60000)
            if host.get("alignment"):
                request["alignmentBinding"] = host["alignment"]["binding"]
            try:
                with staged_request(self.inbox, request) as tmp:
                    tmp.rename(self.inbox / (history_id + ".json"))
            except Problem:
                with db:
                    db.execute("UPDATE delivery SET recovery_at=NULL WHERE request_id=?", (row["request_id"],))
            except OSError:
                pass
        return None

    def refresh(self, db, row):
        if row["status"] in ("completed", "failed"):
            return
        try:
            job = read_object(self.control / "jobs" / (row["job_id"] + ".json"), 4 * 1024 * 1024)
        except FileNotFoundError:
            if row["created"] + 75 > time.time():
                return
            job = {}
        except (OSError, ValueError):
            return  # The original reservation remains. A later poll can read the receipt.
        status, reply, turn, error = "uncertain", None, row["turn_id"], "delivery_uncertain"
        if (job.get("id") == row["job_id"] and job.get("threadId") == row["thread_id"]
                and job.get("action") == "send"
                and job.get("projectId", row["project_id"]) == row["project_id"]
                and (not turn or job.get("turnId", turn) == turn)):
            turn = job.get("turnId") or turn
            phase = job.get("state")
            if phase == "done" and turn:
                if isinstance(job.get("text"), str) and not job.get("redacted"):
                    status, reply, error = "completed", job["text"], None
                else:
                    reply = self.recover_reply(db, row, turn)
                    if reply is None:
                        error = "reply_unavailable"
                    else:
                        status, error = "completed", None
            elif phase == "failed":
                status, error = "failed", job.get("error") or "failed"
            elif phase in ("pending", "queued", "running", "paused"):
                status, error = "pending", ("awaiting_desktop" if phase == "paused" or job.get("approval") else None)
        with db:
            db.execute("""UPDATE delivery SET status=?,reply=?,turn_id=?,error=? WHERE request_id=?
                AND status IN ('pending','uncertain')""", (status, reply, turn, error, row["request_id"]))

    def get(self, rid):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM delivery WHERE request_id=?", (rid,)).fetchone()
            if not row or row["project_id"] not in self.projects or (self.threads is not None and row["thread_id"] not in self.threads):
                raise Problem(404, "unknown_request")
            self.refresh(db, row)
            row = db.execute("""SELECT request_id,project_id,thread_id,status,reply,turn_id,error
                FROM delivery WHERE request_id=?""", (rid,)).fetchone()
            return dict(row)

    def collect(self, stop):
        # Native jobs redact content after three minutes; persist final replies even when a phone sleeps.
        while not stop.wait(2):
            try:
                with closing(self.connect()) as db:
                    rows = db.execute("""SELECT * FROM delivery WHERE status='pending' OR
                        (status='uncertain' AND created>?)""", (time.time() - 86400,)).fetchall()
                    for row in rows:
                        self.refresh(db, row)
            except (OSError, sqlite3.Error, ValueError):
                continue


class HTTP(BaseHTTPRequestHandler):
    server_version = "TimeTBridge"
    sys_version = ""

    def respond(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def handle_api(self):
        try:
            if (self.headers.get("Origin") is not None or
                    not hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                            self.server.authorization)):
                raise Problem(401, "unauthorized")
            if self.command == "GET" and self.path == "/v1/catalog":
                _, projects = self.server.adapter.catalog()
                response = {"projects": projects}
            elif self.command == "POST" and self.path in ("/v1/messages", "/v1/history"):
                if self.headers.get_content_type() != "application/json":
                    raise Problem(415, "expected_json")
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 131072:
                    raise Problem(400, "invalid_message")
                body = json.loads(self.rfile.read(length))
                response = (self.server.adapter.recent(body) if self.path == "/v1/history"
                            else self.server.adapter.submit(body))
            elif self.command == "GET" and self.path.startswith("/v1/messages/") and uuid_string(self.path[13:]):
                response = self.server.adapter.get(self.path[13:])
            else:
                raise Problem(404, "not_found")
            self.respond(200, response)
        except Problem as error:
            self.respond(error.status, {"error": error.code})
        except (UnicodeError, ValueError, RecursionError):
            self.respond(400, {"error": "invalid_message"})
        except (OSError, sqlite3.Error):
            # Unexpected I/O may follow publication; reconcile using the same request ID.
            self.respond(502, {"error": "delivery_unknown"})

    do_GET = do_POST = handle_api

    def log_message(self, format, *args):
        # No private chat content, request headers or request IDs in access logs.
        pass


def make_server(address, adapter, token):
    if len(token) < 32 or not token.isascii():
        raise ValueError("Configure a private bridge token of at least 32 ASCII characters")
    server = ThreadingHTTPServer(address, HTTP)
    server.adapter = adapter
    server.authorization = ("Bearer " + token).encode()
    return server


def allowed_ids(variable, required=False):
    raw = os.environ.get(variable)
    if raw is None and not required:
        return None
    ids = json.loads(raw or "[]")
    if not isinstance(ids, list) or not ids or not all(isinstance(k, str) and k and len(k) <= 256 for k in ids):
        raise ValueError("Expected a nonempty JSON allowlist in " + variable)
    return frozenset(ids)


def main():
    os.umask(0o077)
    token_file = os.environ.get("TIMET_CODEX_BRIDGE_TOKEN_FILE")
    account_file = os.environ.get("TIMET_CODEX_ACCOUNT_KEY_FILE")
    token = Path(token_file).read_text().strip() if token_file else os.environ.get("TIMET_CODEX_BRIDGE_TOKEN", "")
    adapter = Adapter(os.environ.get("TIMET_CODEX_CONTROL_DIR", "/atlas/control"),
                      os.environ.get("TIMET_CODEX_LIVE_DIR", "/atlas/live"),
                      os.environ.get("TIMET_CODEX_STATE_DIR", "/data"),
                      allowed_ids("TIMET_CODEX_PROJECT_IDS", True), allowed_ids("TIMET_CODEX_THREAD_IDS"),
                      Path(account_file).read_text().strip() if account_file else None,
                      request_dir=os.environ.get("TIMET_CODEX_REQUEST_DIR"))
    address = os.environ.get("TIMET_CODEX_BRIDGE_BIND", "127.0.0.1")
    server = make_server((address, int(os.environ.get("TIMET_CODEX_BRIDGE_PORT", 8765))), adapter, token)
    stop = threading.Event()
    collector = threading.Thread(target=adapter.collect, args=(stop,), daemon=True)
    collector.start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
