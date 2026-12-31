"""Run against an idle board. Rejected commands must leave it running."""
import os
import sys
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import p4

HOST = sys.argv.pop(1) if __name__ == "__main__" and len(sys.argv) == 2 else None
MAC = "02:00:00:00:00:0a"


class ClientTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = patch.object(p4, "STATE", Path(temp.name))
        state.start()
        self.addCleanup(state.stop)

    def test_recovery_cli_on_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder, "p4.py")
            script.write_bytes(Path(p4.__file__).read_bytes())
            result = subprocess.run([sys.executable, "-I", "-S", script, "--help"],
                                    cwd=folder, capture_output=True, check=True)
            self.assertIn(b"recover", result.stdout)

    def test_protect_recovery(self):
        board = {"mac": MAC, "spare_slot": "ota_1", "spare_version": "3.0.0"}
        with patch.object(sys, "argv", ["p4.py", "board", "update", "--mac", MAC]), \
             patch.object(p4, "status", return_value=board), patch.object(p4, "sign") as sign:
            with self.assertRaisesRegex(RuntimeError, "confirmed recovery"):
                p4.main()
            sign.assert_not_called()

    def test_mac_before_signing(self):
        with patch.object(sys, "argv", ["p4.py", "board", "reboot", "--mac", "other"]), \
             patch.object(p4, "status", return_value={"mac": "board"}), patch.object(p4, "sign") as sign:
            with self.assertRaisesRegex(RuntimeError, "MAC"):
                p4.main()
            sign.assert_not_called()

    def test_bound_message_and_v3(self):
        nonce = "01" * 16
        old = f"{nonce}\n/reboot\n0\n".encode()
        self.assertEqual(p4.signing_message(MAC, nonce, "/reboot", 0, "", legacy=True), old)
        self.assertEqual(p4.signing_message(MAC.upper(), nonce, "/reboot", 0, ""),
                         MAC.encode() + b"\n" + old)
        with self.assertRaises(ValueError):
            p4.signing_message("", nonce, "/reboot", 0, "")

    def test_no_downgrade_from_status(self):
        board = {"mac": MAC, "version": "3.0.0", "slot": "ota_1"}
        with patch.object(sys, "argv", ["p4.py", "board", "reboot", "--mac", MAC]), \
             patch.object(p4, "status", return_value=board), \
             patch.object(p4, "sign", side_effect=RuntimeError("stop")) as sign:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                p4.main()
            sign.assert_called_once_with("board", "/reboot", b"", p4.KEY, mac=MAC, legacy=False)

    def test_query_bounds(self):
        with patch.object(p4, "sign") as sign:
            for sql in ("", "SELECT 1\0", "x" * 1025):
                with self.assertRaises(ValueError):
                    p4.query("board", sql, mac=MAC)
            sign.assert_not_called()


@unittest.skipUnless(HOST, "Pass a board address to run hardware tests")
class ControlTest(unittest.TestCase):
    def test_reject_unsigned(self):
        for path in ("/update", "/reboot"):
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                p4.request(HOST, path, b"")

    def test_reject_modified_image(self):
        before = p4.status(HOST)
        if not p4.confirmed_recovery(before):
            self.skipTest("Only test a dedicated provisioning board in recovery")
        data = p4.IMAGE.read_bytes()[:4096]
        mac = os.environ["P4_TEST_MAC"].lower()
        self.assertEqual(before["mac"], mac)
        headers = p4.sign(HOST, "/update", data, p4.KEY, mac=mac)
        modified = data[:-1] + bytes([data[-1] ^ 1])
        with self.assertRaisesRegex(RuntimeError, "HTTP 400.*digest"):
            p4.request(HOST, "/update", modified, headers)
        self.assertEqual(before["boot_id"], p4.status(HOST)["boot_id"])
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            p4.request(HOST, "/update", data, headers)


if __name__ == "__main__":
    if HOST:
        with p4.cluster_lock():
            unittest.main()
    else:
        unittest.main()
