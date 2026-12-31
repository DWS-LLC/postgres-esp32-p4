"""Bounded SQL-only client. No silent replay or retries after uncertain writes."""

import base64
import hashlib
import http.client
import json
import time
from statistics import median

import p4limits as L
from verify import BOARDS, hardware_lock, live, p4, require


class Client:
    def __init__(self, name, *, keep=False):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        self.name = name
        self.host, self.mac = BOARDS[name]
        self.keep = keep
        self.conn = http.client.HTTPConnection(self.host, timeout=L.CLIENT_TIMEOUT_MS / 1000)
        self._key = serialization.load_pem_private_key(p4.KEY.read_bytes(), password=None)
        self._signing = ec.ECDSA(hashes.SHA256())
        self.last = None
        self.next_nonce = None

    def close(self):
        self.next_nonce = None
        self.conn.close()

    def request(self, path, body=None, headers=None):
        if not self.keep:
            return p4.request(self.host, path, body, headers, timeout=L.CLIENT_TIMEOUT_MS / 1000)
        try:
            self.conn.request("GET" if body is None else "POST", path, body, headers or {})
            response = self.conn.getresponse()
            content = response.read()
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status} {content.decode(errors='replace')}")
            self.next_nonce = response.getheader("X-Next-Challenge")
            return content
        except BaseException:
            self.close()
            raise

    def query(self, sql):
        body = sql.encode("ascii")
        require(0 < len(body) <= L.SQL_BYTES and b"\0" not in body, "bad SQL request length or NUL")
        return self.post("/sql", body)

    def batch(self, commands):
        return self.post("/batch", encode(commands))

    def post(self, path, body):
        require(path in ("/sql", "/batch"), "SQL only")
        start = time.perf_counter_ns()
        nonce = self.next_nonce or self.request("/challenge").decode("ascii")
        self.next_nonce = None
        challenged = time.perf_counter_ns()
        digest = hashlib.sha256(body).hexdigest()
        message = p4.signing_message(self.mac, nonce, path, len(body), digest)
        signature = self._key.sign(message, self._signing)
        headers = {"X-Signature": base64.b64encode(signature).decode(), "X-SHA256": digest}
        signed = time.perf_counter_ns()
        result = json.loads(self.request(path, body, headers))
        end = time.perf_counter_ns()
        self.last = [
            (challenged - start) / 1000,
            (signed - challenged) / 1000,
            (end - signed) / 1000,
            (end - start) / 1000,
        ]
        return result


def encode(commands):
    require(1 <= len(commands) <= L.BATCH_COUNT, "batch size")
    for s in commands:
        require(
            0 < len(s) <= L.SQL_BYTES and s.isascii() and s.isprintable() and not s.startswith(":"),
            "invalid statement",
        )
    body = "\n".join(commands).encode("ascii")
    require(len(body) <= L.BATCH_BYTES, "batch too large")
    return body


def batches(commands):
    group = []
    length = 0
    for stmt in commands:
        if len(group) == L.BATCH_COUNT or length + len(stmt) + bool(group) > L.BATCH_BYTES:
            yield group
            group = []
            length = 0
        length += len(stmt) + bool(group)
        group.append(stmt)
    if group:
        yield group


if __name__ == "__main__":
    with hardware_lock():
        for name in BOARDS:
            first = live(name)
            for keep in [False, True]:
                client = Client(name, keep=keep)
                samples = []
                try:
                    for i in range(21):
                        require(
                            client.query(f"SELECT 6*7+{i}")["rows"] == [[42 + i]],
                            "incorrect signed read",
                        )
                        samples.append(client.last)
                    print(
                        name,
                        keep,
                        "median us challenge, sign, post, total",
                        [round(median(col)) for col in zip(*samples[1:])],
                        flush=True,
                    )
                finally:
                    client.close()
            require(live(name)["boot_id"] == first["boot_id"], "reset")
