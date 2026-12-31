"""Host-only tests. No signing key, board, or journal access."""

import unittest
from unittest.mock import Mock, patch

import cluster
from client import Client, batches, encode


class BatchTests(unittest.TestCase):
    def test_frame_limits(self):
        exact = ["x" * 1024] * 7 + ["x" * 1017]
        self.assertEqual(len(encode(exact)), 8192)
        self.assertEqual(encode(["SELECT 1"] * 32).count(b"\n"), 31)
        for bad in (
            [],
            ["x"] * 129,
            ["x" * 1024] * 8,
            ["x" * 1025],
            [""],
            ["x\ny"],
            ["x\x00"],
            ["x\r"],
            ["é"],
            ["SELECT 1", ":bench fixed 1 1 1"],
        ):
            with self.subTest(size=len(bad)), self.assertRaises(RuntimeError):
                encode(bad)

    def test_mutations_split_inside_one_transaction(self):
        mutations = {f"k{n:047d}": -(2**31) if n % 2 else None for n in range(256)}
        t = {"seq": 1, "gid": "p4c_" + "a" * 32, "mutations": mutations}
        groups = []

        def participant(name, statements):
            self.assertEqual(name, "A")
            self.assertLessEqual(len(encode(statements)), 8192)
            groups.append(statements)
            responses = [{} for _ in statements]
            if statements[-1] == cluster.PREPARED:
                responses[-2:] = [{"command": "PREPARE TRANSACTION"}, {"rows": [[t["gid"]]]}]
            return responses

        with patch.object(cluster, "request_group", side_effect=participant):
            cluster.phase1("A", t, {})
        self.assertGreater(len(groups), 1)
        sql = [s for group in groups for s in group]
        self.assertEqual(sql[0], "BEGIN")
        self.assertEqual(sql[1:-3], list(cluster.changes(mutations)))
        self.assertEqual(sql[-2], f"PREPARE TRANSACTION '{t['gid']}'")
        self.assertEqual(sql[-1], cluster.PREPARED)
        self.assertEqual([len(g) for g in batches(["SELECT 1"] * 257)], [128, 128, 1])
        with self.assertRaises(RuntimeError):
            list(cluster.changes({**mutations, "one_more": 1}))

    def test_unconfirmed_write_never_retried(self):
        client = Client.__new__(Client)
        client.keep = True
        client.conn = Mock()
        client.conn.getresponse.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            client.request("/batch", b"COMMIT")
        client.conn.request.assert_called_once()
        client.conn.close.assert_called_once()

    def test_short_response_cannot_confirm_a_commit(self):
        client = Mock()
        client.batch.return_value = [{"command": "COMMIT PREPARED"}]
        with (
            patch.dict(cluster.clients, A=client),
            self.assertRaisesRegex(RuntimeError, "incomplete batch"),
        ):
            cluster.check("A", [], ["COMMIT PREPARED 'demo'"])
        client.batch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
