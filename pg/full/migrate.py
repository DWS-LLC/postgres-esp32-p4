"""Move legacy inventory and coordinator state out of this checkout, offline."""

import fcntl
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import p4


def migrate(root):
    old = root / ".pg/full"
    old.mkdir(parents=True, exist_ok=True)
    with p4.cluster_lock(), (old / "cluster.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        files = [old.parent / "boards.json", old / "cluster.previous.json", old / "cluster.json"]
        files += sorted(old.glob("stream_*.json"))
        data = {src: src.read_bytes() for src in files if src.is_file()}
        for src, contents in data.items():
            json.loads(contents)
            dst = p4.STATE / src.name
            if dst.exists() and dst.read_bytes() != contents:
                raise RuntimeError(f"Conflicting state at {dst} and {src}. Both copies retained.")
        for src, contents in data.items():
            dst = p4.STATE / src.name
            if not dst.exists():
                with tempfile.NamedTemporaryFile(dir=p4.STATE, delete=False) as tmp:
                    tmp.write(contents)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    if hasattr(fcntl, "F_FULLFSYNC"):
                        fcntl.fcntl(tmp, fcntl.F_FULLFSYNC)
                os.replace(tmp.name, dst)
            dst.chmod(0o600)
        fd = os.open(p4.STATE, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        for src, contents in data.items():
            if (p4.STATE / src.name).read_bytes() != contents or src.read_bytes() != contents:
                raise RuntimeError(f"State changed during migration at {src}")
        for src in data:
            src.unlink()
        return len(data)


if __name__ == "__main__":
    print("Moved", migrate(ROOT), "state files to", p4.STATE)
