"""Host-only checks for the two-board flight query reductions."""

import unittest

from client import batches, encode
from flights import PARTIAL, inserts, merge


class FlightTests(unittest.TestCase):
    def test_nullable_delays_and_airline_ties(self):
        parts = [
            [["A", 2, 0, None], ["B", 1, 0, None]],
            [["B", 1, 1, 5], ["A", 1, 0, None], ["C", 2, 1, -7]],
        ]
        self.assertEqual(
            merge("airlines", parts),
            [["A", 3, 0, None], ["B", 2, 1, 5], ["C", 2, 1, -7]],
        )
        self.assertEqual(merge("route", [[[2, 0, None, 7]], [[1, 1, -4, 8]]]), [[3, 1, -4, 15]])

    def test_global_ranking(self):
        self.assertNotIn("LIMIT", PARTIAL["delays"])
        a = [[i, "EWR", 4] for i in range(1, 6)] + [[6, "JFK", 3]]
        b = [[i, "LGA", 4] for i in range(1, 6)] + [[6, "JFK", 3]]
        self.assertEqual(merge("delays", [a, b])[0], [6, "JFK", 6])
        rows = [[[5, 2, "EWR", "ORD", 8]], [[3, 2, "LGA", "ORD", 8]]]
        self.assertEqual(merge("top", rows)[0][0], 3)

    def test_load_frames(self):
        rows = [(i, "O'Hare", None) for i in range(2000)]
        bodies = [encode(batch) for batch in batches(inserts("nyc_example", rows))]
        self.assertGreater(len(bodies), 1)
        self.assertEqual(sum(data.count(b"'O''Hare',NULL") for data in bodies), len(rows))
