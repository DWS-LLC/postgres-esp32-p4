"""Exercise the blank-board checks without opening a serial port or signing."""

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import usb
from verify import p4


class UsbTests(unittest.TestCase):
    def test_recovery_policy(self):
        for version, legacy in [(p4.RECOVERY, False), (p4.LEGACY, True)]:
            board = dict(slot="ota_1", version=version, pending=False)
            self.assertTrue(p4.confirmed_recovery(board, legacy=legacy))
            self.assertFalse(p4.confirmed_recovery(board, legacy=not legacy))
            for bad in [dict(slot="ota_0"), dict(version="other"), dict(pending=True)]:
                self.assertFalse(p4.confirmed_recovery(board | bad, legacy=legacy))
            del board["pending"]
            self.assertEqual(p4.confirmed_recovery(board, legacy=legacy), legacy)
            self.assertTrue(p4.recovery_spare(dict(spare_slot="ota_1", spare_version=version)))

    def test_no_write_when_nonempty(self):
        error = subprocess.CalledProcessError(2, ["esptool", "verify_flash"])
        with (
            patch.object(usb.subprocess, "check_output", return_value="Detected flash size: 32MB"),
            patch.object(usb.subprocess, "run", side_effect=error) as command,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            usb.provision("mock", [])
        command.assert_called_once()
        self.assertIn("verify_flash", command.call_args.args[0])
        self.assertTrue(command.call_args.kwargs["check"])

    def test_blank_only(self):
        calls = []

        def esptool(args, *, check):
            self.assertTrue(check)
            if not calls:
                self.assertIn("verify_flash", args)
                self.assertEqual(Path(args[-1]).stat().st_size, 32 * 1024**2)
            calls.append(args)

        with (
            patch.object(usb.subprocess, "check_output", return_value="Detected flash size: 32MB"),
            patch.object(usb.subprocess, "run", side_effect=esptool),
        ):
            usb.provision("mock", [(usb.RECOVERY_OFFSET, Path("recovery.bin"))])
        self.assertEqual(len(calls), 2)
        self.assertIn("write_flash", calls[1])
        self.assertEqual(calls[1][-2:], ["0x810000", "recovery.bin"])
        self.assertNotIn("0x10000", calls[1])

    def test_wait_for_the_advertised_recovery(self):
        prev = dict(
            mac="test", slot="ota_0", boot_id=11, spare_slot="ota_1", spare_version=p4.RECOVERY
        )
        current = dict(mac="test", slot="ota_1", boot_id=12, version=p4.RECOVERY, pending=False)
        with patch.object(p4.time, "sleep"), patch.object(p4, "status", return_value=current):
            self.assertEqual(p4.wait_boot("host", prev, "recover"), current)
            current["version"] = p4.LEGACY
            with self.assertRaisesRegex(RuntimeError, "Unexpected recovery"):
                p4.wait_boot("host", prev, "recover")
