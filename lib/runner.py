#!/usr/bin/python3 -IB
"""Fedora guest script runner. State, retries and credentials stay off the image."""

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import runtime

BASE = "localhost/rld-scripts:1"
STATE = Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local/state")) / "rld/scripts"
NOTIFY = "/usr/local/bin/rld-notify"
LABEL = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}"


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def ledger():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(STATE / "jobs.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            job_id TEXT PRIMARY KEY, state TEXT NOT NULL,
            last_success_at TEXT, last_failure_at TEXT);
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY, job_id TEXT, host TEXT, started_at TEXT,
            finished_at TEXT, status TEXT, exit_code INTEGER, phase TEXT,
            backend TEXT, script_sha256 TEXT, image TEXT, dry_run INTEGER,
            notices INTEGER, accepted INTEGER, events TEXT, schema_version INTEGER DEFAULT 1);
        CREATE INDEX IF NOT EXISTS job_runs ON runs(job_id);
    """)
    return db


def history(db, args):
    query = """SELECT r.*, j.last_success_at, j.last_failure_at FROM runs r
               JOIN jobs j USING(job_id)"""
    values = []
    if args.job:
        query += " WHERE r.job_id=?"
        values.append(args.job)
    query += " ORDER BY r.rowid DESC LIMIT ?"
    for row in db.execute(query, (*values, args.limit)):
        data = dict(row)
        data["events"] = json.loads(data["events"] or "[]")
        print(json.dumps(data))
    return 0


def engine():
    name = os.getenv("RLD_ENGINE") or ("podman" if shutil.which("podman") else "docker")
    if name not in ("podman", "docker") or not shutil.which(name):
        raise ValueError("Install Podman or Docker or use run --local")
    return name


def build():
    tool = engine()
    with tempfile.TemporaryDirectory(prefix="build-", dir=STATE) as directory:
        root = Path(directory)
        digest = runtime.build_layer(root / "runtime.tar")
        shutil.copyfile(ROOT / "Dockerfile", root / "Dockerfile")
        cmd = [tool, "build", "--network=none", "-t", BASE]
        if tool == "podman":
            cmd += ["--timestamp=0"]
        subprocess.run([*cmd, str(root)], check=True, timeout=300)
        print(json.dumps({"image": BASE, "runtime_sha256": digest}))
    return 0


def execute(args, request):
    container = "rld-" + request["run_id"]
    if args.local:
        cmd = ["/usr/bin/python3", "-IB", str(ROOT / "rld.py")]
    else:
        cmd = [engine(), "run", "--rm", "--name", container, "--pull=never",
               "--network=none", "--read-only", "--cap-drop=ALL", "--pids-limit=128",
               "--security-opt=no-new-privileges", "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m",
               "--user=1000:1000", "-i", args.image]
    payload = json.dumps(request, allow_nan=False).encode()
    process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=None if args.diagnostics else subprocess.DEVNULL,
                               start_new_session=True)
    try:
        output, _ = process.communicate(payload, timeout=args.timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        if not args.local:
            subprocess.run([cmd[0], "rm", "-f", container], capture_output=True, timeout=20)
        raise
    if process.returncode:
        if not args.diagnostics:
            print("Job failed. Use --diagnostics on a safe retry for details.", file=sys.stderr)
        return (process.returncode if process.returncode > 0 else 128 - process.returncode), {}
    reply = json.loads(output)
    if (not isinstance(reply, dict) or reply.get("run_id") != request["run_id"]
            or reply.get("schema_version") != 1 or not isinstance(reply.get("state"), dict)
            or not isinstance(reply.get("events"), list) or not isinstance(reply.get("notices"), list)):
        raise ValueError("Invalid job reply")
    return 0, reply


def send_notice(args, job, notice):
    if not isinstance(notice, dict):
        raise ValueError("Invalid notification")
    fields = ["title", "message", "key", "reason"]
    if not all(isinstance(notice.get(field), str) for field in fields):
        raise ValueError("Invalid notification text")
    cmd = [NOTIFY, "--title", notice["title"], "--message", notice["message"],
           "--source", job]
    if notice["key"]:
        cmd += ["--key", notice["key"]]
    if notice.get("essential"):
        if not args.allow_essential or not notice["reason"].strip():
            raise ValueError("Essential delivery needs an explicit grant and reason")
        cmd += ["--essential", "--reason", notice["reason"]]
    return subprocess.run(cmd, timeout=15, capture_output=True).returncode == 0


def run(db, args):
    builtin = ROOT / "examples" / (args.job + ".py")
    path = builtin if re.fullmatch(LABEL, args.job) and builtin.is_file() else Path(args.job)
    if path.suffix != ".py" or not path.is_file():
        raise ValueError("Choose a built-in job or a .py file")
    job = args.name or path.stem
    if not re.fullmatch(LABEL, job):
        raise ValueError("Use --name with a short job identifier")
    if not re.fullmatch(r"[a-z0-9][a-zA-Z0-9._:/@-]*", args.image):
        raise ValueError("Invalid local image name")
    if args.timeout <= 0:
        raise ValueError("Timeout must be positive")
    config = json.loads(args.config.read_text()) if args.config else {}
    if not isinstance(config, dict):
        raise ValueError("Configuration must be a JSON object")
    script = path.read_bytes()
    summary = {"job_id": job, "run_id": uuid.uuid4().hex, "started_at": now(),
               "dry_run": args.dry_run}
    uid = summary["run_id"]
    backend = "local" if args.local else engine()
    with (STATE / (job + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps(dict(summary, status="skipped", reason="busy")))
            return 75
        with db:
            db.execute("INSERT OR IGNORE INTO jobs(job_id, state) VALUES(?, '{}')", (job,))
            # Owning the lock proves no prior runner for this ID is still active.
            db.execute("""UPDATE runs SET status='unknown', phase='interrupted'
                          WHERE job_id=? AND status='running'""", (job,))
            db.execute("""INSERT INTO runs(run_id,job_id,host,started_at,status,phase,
                          backend,script_sha256,image,dry_run)
                          VALUES(?,?,?,?,'running','execute',?,?,?,?)""",
                       (uid, job, socket.gethostname(), summary["started_at"], backend,
                        hashlib.sha256(script).hexdigest(), None if args.local else args.image,
                        int(args.dry_run)))
            state = json.loads(db.execute("SELECT state FROM jobs WHERE job_id=?", (job,)).fetchone()[0])
        phase, code, reply = "execute", 125, {}
        try:
            request = dict(summary, script=script.decode(), config=config, argv=args.argv, state=state)
            code, reply = execute(args, request)
        except subprocess.TimeoutExpired:
            phase, code = "timeout", 124
        except KeyboardInterrupt:
            phase, code = "interrupted", 130
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print("Runner error:", type(exc).__name__, file=sys.stderr)
        pending, accepted = reply.get("notices", []), 0
        if code == 0:
            phase = "preview" if args.dry_run else "complete"
            if not args.dry_run:
                for notice in pending:
                    try:
                        accepted += int(send_notice(args, job, notice))
                    except (OSError, ValueError, subprocess.SubprocessError):
                        pass
                if accepted != len(pending):
                    phase, code = "notification", 69
        status = "success" if code == 0 else "failed"
        at = now()
        with db:
            db.execute("""UPDATE runs SET finished_at=?, status=?, exit_code=?,
                           phase=?, notices=?, accepted=?, events=? WHERE run_id=?""",
                       (at, status, code, phase, len(pending), accepted,
                        json.dumps(reply.get("events", [])), uid))
            if not args.dry_run:
                if code == 0:
                    db.execute("UPDATE jobs SET state=?, last_success_at=? WHERE job_id=?",
                               (json.dumps(reply["state"]), at, job))
                else:
                    db.execute("UPDATE jobs SET last_failure_at=? WHERE job_id=?", (at, job))
        print(json.dumps(dict(summary, status=status, phase=phase, exit_code=code,
                              backend=backend, notices=len(pending), accepted=accepted,
                              result=reply.get("result"))))
        return code


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="action")
    commands.add_parser("build", help="build the offline script image")
    run_cmd = commands.add_parser("run", help="run demo, capacity or a Python source file")
    run_cmd.add_argument("job")
    run_cmd.add_argument("--local", action="store_true", help="use guest Python directly")
    run_cmd.add_argument("--image", default=BASE)
    run_cmd.add_argument("--name", help="stable ID for state, lock and history")
    run_cmd.add_argument("--dry-run", action="store_true")
    run_cmd.add_argument("--diagnostics", action="store_true",
                         help="show script and engine stderr, which may include private information")
    run_cmd.add_argument("--allow-essential", action="store_true",
                         help="allow this trusted job to request quiet-time overrides with a reason")
    run_cmd.add_argument("--timeout", type=int, default=300, metavar="SECONDS")
    run_cmd.add_argument("--config", type=Path)
    hist = commands.add_parser("history", help="inspect durable run summaries")
    hist.add_argument("job", nargs="?")
    hist.add_argument("--limit", type=int, default=20)
    argv = sys.argv[1:]
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    args.argv = argv[split + 1:]
    try:
        db = ledger()
        if args.action == "build":
            return build()
        if args.action == "history":
            return history(db, args)
        return run(db, args)
    except (RuntimeError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(str(exc) if isinstance(exc, (RuntimeError, ValueError)) else type(exc).__name__,
              file=sys.stderr)
        return 125


if __name__ == "__main__":
    sys.exit(main())
