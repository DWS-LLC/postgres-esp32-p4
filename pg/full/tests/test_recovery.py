"""Host-only checks of the coordinator's recovery invariants."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cluster as c
import p4limits as L
import stream
import verify
from relations import plan


class RecoveryTests(unittest.TestCase):
    def test_roll_over_before_write_limit(self):
        full = [
            {"seq": i + 1, "gid": f"p4c_{i:032x}", "mutations": {"k": i}}
            for i in range(L.MAX_COMMITS)
        ]
        with (
            patch.object(c, "load", return_value=full),
            patch.object(c, "sync") as sync,
            patch.object(c, "phase1") as prepare,
            patch.object(c, "decide") as decide,
            patch.object(c, "check") as finish,
        ):
            base = c.reserve(1)
            self.assertEqual(len(base), 1)
            self.assertEqual(sync.call_count, 2)
            self.assertEqual(prepare.call_count, 2)
            self.assertEqual(decide.call_count, 2)
            self.assertEqual(decide.call_args.args[0], base)
            self.assertEqual(finish.call_count, 2)
            for call in prepare.call_args_list:
                self.assertEqual(call.args[1]["gid"], base[-1]["gid"])
            self.assertEqual(c.expected(base), c.expected(full))

    def test_replay_size_includes_relation_name(self):
        statements = list(
            c.changes({f"k{i:03d}": i for i in range(L.MAX_KV_CHANGES)}, "wal_1234567890_kv")
        )
        self.assertTrue(all(len(s) <= L.SQL_BYTES for s in statements))

    def test_cleanup_after_reset(self):
        clients = {n: Mock() for n in "AB"}

        def live(n):
            return {"boot_id": 2 if n == "A" else 1}

        with (
            patch.dict(c.clients, clients),
            patch.object(c, "live", live),
            patch.object(c, "sql", return_value=[["stream_1"]]) as sql,
            tempfile.TemporaryDirectory() as tmp,
        ):
            with self.assertRaises(ExceptionGroup):
                stream.cleanup("AB", {"A": 1, "B": 1}, "stream_1", Path(tmp) / "missing", "stream")
            sql.assert_any_call("B", "ROLLBACK PREPARED 'stream_1'")
            sql.assert_any_call("B", "DROP TABLE stream")
            clients["B"].query.assert_called_once_with(":checkpoint")

    def test_mixed_firmware(self):
        host, mac = c.BOARDS["A"]
        status = {
            "ip": host,
            "mac": mac,
            "base_mac": mac,
            "idf": "v5.5.7",
            "chip": "esp32p4",
            "revision": "3.2",
            "psram_bytes": 33554432,
            "flash_bytes": 33554432,
            "version": verify.PREVIOUS,
            "slot": "ota_0",
            "spare_slot": "ota_1",
            "spare_version": "3.0.0",
            "pending": False,
            "pg": {"ready": True, "mode": "standalone", "upstream": "16.13"},
        }
        with patch.object(verify.p4, "status", return_value=status):
            self.assertEqual(c.live("A"), status)
            for rev in ["3.1", "3.10", "3.99"]:
                with patch.dict(status, revision=rev):
                    self.assertEqual(c.live("A"), status)
            with self.assertRaises(RuntimeError):
                verify.live("A")
            for key, value in [
                ("mac", "different"),
                ("revision", "1.3"),
                ("revision", "3.0"),
                ("revision", "4.0"),
                ("pending", True),
                ("spare_version", "missing"),
            ]:
                with patch.dict(status, {key: value}), self.assertRaises(RuntimeError):
                    c.live("A")

    def test_snapshot(self):
        log = [
            {"seq": i + 1, "gid": f"p4c_{i:032x}", "mutations": {"counter": i}}
            for i in range(L.MAX_COMMITS)
        ]
        log[0]["relations"] = [{"table": "p4_r", "create": [["key", "text"]], "upsert": [[1, "a"]]}]
        log[1]["relations"] = [{"table": "p4_r", "delete": [1], "upsert": [[2, "b'b"]]}]
        log[2]["relations"] = [{"table": "p4_other", "create": [["v", "boolean"]]}]
        log[3]["mutations"] = {str(i): i for i in range(L.MAX_KV_CHANGES)}
        log[4]["mutations"] = {"1": None, "new": 5}
        base = c.snapshot(log)
        self.assertEqual(c.expected(log), c.expected(base))
        self.assertEqual(plan(log)[1], plan(base)[1])
        self.assertLess(len(base), len(log))
        self.assertFalse({r["gid"] for r in base} & {r["gid"] for r in log})
        self.assertEqual([r["seq"] for r in base], list(range(1, len(base) + 1)))

    def test_empty_snapshot(self):
        base = c.snapshot([{"seq": 1, "gid": "p4c_" + "a" * 32, "mutations": {"gone": None}}])
        self.assertEqual(c.expected(base), [])
        self.assertTrue(base[0]["snapshot"])

    def test_wire_settings(self):
        self.assertEqual(verify.p4.SQL_BYTES, L.SQL_BYTES)
        d = Path(__file__).resolve().parents[2]
        headers = (d / "p4pg.h").read_text() + (d / "full/include/batch.h").read_text()
        for name, val in [
            ("PG_CLIENT_TIMEOUT_MS", L.CLIENT_TIMEOUT_MS),
            ("PG_SQL_MAX", L.SQL_BYTES),
            ("PG_REPLY_MAX", L.SQL_REPLY_BYTES),
            ("BATCH_MAX", L.BATCH_BYTES),
            ("BATCH_COUNT", L.BATCH_COUNT),
            ("BATCH_REPLY", L.BATCH_REPLY),
        ]:
            self.assertIn(f"{name} = {val}", headers)
