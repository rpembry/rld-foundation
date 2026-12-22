#!/usr/bin/python3
"""Local notification broker for the private Fedora guest."""

import argparse
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import socket
import sqlite3
import stat
import struct
import sys
import time
from urllib.parse import urlencode
import uuid
from zoneinfo import ZoneInfo

HOME = Path.home()
POLICY = HOME / ".config/rld/notifications.json"
CREDENTIALS = HOME / ".config/rld/pushover.env"
MAX_PENDING = 128
MAX_ATTEMPTS = 4
DAY = 86400
MAX_LINE = 8192


def private_dir(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe directory")


def private_read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("unsafe file")
        return file.read()


def policy(path, now, *, forecast=False):
    """Return minimum gap and end of quiet time, or None to hold all pushes."""
    try:
        data = json.loads(private_read(path))
        if not isinstance(data, dict) or data.get("enabled") is not True:
            return None
        gap = data.get("min_interval_seconds", 300)
        if type(gap) is not int or not 5 <= gap <= DAY:
            return None
        window = data["quiet_hours"]
        if window is None:  # Explicitly disabled in the shared host policy.
            return gap, None
        zone = ZoneInfo(window["timezone"])
        start, end = window["start"], window["end"]
        if start == end or not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in (start, end)):
            return None

        def quiet(timestamp):
            minute = datetime.fromtimestamp(timestamp, zone).strftime("%H:%M")
            return (start <= minute < end) if start < end else (minute >= start or minute < end)

        if not quiet(now):
            return gap, None
        if not forecast:
            return gap, True
        # Walk real minutes to account for skipped or repeated local times.
        for boundary in range(int(now // 60) * 60 + 60, int(now) + 3 * DAY, 60):
            if not quiet(boundary):
                return gap, datetime.fromtimestamp(boundary, zone).isoformat()
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        pass
    return None


def clean(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError()
    value.encode("utf-8")
    text = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    text = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [redacted]", text)
    text = re.sub(r"""(?i)([\w.-]*(?:key|password|token|secret|authorization)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,&;]+)""",
                  r"\1[redacted]", text)
    return text[:limit]


def prepare(request):
    fields = {"source", "key", "title", "message", "reason", "essential"}
    if not isinstance(request, dict) or request.keys() - fields:
        raise ValueError()
    source, key = request.get("source", "guest"), request.get("key", "")
    if not isinstance(source, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", source):
        raise ValueError()
    if not isinstance(key, str) or len(key) > 128:
        raise ValueError()
    title = clean(request.get("title", "RLD Workstation"), 80)
    body = clean(request.get("message"), 1024)
    reason = clean(request.get("reason", ""), 256)
    essential = request.get("essential", False)
    if not title or not body or type(essential) is not bool or (essential and not reason):
        raise ValueError()
    values = (source, title, body, essential, reason)
    fingerprint = hashlib.sha256(json.dumps(values).encode()).hexdigest()
    identity = hashlib.sha256(json.dumps((source, key or fingerprint)).encode()).hexdigest()
    return identity, fingerprint, values


def credentials():
    values = {}
    for line in private_read(CREDENTIALS).splitlines():
        key, _, value = line.strip().removeprefix("export ").partition("=")
        key = key.strip()
        if key in {"PUSHOVER_API_TOKEN", "PUSHOVER_USER_KEY"}:
            if key in values:
                raise ValueError()
            values[key] = " ".join(shlex.split(value, comments=True))
    if len(values) != 2 or not all(re.fullmatch("[A-Za-z0-9]{30}", v) for v in values.values()):
        raise ValueError()
    return values["PUSHOVER_API_TOKEN"], values["PUSHOVER_USER_KEY"]


def deliver(item):
    """Never replay a submission whose remote outcome is uncertain."""
    try:
        from pushover_history import notification
        token, user = credentials()
    except (ImportError, OSError, ValueError):
        return "configuration_error"
    title, body = item["title"], item["body"]
    payload = urlencode(dict(token=token, user=user, title=title, message=body, priority=item["essential"]))
    with notification("rld." + item["source"], title, body, secrets=(token, user)) as receipt:
        try:
            with closing(http.client.HTTPSConnection("api.pushover.net", timeout=15)) as client:
                try:
                    client.connect()
                except OSError as error:
                    raise BeforeSubmission() from error
                client.request("POST", "/1/messages.json", payload, {"Content-Type": "application/x-www-form-urlencoded"})
                with client.getresponse() as response:
                    if 400 <= response.status < 500:
                        receipt["status"] = "rejected"
                        return "rejected"
                    if response.status != 200:
                        raise ValueError()
                    result = json.loads(response.read(8192))
                    if not isinstance(result, dict) or type(result.get("status")) is not int:
                        raise ValueError()
                    if result["status"] != 1:
                        receipt["status"] = "rejected"
                        return "rejected"
                    receipt["reference"] = result.get("request")
                    return "accepted"
        except (OSError, ValueError, RecursionError, http.client.HTTPException) as error:
            raise Unconfirmed() from error


class BeforeSubmission(Exception):
    """Transport failed before the first HTTP request byte. Retrying is safe."""


class Unconfirmed(Exception):
    """A request may have reached the remote service."""


class Queue:
    def __init__(self, path, *, dry_run=False, policy_path=POLICY):
        self.dry_run, self.policy_path = dry_run, policy_path
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS notices (
                id TEXT PRIMARY KEY, identity TEXT UNIQUE, fingerprint TEXT, source TEXT,
                title TEXT, body TEXT, essential INTEGER, reason TEXT, created INTEGER,
                state TEXT, due INTEGER, attempts INTEGER DEFAULT 0, attempted INTEGER)""")
            self.db.execute("UPDATE notices SET state='unknown' WHERE state='sending'")

    def earliest(self, essential, gap):
        last = self.db.execute("SELECT max(attempted) FROM notices WHERE essential=?", (essential,)).fetchone()[0]
        return (last + gap) if last else 0

    def enqueue(self, request, now):
        try:
            identity, fingerprint, values = prepare(request)
        except ValueError:
            return dict(ok=False, error="invalid_request")
        essential = values[3]
        reply = dict(ok=True, essential=essential, dry_run=self.dry_run)
        with self.db:
            self.db.execute("""DELETE FROM notices WHERE state NOT IN ('sending','pending')
                               AND coalesce(attempted,created) <= ?""", (now - DAY,))
            prior = self.db.execute("SELECT * FROM notices WHERE identity=?", (identity,)).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    return dict(ok=False, error="key_conflict")
                return dict(reply, id=prior["id"], status="duplicate", state=prior["state"])
            pending = self.db.execute("SELECT count(*) FROM notices WHERE state IN ('sending','pending')").fetchone()[0]
            if pending >= MAX_PENDING:
                return dict(ok=False, error="queue_full")
            reply.update(id=uuid.uuid4().hex, status="queued")
            self.db.execute("""INSERT INTO notices
                (id,identity,fingerprint,source,title,body,essential,reason,created,state,due)
                VALUES (?,?,?,?,?,?,?,?,?,'pending',?)""",
                            (reply["id"], identity, fingerprint, *values, now, now))
        config = policy(self.policy_path, now, forecast=True)
        if not config:
            reply.update(status="held_policy")
        elif config[1] and not essential:
            reply.update(status="deferred_quiet_hours", deferred_until=config[1])
        elif (earliest := self.earliest(essential, config[0])) > now:
            reply.update(status="deferred_rate_limit", deferred_until=datetime.fromtimestamp(earliest, timezone.utc).isoformat())
        return reply

    async def process(self, now):
        if not self.db.execute("SELECT 1 FROM notices WHERE state='pending' AND due<=?", (now,)).fetchone():
            return
        config = policy(self.policy_path, now)
        if not config:
            return
        gap, quiet = config
        for essential in (1, 0):
            if (quiet and not essential) or self.earliest(essential, gap) > now:
                continue
            item = self.db.execute("""SELECT * FROM notices WHERE state='pending' AND due<=?
                                      AND essential=? ORDER BY created,rowid LIMIT 1""", (now, essential)).fetchone()
            if item:
                break
        else:
            return
        with self.db:
            self.db.execute("UPDATE notices SET attempted=?,attempts=attempts+1,state='sending' WHERE id=?", (now, item["id"]))
        due = now
        try:
            state = "simulated" if self.dry_run else await asyncio.to_thread(deliver, dict(item))
        except BeforeSubmission:
            state = "pending" if item["attempts"] + 1 < MAX_ATTEMPTS else "failed"
            due = now + max(gap, 60 * 2 ** item["attempts"])
        except Exception:
            state = "unknown"
        with self.db:
            self.db.execute("UPDATE notices SET state=?,due=? WHERE id=?", (state, due, item["id"]))
        print(json.dumps(dict(id=item["id"], state=state, essential=bool(essential))), flush=True)


async def handle(queue, reader, writer):
    try:
        peer = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        if struct.unpack("3i", peer)[1] != os.getuid():
            return
        while True:
            try:
                line = await reader.readline()
            except ValueError:
                writer.write(b'{"ok":false,"error":"invalid_request"}\n')
                await writer.drain()
                return
            if not line.endswith(b"\n"):
                return
            try:
                request = json.loads(line.decode("utf-8"))
                if request == {"action": "health"}:
                    reply = dict(ok=True, dry_run=queue.dry_run, policy_valid=bool(policy(queue.policy_path, time.time())))
                else:
                    reply = queue.enqueue(request, int(time.time()))
            except (ValueError, RecursionError):
                reply = dict(ok=False, error="invalid_request")
            except sqlite3.Error:
                reply = dict(ok=False, error="unavailable")
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


async def serve(path, database, dry_run):
    private_dir(path.parent)
    with (path.parent / "notify.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.is_socket() and not path.is_symlink():
            path.unlink()
        elif os.path.lexists(path):
            raise ValueError("occupied socket path")
        queue = Queue(database, dry_run=dry_run)
        async with await asyncio.start_unix_server(
                lambda reader, writer: handle(queue, reader, writer), path, limit=MAX_LINE):
            path.chmod(0o600)
            try:
                while True:
                    await queue.process(int(time.time()))
                    await asyncio.sleep(2)
            finally:
                queue.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["serve", "status"])
    parser.add_argument("--dry-run", action="store_true", help="Use a separate database and simulate all deliveries")
    parser.add_argument("--details", action="store_true", help="Show sanitized titles, bodies and local override reasons")
    args = parser.parse_args()
    os.umask(0o077)
    path = HOME / ".local/state/rld/notify" / ("dry-run.sqlite3" if args.dry_run else "queue.sqlite3")
    if args.action == "serve":
        private_dir(path.parent)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        asyncio.run(serve(Path(os.environ["XDG_RUNTIME_DIR"]) / "rld/notify.sock", path, args.dry_run))
    else:
        config = policy(POLICY, time.time(), forecast=True)
        result = dict(dry_run=args.dry_run, notices=[], policy={
            "enabled_and_valid": config is not None,
            "min_interval_seconds": config[0] if config else None,
            "quiet_until": config[1] if config else None,
        })
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                fields = "id,source,essential,created,state,due,attempts,attempted"
                if args.details:
                    fields += ",title,body,reason"
                result["notices"] = [dict(row) for row in db.execute(f"SELECT {fields} FROM notices ORDER BY created DESC")]
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
