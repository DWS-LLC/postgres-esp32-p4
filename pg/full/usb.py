"""Plan a recovery-only USB install. Only --flash-blank can write to a device."""

import argparse
import json
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import verify
from check import REV_MAX, REV_MIN, supported_revision
from verify import OUT, ROOT, p4, require

FLASH = 32 * 1024**2
SLOT = 8 * 1024**2
RECOVERY_OFFSET = 0x810000


def plan():
    # Refuse to provision a recovery key unless we can sign for both builds.
    recovery = ROOT / "build-recovery"
    public = subprocess.check_output(["openssl", "pkey", "-in", p4.KEY, "-pubout"])
    require(public == (ROOT / "main/control.pem").read_bytes(), "wrong control key")
    require(verify.digest() == (OUT / "verified").read_text(), "repeat local verification")
    require(public in verify.IMAGE.read_bytes(), "application uses another public key")
    app = recovery / "dwsespp4.bin"
    image = app.read_bytes()
    require(0 < len(image) < SLOT and image[0] == 0xE9, "bad recovery image")
    require(
        image[48:80].rstrip(b"\0") == p4.RECOVERY.encode()
        and image[80:112].rstrip(b"\0") == b"dwsespp4"
        and public in image,
        "wrong recovery build or key",
    )
    boot = recovery / "bootloader/bootloader.bin"
    require(0 < boot.stat().st_size <= 0x6000, "bootloader does not fit")
    table = recovery / "partition_table/partition-table.bin"
    data = table.read_bytes()
    require(
        data == (ROOT / "build-fast/partition_table/partition-table.bin").read_bytes(),
        "partition tables differ",
    )
    for index, name, kind, subtype, offset, size in [
        (1, b"otadata", 1, 0, 0xD000, 8192),
        (3, b"ota_0", 0, 16, 0x10000, SLOT),
        (4, b"ota_1", 0, 17, RECOVERY_OFFSET, SLOT),
    ]:
        entry = struct.unpack_from("<HBBII16sI", data, index * 32)
        require(
            entry == (0x50AA, kind, subtype, offset, size, name.ljust(16, b"\0"), 0),
            "wrong OTA layout",
        )
    for suffix in ("recovery", "fast"):
        settings = (OUT / f"sdkconfig.{suffix}").read_text().splitlines()
        require("CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y" in settings, "rollback disabled")
        require(
            f"CONFIG_ESP_REV_MIN_FULL={REV_MIN}" in settings
            and f"CONFIG_ESP_REV_MAX_FULL={REV_MAX}" in settings,
            f"unexpected silicon revision range in {suffix} build",
        )
    config = json.loads((recovery / "flasher_args.json").read_text())
    require(
        config["flash_settings"] == {"flash_mode": "dio", "flash_size": "32MB", "flash_freq": "80m"}
        and config["extra_esptool_args"]["chip"] == "esp32p4",
        "unexpected target",
    )
    # Check the OTA payload's actual /recover decision against this specific
    # recovery descriptor before opening the serial port.
    subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--with",
            "unicorn==2.1.4",
            "python",
            "pg/full/tests/recovery_rv.py",
        ],
        cwd=ROOT,
        check=True,
    )
    # Empty otadata and ota_0. IDF finds ota_1 on the fallback scan and
    # records it as valid, so the first signed install can roll back to it.
    return [(0x2000, boot), (0x8000, table), (RECOVERY_OFFSET, app)]


def check_board(port):
    tool = [sys.executable, "-m", "esptool", "--chip", "esp32p4", "--port", port]
    info = subprocess.check_output(tool + ["flash_id"], text=True)
    print(info)
    # ESP-IDF 5.5 ships esptool 4.x. Unknown output must fail closed.
    chip = re.search(r"^Chip is ESP32-P4 \(revision v([0-9.]+)\)$", info, re.MULTILINE)
    require(chip and supported_revision(chip[1]), "expected ESP32-P4 silicon v3.1 to v3.99")
    require("Detected flash size: 32MB" in info.splitlines(), "expected a 32 MiB board")
    print("Chip revision and flash size match. Flash contents have not been checked.")
    return tool


def provision(port, files):
    tool = check_board(port)
    with tempfile.TemporaryDirectory() as tmp:
        blank = Path(tmp) / "blank.bin"
        blank.write_bytes(b"\xff" * FLASH)
        # esptool exits nonzero on any mismatch. Never erase a used device.
        subprocess.run(tool + ["verify_flash", "0x0", str(blank)], check=True)
    args = ["write_flash", "--flash_mode", "dio", "--flash_freq", "80m", "--flash_size", "32MB"]
    for offset, path in files:
        args.extend([hex(offset), str(path)])
    subprocess.run(tool + args, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check-board", metavar="PORT", help="check silicon and flash size only")
    action.add_argument("--flash-blank", metavar="PORT", help="provision one unused board via USB")
    args = parser.parse_args()
    if args.check_board:
        with p4.cluster_lock():
            check_board(args.check_board)
        return
    files = plan()
    for address, file in files:
        print(f"{address:#010x}  {file.relative_to(ROOT)}  {file.stat().st_size:,} bytes")
    if args.flash_blank:
        with p4.cluster_lock():
            provision(args.flash_blank, files)
    else:
        print("Plan only. No USB device opened.")


if __name__ == "__main__":
    main()
