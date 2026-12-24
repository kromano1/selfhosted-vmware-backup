"""Asks the separate root service to connect NAS shares. This process has no right to mount anything itself.

See deploy/storage.py for the part that checks what is asked and mounts it.
"""

from __future__ import annotations

import json
import re
import secrets
import socket
from pathlib import Path

SOCKET = Path("/run/vmbackup-storage.sock")
BASE = Path("/mnt/vmbackup")


class StorageError(Exception):
    pass


def new_name(title: str) -> str:
    """A name for the folder the share is mounted on, unique even when two repositories have like names."""
    return (re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:24] or "share").strip("-") + "-" + secrets.token_hex(3)


def ask(op: str, at: Path | None = None, **what) -> dict:
    if not (at or SOCKET).exists():
        raise StorageError("This server cannot connect shares yet. Run deploy/install.sh on it once more.")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(290)
            s.connect(str(at or SOCKET))
            s.sendall(json.dumps({"op": op, **what}).encode() + b"\n")
            answer = b""
            while not answer.endswith(b"\n") and len(answer) < 1 << 20 and (more := s.recv(65536)):
                answer += more
        r = json.loads(answer or b'{"error": "The service gave no answer"}')
    except (OSError, ValueError) as e:
        raise StorageError(f"The service did not answer: {e}") from None
    if r.get("error"):
        raise StorageError(r["error"])
    return r


def connected() -> dict[str, bool]:
    try:
        return {n: s["mounted"] for n, s in ask("list")["shares"].items()}
    except StorageError:
        return {}


def own_address() -> str:
    """This server's address on its own network. Nothing is sent: the system only says which one it would use."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return ""
