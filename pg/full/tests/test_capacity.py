"""Offline checks for the host driver. No sockets, signing key or inventory needed."""

import asyncio
import json
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import capacity
import pgbench_wire as wire
from p4limits import BATCH_COUNT


class PublishedMeasurements(unittest.TestCase):
    @staticmethod
    def report(name):
        path = wire.ROOT / "results" / "capacity" / f"{name}.json"
        return json.loads(path.read_text())

    def test_pgbench_counts_and_timers(self):
        report = self.report("pgbench")
        self.assertEqual(report["accounts"], wire.ACCOUNTS)
        for name, row in report["nodes"].items():
            with self.subTest(board=name):
                self.assertEqual((row["clients"], row["threads"]), (wire.CLIENTS, 2))
                self.assertEqual(row["duration_target_s"], 600)
                self.assertEqual(row["failed"], 0)
                self.assertEqual(row["verified"], row["transactions"])
                self.assertGreaterEqual(row["transactions"] / row["tps"], 600)
                # pgbench rounds the mean latency to thousandths of a millisecond.
                self.assertAlmostEqual(row["clients"] * 1000 / row["tps"], row["mean_ms"], 3)
        read, mixed = report["nodes"]["A"], report["nodes"]["B"]
        self.assertEqual((read["workload"], mixed["workload"]), ("read", "mixed"))
        self.assertLessEqual(read["transactions"], read["requests"] * wire.CLIENTS)
        self.assertEqual(mixed["requests"], mixed["transactions"] * len(wire.MIXED))

    def test_native_read_uses_matching_resident_data(self):
        board = self.report("pgbench")
        native = self.report("native-read")
        self.assertEqual(native["accounts"], board["accounts"])
        for key in ("clients", "threads", "duration_target_s", "failed"):
            self.assertEqual(native[key], board["nodes"]["A"][key])
        self.assertEqual(native["query_mode"], "simple")
        self.assertEqual(native["account_heap_reads"] + native["account_index_reads"], 0)
        self.assertEqual(native["account_heap_hits"], native["transactions"])
        self.assertGreaterEqual(native["account_index_hits"], native["transactions"])

    def test_rates_use_completed_work_over_wall_time(self):
        for row in self.report("queue")["results"]:
            self.assertAlmostEqual(row["verified"] / row["seconds"], row["reads_s"])
        for row in self.report("clients")["results"]["runs"]:
            nodes = row["nodes"].values()
            self.assertEqual(sum(n["rejected"] for n in nodes), row["rejected"])
            good = sum(n["verified"] for n in nodes)
            self.assertAlmostEqual(good / row["seconds"], row["verified_s"])
        rates = self.report("throughput")["results"]
        for row in rates["engine"]:
            self.assertAlmostEqual(row["tx"] / row["seconds"], row["wall_tps"])
            self.assertAlmostEqual(row["operations_per_tx"] * row["wall_tps"], row["operations_s"])
        for row in (
            rates["wire"] + self.report("replication")["results"] + self.report("stream")["results"]
        ):
            self.assertAlmostEqual(row["tx"] / row["seconds"], row["tps"])
            if "rows_s" in row:
                count = row.get("rows", row.get("rows_per_query"))
                self.assertAlmostEqual(count * row["tps"], row["rows_s"])


class Capacity(unittest.TestCase):
    def test_simple_query_allowlist(self):
        values = {}
        wire.validate(wire.READ.replace(":aid", "1"), wire.READ, values)
        self.assertEqual(values, {"aid": 1})
        for raw in ("0", "-1", str(wire.ACCOUNTS + 1), "1 OR TRUE", "1; COMMIT", "NULL"):
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                wire.validate(wire.READ.replace(":aid", raw), wire.READ, {})

    def test_transaction_values_bound_to_one_client(self):
        args = {}
        for template in wire.MIXED:
            sql = template.replace(":aid", "42").replace(":tid", "3").replace(":delta", "-125")
            wire.validate(sql, template, args)
        self.assertEqual(args, {"aid": 42, "tid": 3, "delta": -125})
        with self.assertRaises(RuntimeError):
            wire.validate(wire.READ.replace(":aid", "43"), wire.READ, args)
        with self.assertRaises(RuntimeError):
            wire.validate("COMMIT", wire.MIXED[0], args)

    def test_drain_queued_clients(self):
        clock = SimpleNamespace(now=0)
        clock.monotonic = lambda: clock.now
        batches = []

        def batch(statements):
            batches.append(len(statements))
            clock.now += 1
            keys = [int(stmt.split("(")[1][:-1]) for stmt in statements]
            return [{"rows": [[key * key]]} for key in keys]

        with patch.object(capacity, "time", clock):
            start, end, times, least = asyncio.run(
                capacity.queued_reads(
                    SimpleNamespace(batch=batch), "p", BATCH_COUNT * 2, 3, Barrier(1)
                )
            )
        self.assertEqual(batches, [BATCH_COUNT] * 4)
        self.assertEqual((start, end, len(times), least), (0, 4, BATCH_COUNT * 4, 2))

    def test_verified_results_only(self):
        with self.assertRaises(RuntimeError):
            wire.response({"command": "UPDATE", "affected": 0})
        self.assertIn(b"SELECT 1\0", wire.response({"command": "SELECT", "rows": [[123]]}))


class WireTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def frontend(statements):
        reader = asyncio.StreamReader()
        reader.feed_data(wire.packet(b"", b"\0\3\0\0"))
        for sql in statements:
            reader.feed_data(wire.packet(b"Q", sql.encode("ascii") + b";\0"))
        reader.feed_data(wire.packet(b"X", b""))
        reader.feed_eof()
        return reader

    async def test_mixed_clients_keep_exclusive_session_until_commit(self):
        calls = []

        def batch(statements):
            calls.extend(statements)
            command = statements[0].split()[0]
            return [{"command": command, "affected": 1, "rows": [[7 * calls.count("BEGIN")]]}]

        script = [
            s.replace(":aid", "42").replace(":tid", "1").replace(":delta", "7") for s in wire.MIXED
        ]
        bridge = wire.Bridge(SimpleNamespace(batch=batch), True, lambda: None)
        dispatch = asyncio.create_task(bridge.dispatch())
        try:
            writers = [Mock(spec=asyncio.StreamWriter) for _ in range(2)]
            clients = [bridge.serve(self.frontend(script), writer) for writer in writers]
            await asyncio.wait_for(asyncio.gather(*clients), 2)
        finally:
            dispatch.cancel()
            await asyncio.gather(dispatch, return_exceptions=True)
        self.assertEqual(bridge.errors, [])
        self.assertEqual((bridge.peak, bridge.verified, bridge.balance[42]), (2, 2, 14))
        self.assertEqual(bridge.batches, 2 * len(script))
        self.assertEqual(calls, script * 2)

    async def test_wrong_read_result_is_never_counted(self):
        def batch(statements):
            return [{"command": "SELECT", "rows": [[41]]}]

        bridge = wire.Bridge(SimpleNamespace(batch=batch), False, lambda: None)
        dispatch = asyncio.create_task(bridge.dispatch())
        try:
            reader = self.frontend([wire.READ.replace(":aid", "42")])
            await asyncio.wait_for(bridge.serve(reader, Mock(spec=asyncio.StreamWriter)), 2)
        finally:
            dispatch.cancel()
            await asyncio.gather(dispatch, return_exceptions=True)
        self.assertEqual(bridge.errors, ["incorrect account balance"])
        self.assertEqual(bridge.verified, 0)

    async def test_no_arbitrary_sql_forwarding(self):
        reader = self.frontend(["DELETE FROM pgbench_accounts"])
        bridge = wire.Bridge(None, False, lambda: None)
        await asyncio.wait_for(bridge.serve(reader, Mock(spec=asyncio.StreamWriter)), 1)
        self.assertEqual(bridge.errors, ["unexpected pgbench statement"])
        self.assertTrue(bridge.queue.empty())
        self.assertEqual(bridge.verified, 0)
