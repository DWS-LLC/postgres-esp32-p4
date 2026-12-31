"""Exercise the blank-board checks without opening a serial port or signing."""

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import usb
from verify import p4


def flash_info(revision="3.2", size="32MB"):
    return f"Chip is ESP32-P4 (revision v{revision})\nDetected flash size: {size}\n"


class UsbTests(unittest.TestCase):
    def test_same_version_v3_only_image_fails_before_provisioning(self):
        image = bytearray(512)
        image[48:80] = usb.verify.VERSION.encode().ljust(32, b"\0")
        image.extend(b"/recover\x003.0.0\0")
        with (
            patch.object(usb.verify, "IMAGE") as app,
            patch.object(usb, "provision") as provision,
            patch.object(usb.sys, "argv", ["usb.py", "--flash-blank", "mock"]),
            patch.object(usb.subprocess, "check_output", return_value=b"public"),
            patch.object(Path, "read_bytes", return_value=b"public"),
        ):
            app.read_bytes.return_value = bytes(image)
            with self.assertRaisesRegex(RuntimeError, "Missing /recover support"):
                usb.main()
            provision.assert_not_called()

    def test_check_only_reads_chip_info(self):
        with (
            patch.object(usb, "plan") as plan,
            patch.object(usb.sys, "argv", ["usb.py", "--check-board", "mock"]),
            patch.object(p4, "cluster_lock") as lock,
            patch.object(usb.subprocess, "check_output", return_value=flash_info("3.1")) as info,
            patch.object(usb.subprocess, "run") as command,
        ):
            usb.main()
        lock.assert_called_once()
        plan.assert_not_called()
        info.assert_called_once()
        self.assertEqual(info.call_args.args[0][-3:], ["--port", "mock", "flash_id"])
        command.assert_not_called()

    def test_wrong_chip_or_size_stops_before_blank_check(self):
        for output in [
            flash_info("1.3"),
            flash_info("3.0"),
            flash_info("4.0"),
            flash_info("3.100"),
            flash_info(size="16MB"),
            flash_info().replace("ESP32-P4", "ESP32-S3"),
            "Detected flash size: 32MB",
        ]:
            with (
                self.subTest(output=output),
                patch.object(usb.subprocess, "check_output", return_value=output),
                patch.object(usb.subprocess, "run") as command,
            ):
                with self.assertRaises(RuntimeError):
                    usb.provision("mock", [])
                command.assert_not_called()

    def test_recovery_policy(self):
        for version, legacy in [(p4.RECOVERY, False), (p4.LEGACY, True)]:
            board = {"slot": "ota_1", "version": version, "pending": False}
            self.assertTrue(p4.confirmed_recovery(board, legacy=legacy))
            self.assertFalse(p4.confirmed_recovery(board, legacy=not legacy))
            for bad in [{"slot": "ota_0"}, {"version": "other"}, {"pending": True}]:
                self.assertFalse(p4.confirmed_recovery(board | bad, legacy=legacy))
            del board["pending"]
            self.assertEqual(p4.confirmed_recovery(board, legacy=legacy), legacy)
            self.assertTrue(p4.recovery_spare({"spare_slot": "ota_1", "spare_version": version}))

    def test_no_write_when_nonempty(self):
        error = subprocess.CalledProcessError(2, ["esptool", "verify_flash"])
        with (
            patch.object(usb.subprocess, "check_output", return_value=flash_info()),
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
            patch.object(usb.subprocess, "check_output", return_value=flash_info()),
            patch.object(usb.subprocess, "run", side_effect=esptool),
        ):
            usb.provision("mock", [(usb.RECOVERY_OFFSET, Path("recovery.bin"))])
        self.assertEqual(len(calls), 2)
        self.assertIn("write_flash", calls[1])
        self.assertEqual(calls[1][-2:], ["0x810000", "recovery.bin"])
        self.assertNotIn("0x10000", calls[1])

    def test_wait_for_the_advertised_recovery(self):
        prev = {
            "mac": "test",
            "slot": "ota_0",
            "boot_id": 11,
            "spare_slot": "ota_1",
            "spare_version": p4.RECOVERY,
        }
        current = {
            "mac": "test",
            "slot": "ota_1",
            "boot_id": 12,
            "version": p4.RECOVERY,
            "pending": False,
        }
        with patch.object(p4.time, "sleep"), patch.object(p4, "status", return_value=current):
            self.assertEqual(p4.wait_boot("host", prev, "recover"), current)
            current["version"] = p4.LEGACY
            with self.assertRaisesRegex(RuntimeError, "Unexpected recovery"):
                p4.wait_boot("host", prev, "recover")
