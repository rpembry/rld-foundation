"""Offline tests. Every transport, key and policy is synthetic."""

import asyncio
from datetime import datetime
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notify


NIGHT = int(datetime.fromisoformat("2026-12-22T22:00:00-05:00").timestamp())
DAY = NIGHT + 9 * 3600
NOTICE = dict(source="test", title="Example", message="Synthetic", key="one")
URGENT = dict(NOTICE, key="two", essential=True, reason="Explicit test")
WINDOW = dict(timezone="America/New_York", start="22:00", end="07:00")


class QueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.policy = root / "policy.json"
        self.database = root / "queue.db"
        self.write()
        self.q = self.open_queue()
        self.sender = self.enterContext(patch.object(notify, "deliver", return_value="accepted"))

    def open_queue(self, dry_run=False):
        q = notify.Queue(self.database, policy_path=self.policy, dry_run=dry_run)
        self.addCleanup(q.db.close)
        return q

    def write(self, **changes):
        config = dict(enabled=True, quiet_hours=WINDOW, min_interval_seconds=300)
        config.update(changes)
        self.policy.write_text(json.dumps(config))
        self.policy.chmod(0o600)

    def state(self):
        return self.q.db.execute("SELECT * FROM notices ORDER BY rowid LIMIT 1").fetchone()

    async def test_quiet_boundaries_restart_and_explicit_override(self):
        self.assertEqual(notify.policy(self.policy, NIGHT-1), (300, None))
        response = self.q.enqueue(NOTICE, NIGHT)
        self.assertEqual(response["status"], "deferred_quiet_hours")
        self.assertEqual(response["deferred_until"], "2026-12-23T07:00:00-05:00")
        self.q.enqueue(URGENT, NIGHT)
        await self.q.process(NIGHT)
        self.assertEqual(self.sender.call_args.args[0]["reason"], "Explicit test")
        self.q.db.close()
        self.q = self.open_queue()
        await self.q.process(DAY-1)
        self.sender.assert_called_once()
        await self.q.process(DAY)
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(self.state()["state"], "accepted")
        self.assertEqual(self.q.enqueue(NOTICE, DAY+1)["id"], response["id"])
        self.assertEqual(self.q.enqueue(NOTICE, DAY+notify.DAY)["status"], "queued")

    async def test_dst_fall_back_and_spring_forward(self):
        for date, hours in (("2026-03-07T22:00:00-05:00", 8), ("2026-10-31T22:00:00-04:00", 10)):
            ts = int(datetime.fromisoformat(date).timestamp())
            _, opening = notify.policy(self.policy, ts, forecast=True)
            self.assertEqual(datetime.fromisoformat(opening).timestamp(), ts + hours * 3600)

    async def test_refresh_and_disabled_policy(self):
        self.q.enqueue(URGENT, NIGHT)
        for window in (dict(WINDOW, start="07:00"), dict(WINDOW, timezone="Invalid/World"), {}):
            self.write(quiet_hours=window)
            await self.q.process(DAY)
        self.write(enabled=False)
        await self.q.process(DAY)
        self.write()
        self.policy.chmod(0o644)
        await self.q.process(DAY)
        self.policy.unlink()
        self.assertEqual(self.q.enqueue(NOTICE, DAY)["status"], "held_policy")
        await self.q.process(DAY)
        self.sender.assert_not_called()
        self.write()
        await self.q.process(DAY)
        self.sender.assert_called_once()

    async def test_private_history_and_validation(self):
        for invalid in ({"essential": "yes"}, {"essential": True}, {"essential": True, "reason": "  "},
                        {"priority": 2}, {"message": "x"*1025}, {"message": "\ud800"}, {"source": "../file"}):
            self.assertFalse(self.q.enqueue(dict(NOTICE, **invalid), DAY)["ok"])
        self.q.enqueue(dict(URGENT, message="Bearer PrivateValue", reason="password='example secret'"), DAY)
        self.assertNotIn("PrivateValue", self.state()["body"])
        self.assertNotIn("example", self.state()["reason"])
        self.assertNotIn("one", self.state()["identity"])

    async def test_rate_limit_keys_and_capacity(self):
        self.q.enqueue(NOTICE, DAY)
        self.assertEqual(self.q.enqueue(dict(NOTICE, message="Changed"), DAY)["error"], "key_conflict")
        await self.q.process(DAY)
        self.assertEqual(self.q.enqueue(dict(NOTICE, source="another"), DAY)["status"], "deferred_rate_limit")
        with patch.object(notify, "MAX_PENDING", 1):
            self.assertEqual(self.q.enqueue(URGENT, DAY)["error"], "queue_full")
        await self.q.process(DAY + 299)
        self.sender.assert_called_once()
        await self.q.process(DAY + 300)
        self.assertEqual(self.sender.call_count, 2)

    async def test_retry_budget(self):
        self.sender.side_effect = notify.BeforeSubmission()
        self.q.enqueue(NOTICE, DAY)
        for i in range(6):
            await self.q.process(DAY + 300*i)
        self.assertEqual(self.sender.call_count, 4)
        self.assertEqual(self.state()["state"], "failed")

    async def test_unknown_reply_not_repeated(self):
        self.sender.side_effect = notify.Unconfirmed()
        self.q.enqueue(NOTICE, DAY)
        await self.q.process(DAY)
        await self.q.process(DAY+300)
        self.sender.assert_called_once()
        self.assertEqual(self.state()["state"], "unknown")
        self.q.db.execute("UPDATE notices SET state='sending'")
        self.q.db.commit()
        self.q.db.close()
        self.q = self.open_queue()
        self.assertEqual(self.state()["state"], "unknown")

    async def test_socket_persistence_and_reconnect(self):
        # Use a short, private runtime path independent of the production socket.
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=".")))
        path = Path(root.name) / "rld/notify.sock"
        fake = self.open_queue(dry_run=True)
        with patch.object(notify, "Queue", return_value=fake):
            task = asyncio.create_task(notify.serve(path, self.database, True))
            try:
                for _ in range(100):
                    if path.is_socket() or task.done():
                        break
                    await asyncio.sleep(.01)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                seen = []
                for _ in range(2):
                    reader, writer = await asyncio.open_unix_connection(path)
                    try:
                        writer.write(b'invalid\n' + json.dumps(URGENT).encode() + b'\n')
                        self.assertFalse(json.loads(await reader.readline())["ok"])
                        result = json.loads(await reader.readline())
                        self.assertTrue(result["dry_run"])
                        seen.append(result["id"])
                    finally:
                        writer.close()
                        await writer.wait_closed()
                self.assertEqual(len(set(seen)), 1)
                await fake.process(2**31)
                self.assertEqual(self.state()["state"], "simulated")
                self.sender.assert_not_called()
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.item = dict(source="example", title="Demo", body="Content", essential=1, reason="Local only")
        self.enterContext(patch.dict(sys.modules, {"pushover_history": MagicMock()}))
        self.enterContext(patch.object(notify, "credentials", return_value=("a"*30, "b"*30)))
        self.client = self.enterContext(patch.object(notify.http.client, "HTTPSConnection")).return_value
        self.response = self.client.getresponse.return_value.__enter__.return_value

    def test_delivery_codes_and_local_reason(self):
        self.response.status = 200
        self.response.read.return_value = b'{"status":1}'
        self.assertEqual(notify.deliver(self.item), "accepted")
        data = parse_qs(self.client.request.call_args.args[2])
        self.assertEqual(data["priority"], ["1"])
        self.assertNotIn("reason", data)
        self.assertNotIn("retry", data)
        self.response.status = 429
        self.assertEqual(notify.deliver(self.item), "rejected")
        for status, data in [(302, b""), (503, b""), (200, b'{"status":true}'), (200, b"malformed")]:
            self.response.status = status
            self.response.read.return_value = data
            with self.assertRaises(notify.Unconfirmed):
                notify.deliver(self.item)

    def test_no_post_retry(self):
        self.client.request.side_effect = TimeoutError()
        with self.assertRaises(notify.Unconfirmed):
            notify.deliver(self.item)

    def test_preflight_failure_can_retry(self):
        self.client.connect.side_effect = ConnectionRefusedError()
        with self.assertRaises(notify.BeforeSubmission):
            notify.deliver(self.item)
        self.client.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
