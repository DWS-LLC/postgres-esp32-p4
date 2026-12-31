"""Hardware tool boundaries. No HTTP requests or real state files."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cluster as c
import migrate
import pair
import stream
import traffic
from verify import p4


class Operations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        state = patch.object(p4, "STATE", self.base / "state")
        state.start()
        self.addCleanup(state.stop)

    def test_locked_tools(self):
        with p4.cluster_lock():
            for args in [
                ["usb.py", "--check-board", "mock"],
                ["pgbench_wire.py"],
                ["capacity.py", "clients"],
                ["flights.py"],
                ["../check.py", "--board", "A"],
                ["../measure.py", "--board", "A"],
                ["../../p4.py", "board.invalid", "sql", "SELECT 42", "--mac", "02:00:00:00:00:0a"],
                ["verify.py", "--board", "A"],
                ["battery.py", "A"],
                ["sustain.py", "select-only"],
                ["traffic.py"],
                ["pair.py"],
                ["timing.py"],
                ["cluster.py", "recover"],
                ["stream.py"],
                ["replay_test.py"],
                ["replicated.py"],
                ["client.py"],
            ]:
                with self.subTest(args=args):
                    result = subprocess.run(
                        [sys.executable, *args],
                        cwd=Path(__file__).resolve().parents[1],
                        text=True,
                        capture_output=True,
                        check=False,
                        timeout=10,
                        env={**os.environ, "P4_STATE_DIR": str(p4.STATE)},
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("holds cluster.lock", result.stderr)

    def test_migrate_lock_conflict_and_restart(self):
        root = self.base / "checkout"
        old = root / ".pg/full"
        old.mkdir(parents=True)
        (old / "cluster.json").write_bytes(b"[]")
        (old.parent / "boards.json").write_bytes(b"{}")
        with p4.cluster_lock(), self.assertRaisesRegex(RuntimeError, "cluster.lock"):
            migrate.migrate(root)
        target = p4.STATE / "cluster.json"
        target.write_bytes(b"[1]")
        with self.assertRaisesRegex(RuntimeError, "Conflicting"):
            migrate.migrate(root)
        self.assertEqual(target.read_bytes(), b"[1]")
        self.assertTrue((old.parent / "boards.json").exists())
        target.write_bytes(b"[]")
        self.assertEqual(migrate.migrate(root), 2)
        self.assertEqual(migrate.migrate(root), 0)
        self.assertEqual(target.read_bytes(), b"[]")
        self.assertFalse((old / "cluster.json").exists())
        self.assertEqual((p4.STATE / "boards.json").stat().st_mode & 0o777, 0o600)

    def test_lost_journal_cannot_start_empty(self):
        with patch.object(c, "JOURNAL", self.base / "cluster.json"):
            c.JOURNAL.with_suffix(".previous.json").write_text("[]")
            with self.assertRaisesRegex(RuntimeError, "Current journal missing"):
                c.load()

    def test_stream_openssl_cleanup(self):
        with (
            patch.dict(c.clients, {"A": None, "B": None}),
            patch.object(c, "live", return_value={"boot_id": 7}),
            patch.object(c, "sql") as sql,
            patch.object(p4, "query") as checkpoint,
        ):
            decision = self.base / "stream_1.json"
            decision.write_text("{}")
            stream.cleanup("AB", {"A": 7, "B": 7}, None, decision, "stream_1")
            self.assertFalse(decision.exists())
            for name, (host, mac) in c.BOARDS.items():
                sql.assert_any_call(name, "DROP TABLE stream_1")
                checkpoint.assert_any_call(host, ":checkpoint", mac=mac)

    def test_keep_decision_until_both_finish(self):
        decision = self.base / "stream_1.json"
        decision.write_text('{"gid":"stream_1_2"}')
        clients = {n: Mock() for n in "AB"}
        clients["A"].query.side_effect = OSError("checkpoint failed")
        with (
            patch.dict(c.clients, clients),
            patch.object(c, "live", return_value={"boot_id": 7}),
            patch.object(c, "sql", return_value=[["stream_1_2"]]) as sql,
            self.assertRaises(ExceptionGroup),
        ):
            stream.cleanup("AB", {"A": 7, "B": 7}, "stream_1_2", decision, "stream_1")
        sql.assert_any_call("B", "COMMIT PREPARED 'stream_1_2'")
        self.assertEqual(decision.read_text(), '{"gid":"stream_1_2"}')

    def test_traffic_cleanup(self):
        clients = {n: Mock() for n in "AB"}
        clients["A"].query.return_value = {"rows": [[5329]]}
        clients["B"].batch.side_effect = RuntimeError("setup")
        first = {"boot_id": 1}
        with (
            patch.object(traffic, "Client", side_effect=lambda name, **kw: clients[name]),
            patch.object(traffic, "live", side_effect=[first, first, OSError("offline"), first]),
            patch.object(traffic.secrets, "token_hex", return_value="abc"),
            self.assertRaises(ExceptionGroup),
        ):
            traffic.run()
        clients["B"].query.assert_called_with("DROP TABLE traffic_abc")
        for client in clients.values():
            client.close.assert_called()

    def test_pair_cleanup(self):
        first = {"boot_id": 1}
        with (
            patch.object(pair, "live", side_effect=[first, first, OSError("offline"), first]),
            patch.object(pair, "TABLES", []),
            patch.object(pair, "DDL", ["CREATE TABLE x", "INSERT"]),
            patch.object(p4, "query", side_effect=[{}, {}, {}, RuntimeError("setup"), {}]) as q,
            self.assertRaises(ExceptionGroup),
        ):
            pair.run()
        host, mac = c.BOARDS["B"]
        q.assert_called_with(host, "DROP TABLE x", mac=mac)
