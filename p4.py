#!/usr/bin/env python3
"""Read diagnostics or send a signed command to a P4."""
import argparse
import base64
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
KEY = Path.home() / "p4-eth/private/control.key"
IMAGE = ROOT / "build/dwsespp4.bin"
BOOT_TIMEOUT = 110
SQL_BYTES = 1024  # Keep the recovery CLI usable when copied on its own.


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


def v3_spare(board):
    return board.get("spare_slot") == "ota_1" and board.get("spare_version") == "3.0.0"


def sign(host, path, body, key):
    nonce = request(host, "/challenge").decode("ascii")
    if len(nonce) != 32 or len(bytes.fromhex(nonce)) != 16:
        raise ValueError("Invalid challenge")
    digest = hashlib.sha256(body).hexdigest() if path in ("/update", "/sql", "/batch") else ""
    message = f"{nonce}\n{path}\n{len(body)}\n{digest}".encode()
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key)],
        input=message, stdout=subprocess.PIPE, check=True,
    ).stdout
    return {"X-Signature": base64.b64encode(signature).decode(), "X-SHA256": digest}


def query(host, sql, key=KEY):
    body = sql.encode("ascii")
    if not 0 < len(body) <= SQL_BYTES or b"\0" in body:
        raise ValueError(f"Expected 1 to {SQL_BYTES} bytes of ASCII SQL without NUL")
    return json.loads(request(host, "/sql", body, sign(host, "/sql", body, key)))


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
        if command == "recover" and (board["slot"], board["version"]) != ("ota_1", "3.0.0"):
            raise RuntimeError("Unexpected recovery image")
        if board.get("pending"):
            continue
        return board
    raise RuntimeError("Board did not return at this address. Check DHCP and serial.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("command", choices=["status", "reboot", "update", "recover", "sql"],
                        default="status", nargs="?")
    parser.add_argument("statement", nargs="?")
    parser.add_argument("--mac", help="require this Ethernet MAC before signing")
    parser.add_argument("--key", type=Path, default=KEY)
    parser.add_argument("--image", type=Path, default=IMAGE)
    args = parser.parse_args()
    if (args.command == "sql") != (args.statement is not None):
        parser.error("pass one quoted statement with the sql command")
    board = status(args.host)
    if args.mac and board["mac"] != args.mac.lower():
        raise RuntimeError("Unexpected Ethernet MAC")
    if args.command == "update" and v3_spare(board):
        raise RuntimeError("Update would overwrite v3. Run recover first and verify v3 on ota_1.")
    if args.command == "sql":
        board = query(args.host, args.statement, args.key)
    elif args.command != "status":
        path = "/" + args.command
        body = args.image.read_bytes() if args.command == "update" else b""
        headers = sign(args.host, path, body, args.key)
        request(args.host, path, body, headers)
        board = wait_boot(args.host, board, args.command)
    print(json.dumps(board, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError, http.client.HTTPException) as exc:
        sys.exit(str(exc))
