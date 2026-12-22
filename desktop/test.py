#!/usr/bin/python3
"""Synthetic persistence, presentation, lifecycle and concurrency checks."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent


def run(*args, payload=""):
    return subprocess.run([HERE / "rld-notices", *args], input=payload, text=True,
                          env=env, capture_output=True, check=True).stdout


def rows(*args):
    return json.loads(run("list", "--json", *args))


with tempfile.TemporaryDirectory() as tmp:
    env = {"PATH": "/usr/bin", "HOME": tmp, "XDG_STATE_HOME": tmp, "LANG": "C.UTF-8"}
    assert rows() == []
    run("add", "--title", "First", "--source", "Jobs", payload="Test_100% ß\n")
    assert rows("--search", "_100% SS")[0]["body"] == "Test_100% ß"
    assert not rows("--search", "____")
    event = {"source": "Fixture", "title": "Desktop", "body": "<b>Test</b> &amp; unit",
             "urgency": "high", "markup": True, "key": "example"}
    run("_ingest", payload=json.dumps([event]))
    assert rows()[0]["body"] == "Test & unit"
    run("read", "2")
    run("_ingest", payload=json.dumps([event]))
    assert len(rows("--view", "unread")) == 1
    event["title"] = "Updated"
    run("_ingest", payload=json.dumps([event]))
    assert len(rows("--view", "unread")) == 2 and rows()[0]["title"] == "Updated"
    run("archive", "2")
    assert len(rows()) == 1 and rows("--view", "archive")[0]["seen"] == 1
    run("restore", "2")
    run("unread", "2")
    assert len(rows("--view", "unread")) == 2
    run("delete", "2")
    assert len(rows("--view", "all")) == 1
    jobs = [subprocess.Popen([HERE / "rld-notices", "add", "--title", str(i)],
                             stdin=subprocess.DEVNULL, env=env) for i in range(8)]
    assert all(job.wait() == 0 for job in jobs)
    assert len(rows()) == 9
    folder = Path(tmp) / "rld-notices"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "inbox.sqlite3").stat().st_mode) == 0o600
    print("PASS ingestion, search, replacement, read/archive/restore/delete, concurrent saves, privacy modes")
