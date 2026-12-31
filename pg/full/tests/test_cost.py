"""Check the two-port scenarios and the published prices without a network."""

import subprocess
import sys
import unittest
from decimal import Decimal

import cost


class Cost(unittest.TestCase):
    def test_two_ports_and_shared_load(self):
        for hours, kwh in [(0, "13.6656"), (6, "18.4398"), (12, "23.214"), (24, "32.7624")]:
            with self.subTest(hours=hours):
                self.assertEqual(cost.annual_kwh(hours, 0), Decimal(kwh))
                self.assertEqual(cost.annual_kwh(hours, 10), Decimal(kwh) + Decimal("87.6"))

    def test_example_bill(self):
        out = subprocess.check_output([sys.executable, cost.__file__], text=True)
        for value in ["$3.69", "$53.69", "2.71 mJ", "194.93 mJ", "$129.94", "$141.44", "$442.44"]:
            self.assertIn(value, out)

    def test_invalid_inputs(self):
        for flag, value in [
            ("--hours-high", "25"),
            ("--usd-per-kwh", "NaN"),
            ("--shared-watts", "-1"),
        ]:
            with self.subTest(flag=flag):
                result = subprocess.run(
                    [sys.executable, cost.__file__, flag, value], capture_output=True
                )
                self.assertEqual(result.returncode, 2)
