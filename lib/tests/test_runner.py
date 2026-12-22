"""No network, container service, host state or real notification access."""

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

LIB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LIB))
import runner


class RunnerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=os.environ.get("RLD_TEST_TMPDIR"))
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.runner = LIB / "runner.py"
        self.options = dict(capture_output=True, text=True, timeout=15,
                            env={"PATH": "/usr/bin:/bin", "XDG_STATE_HOME": str(self.state)})

    def call(self, *args, code=0):
        proc = subprocess.run(["/usr/bin/python3", "-IB", self.runner, *args], **self.options)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_state_history_and_args(self):
        cfg = self.state / "config.json"
        cfg.write_text('{"message":"sensitive-test-token"}')
        first = self.call("run", "demo", "--local", "--config", cfg, "--", "--ignored")[0]
        self.assertEqual(first["result"], {"args": 1, "message": "sensitive-test-token",
                                           "dry_run": False, "counter": 1})
        second = self.call("run", "demo", "--local")[0]
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(second["result"]["counter"], 2)
        entries = self.call("history", "demo")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["events"][-1]["counts"]["previous"], 1)
        self.assertNotIn("sensitive-test-token", json.dumps(entries))
        self.assertEqual((self.state / "rld/scripts/jobs.sqlite3").stat().st_mode & 0o777, 0o600)

    def test_preview_has_no_effects(self):
        for _ in range(2):
            preview = self.call("run", "capacity", "--local", "--dry-run", "--config",
                                LIB / "examples/capacity.json", "--", "--free-gib", "7")[0]
            self.assertEqual((preview["phase"], preview["notices"], preview["accepted"]),
                             ("preview", 1, 0))
        self.assertIsNone(self.call("history", "capacity")[0]["last_success_at"])

    def test_failure_preserves_state(self):
        self.call("run", "demo", "--local")
        job = self.state / "fail.py"
        job.write_text("def main(job):\n    job.state['runs']=500\n    raise RuntimeError()\n")
        self.call("run", job, "--local", "--name", "demo", code=1)
        entry = self.call("history", "demo")[0]
        self.assertEqual(entry["status"], "failed")
        self.assertIsNotNone(entry["last_success_at"])
        self.assertIsNotNone(entry["last_failure_at"])
        self.assertEqual(self.call("run", "demo", "--local")[0]["result"]["counter"], 2)

    def test_timeout(self):
        job = self.state / "wait.py"
        job.write_text("import time\ndef main(job): time.sleep(20)\n")
        result = self.call("run", job, "--timeout", "1", "--local", code=124)[0]
        self.assertEqual(result["phase"], "timeout")

    def test_serialization(self):
        import fcntl
        path = self.state / "rld/scripts"
        path.mkdir(parents=True)
        with (path / "demo.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.call("run", "demo", "--local", code=75)[0]["status"], "skipped")

    def test_container_protocol(self):
        # Fake the engine only. The real Python worker still processes the JSON.
        fake = self.state / "podman"
        fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" >\"$XDG_STATE_HOME/flags\"\n"
                        "exec /usr/bin/python3 -IB \"$WORKER\"\n")
        fake.chmod(0o700)
        self.options["env"].update(PATH=str(self.state) + ":/usr/bin:/bin",
                                   WORKER=str(LIB / "rld.py"))
        result = self.call("run", "demo")[0]
        self.assertEqual(result["backend"], "podman")
        self.assertEqual(result["result"]["counter"], 1)
        flags = (self.state / "flags").read_text().splitlines()
        for option in ["--network=none", "--read-only", "--cap-drop=ALL", "--pull=never"]:
            self.assertIn(option, flags)
        self.assertFalse(any("/home" in item or ".sock" in item for item in flags))

    def test_notification_grant(self):
        args = argparse.Namespace(allow_essential=False)
        notice = dict(title="Demo", message="Synthetic", reason="Lab test", key="abc", essential=True)
        with patch("runner.subprocess.run") as send:
            with self.assertRaises(ValueError):
                runner.send_notice(args, "demo", notice)
            send.assert_not_called()
            args.allow_essential = True
            send.return_value.returncode = 0
            self.assertTrue(runner.send_notice(args, "demo", notice))
            self.assertEqual(send.call_args.args[0][-3:], ["--essential", "--reason", "Lab test"])

    def test_failed_notification_keeps_previous_state(self):
        # A failed broker handoff must not suppress the next capacity warning.
        for outcome, expected in ((False, 69), (True, 0)):
            with patch.object(runner, "STATE", self.state), patch.object(
                    runner, "send_notice", return_value=outcome) as send:
                db = runner.ledger()
                args = argparse.Namespace(job="capacity", argv=["--free-gib", "1"], name=None,
                                          dry_run=False, image=runner.BASE, timeout=5,
                                          config=None, local=True, diagnostics=False)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.run(db, args), expected)
                self.assertEqual(send.call_count, 1)
                db.close()

    def test_offline_layer(self):
        if not Path("/etc/fedora-release").is_file():
            self.skipTest("Fedora Python RPMs required")
        from runner import runtime
        import tarfile
        layer = self.state / "runtime.tar"
        first = runtime.build_layer(layer)
        self.assertEqual(first, runtime.build_layer(layer))
        with tarfile.open(layer) as archive:
            names = set(archive.getnames())
            self.assertTrue({"opt/rld/rld.py", "usr/bin/python3", "lib64/ld-linux-x86-64.so.2",
                             "usr/share/zoneinfo/America/New_York"}.issubset(names))
            self.assertFalse(any(item.startswith("home/") or "/site-packages/" in item
                                 for item in names))

    def test_docker_build_context(self):
        if not Path("/etc/fedora-release").is_file():
            self.skipTest("Fedora Python RPMs required")
        fake = self.state / "docker"
        fake.write_text("""#!/bin/sh
set -eu
test "$1" = build
test "$2" = --network=none
test "$3" = -t
test "$4" = localhost/rld-scripts:1
cd "$5"
test -s Dockerfile
test -s runtime.tar
test "$(ls -A | wc -l)" = 2
""")
        fake.chmod(0o700)
        self.options["env"].update(PATH=str(self.state) + ":/usr/bin:/bin", RLD_ENGINE="docker")
        result = self.call("build")[0]
        self.assertEqual(result["image"], runner.BASE)
        self.assertEqual(len(result["runtime_sha256"]), 64)
        self.assertEqual(list((self.state / "rld/scripts").glob("build-*")), [])


if __name__ == "__main__":
    unittest.main()
