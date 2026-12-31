#!/usr/bin/env python3
"""Read diagnostics or send a signed command to a P4."""
import argparse
import base64
import fcntl
import hashlib
import http.client
import json
import os
import re
from contextlib import contextmanager, nullcontext
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
STATE = Path(os.environ.get("P4_STATE_DIR", "~/.local/state/postgres-esp32-p4")).expanduser()
KEY = Path(os.environ.get("P4_KEY", STATE / "control.key")).expanduser()
# Keep existing operators working until they configure P4_KEY.
if "P4_KEY" not in os.environ and "P4_STATE_DIR" not in os.environ and not KEY.exists():
    previous = Path.home() / "p4-eth/private/control.key"
    if previous.is_file():
        KEY = previous
RECOVERY = "p4-recovery-1"
LEGACY = "3.0.0"
IMAGE = ROOT / "build/dwsespp4.bin"
BOOT_TIMEOUT = 110
SQL_BYTES = 1024  # Keep the recovery CLI usable when copied on its own.


@contextmanager
def cluster_lock():
    if not STATE.is_absolute() or ((ROOT / ".git").exists() and STATE.resolve().is_relative_to(ROOT)):
        raise ValueError("P4_STATE_DIR must be an absolute path outside the checkout")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "cluster.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another P4 client holds cluster.lock") from exc
        yield


def request(host, path, body=None, headers=None, *, timeout=30):
    # A near-slot-size image can spend over 30 s in sendall while the
    # board erases and programs its inactive slot.
    conn = http.client.HTTPConnection(host, timeout=180 if path == "/update" else timeout)
    try:
        method = "GET" if body is None else "POST"
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        data = response.read()
        if response.status != http.client.OK:
            raise RuntimeError(f"HTTP {response.status} {data.decode(errors='replace')}")
        return data
    finally:
        conn.close()


def status(host, *, timeout=30):
    return json.loads(request(host, "/status", timeout=timeout))


def recovery_spare(board):
    return board.get("spare_slot") == "ota_1" and board.get("spare_version") in (RECOVERY, LEGACY)


def confirmed_recovery(board, *, legacy=False):
    # Original recovery diagnostics predate the pending field.
    return (board.get("slot") == "ota_1"
            and board.get("version") == (LEGACY if legacy else RECOVERY)
            and board.get("pending", False if legacy else None) is False)


def check_recovery_support(image):
    # Two builds share the -bound version. Only the newer /recover handler
    # knows this recovery name. Check the payload before signing an update.
    if b"/recover\0" not in image or RECOVERY.encode("ascii") + b"\0" not in image:
        raise RuntimeError(f"Missing /recover support for {RECOVERY}. Rebuild the application.")


def signing_message(mac, nonce, path, length, digest, *, legacy=False):
    if not mac or not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac.lower()):
        raise ValueError("An expected Ethernet MAC is required")
    if len(nonce) != 32 or len(bytes.fromhex(nonce)) != 16:
        raise ValueError("Invalid challenge")
    prefix = "" if legacy else mac.lower() + "\n"
    return f"{prefix}{nonce}\n{path}\n{length}\n{digest}".encode("ascii")


def sign(host, path, body, key, *, mac, legacy=False):
    nonce = request(host, "/challenge").decode("ascii")
    digest = hashlib.sha256(body).hexdigest() if path in ("/update", "/sql", "/batch") else ""
    message = signing_message(mac, nonce, path, len(body), digest, legacy=legacy)
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key)],
        input=message, stdout=subprocess.PIPE, check=True,
    ).stdout
    return {"X-Signature": base64.b64encode(signature).decode(), "X-SHA256": digest}


def query(host, sql, key=KEY, *, mac):
    body = sql.encode("ascii")
    if not 0 < len(body) <= SQL_BYTES or b"\0" in body:
        raise ValueError(f"Expected 1 to {SQL_BYTES} bytes of ASCII SQL without NUL")
    return json.loads(request(host, "/sql", body, sign(host, "/sql", body, key, mac=mac)))


def wait_boot(host, previous, command):
    deadline = time.monotonic() + BOOT_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(2)
        try:
            board = status(host)
        except (OSError, http.client.HTTPException):
            continue
        if board["mac"] != previous["mac"]:
            raise RuntimeError("Different Ethernet MAC at this address")
        if board["boot_id"] == previous["boot_id"]:
            continue
        if command in ("update", "recover") and board["slot"] == previous["slot"]:
            raise RuntimeError("Board returned to the original slot")
        if board.get("pending"):
            continue
        if command == "recover" and (
            not recovery_spare(previous) or board["slot"] != "ota_1"
            or board["version"] != previous["spare_version"]
        ):
            raise RuntimeError("Unexpected recovery image")
        return board
    raise RuntimeError("Board did not return at this address. Check DHCP and serial.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("command", choices=["status", "reboot", "update", "recover", "sql"],
                        default="status", nargs="?")
    parser.add_argument("statement", nargs="?")
    parser.add_argument("--mac", help="require this Ethernet MAC before signing")
    parser.add_argument("--legacy-v3", action="store_true",
                        help="allow unbound signing only for update/reboot on recovery v3")
    parser.add_argument("--key", type=Path, default=KEY)
    parser.add_argument("--image", type=Path, default=IMAGE)
    args = parser.parse_args()
    if (args.command == "sql") != (args.statement is not None):
        parser.error("pass one quoted statement with the sql command")
    if args.command != "status" and not args.mac:
        parser.error("signed commands require --mac from trusted inventory")
    with cluster_lock() if args.command != "status" else nullcontext():
        execute(args)


def execute(args):
    board = status(args.host)
    if args.mac and board["mac"] != args.mac.lower():
        raise RuntimeError("Unexpected Ethernet MAC")
    if args.command == "update" and not confirmed_recovery(board, legacy=args.legacy_v3):
        raise RuntimeError("Updates require confirmed recovery on ota_1. Run recover first.")
    if args.command == "recover" and not recovery_spare(board):
        raise RuntimeError("Missing recognized recovery image on ota_1")
    if args.legacy_v3 and (args.command not in ("update", "reboot")
                           or not confirmed_recovery(board, legacy=True)):
        raise RuntimeError("Legacy signing requires confirmed recovery v3 on ota_1")
    if args.command == "sql":
        board = query(args.host, args.statement, args.key, mac=args.mac)
    elif args.command != "status":
        path = "/" + args.command
        body = args.image.read_bytes() if args.command == "update" else b""
        if args.command == "update" and not args.legacy_v3:
            check_recovery_support(body)
        headers = sign(args.host, path, body, args.key, mac=args.mac, legacy=args.legacy_v3)
        request(args.host, path, body, headers)
        board = wait_boot(args.host, board, args.command)
    print(json.dumps(board, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError, http.client.HTTPException) as exc:
        sys.exit(str(exc))
