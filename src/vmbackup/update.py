"""Asks the separate root updater for new versions. This process has no right to install anything itself.

See deploy/updater.py for the part that checks signatures and installs.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import socket
import time
from pathlib import Path

from . import __version__

SOCKET = Path("/run/vmbackup-update.sock")
STATUS = Path("/var/lib/vmbackup-update/status.json")
APP = Path("/opt/vmbackup/current/VMwareBackup.exe")
_asked = 0.0  # when this process last asked for an install


class UpdateError(Exception):
    pass


def _read() -> dict:
    try:
        d = json.loads(STATUS.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _installing(s: dict) -> bool:
    # The updater touches its file every few seconds. A quiet one has crashed or the machine restarted.
    return s.get("state") == "installing" and time.time() - s.get("beat", 0) < 60


def running() -> bool:
    if time.time() - _asked < 20:
        return True
    return STATUS.exists() and _installing(_read())


def available() -> str:
    """The version waiting to be installed, or nothing."""
    a = _read().get("available") or {}
    return a["version"] if a and a.get("version") != __version__ else ""


def state() -> dict:
    s = _read()
    st = s.get("state", "idle")
    if st == "installing" and not _installing(s):
        st, s["error"] = "failed", s.get("error") or "The update stopped before it finished. The version below is the one running now."
    return {
        "current": __version__, "installed": SOCKET.exists(), "state": st, "ready": bool(s.get("ready")), "signed": s.get("signed", True),
        "available": s.get("available") if available() else None, "app": APP.exists(),
        **{k: s.get(k) for k in ("checked", "problem", "refused", "repo", "version", "previous", "step", "error", "log", "finished")},
    }  # fmt: skip


def changes() -> list[dict]:
    """The parts of the change log that came with this version, the newest first."""
    for f in (Path(__file__).parent / "CHANGELOG.md", Path(__file__).parents[2] / "CHANGELOG.md"):  # installed, or a checkout
        if f.is_file():
            parts = re.split(r"^## ", f.read_text(encoding="utf-8"), flags=re.M)[1:]
            lines = [[re.sub(r"\s+", " ", x).strip() for x in re.split(r"^- ", p, flags=re.M)[1:]] for p in parts]
            return [{"version": p.split()[0], "changes": c} for p, c in zip(parts, lines, strict=True)]
    return []


def _number(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def news(db, uid: int) -> list[dict]:
    """What is new for this person since the version that they saw last."""
    seen = db.setting("seen_version", {})
    old = seen.get(str(uid))
    if old == __version__:
        return []
    if not old:  # new here, or this version is the first that keeps track: then the updater knows what was there before
        s = _read()
        if s.get("state") == "done" and s.get("version") == __version__ and time.time() - (s.get("finished") or 0) < 14 * 86400:
            old = s.get("previous")
    new = [c for c in changes() if _number(old) < _number(c["version"]) <= _number(__version__)] if old else []
    if not new:
        saw(db, uid)
    return new


def saw(db, uid: int) -> None:
    db.set_setting("seen_version", {**db.setting("seen_version", {}), str(uid): __version__})


def app_hash() -> str:
    st = APP.stat()
    return _hash(st.st_mtime_ns, st.st_size)


@functools.lru_cache(maxsize=2)
def _hash(_when: int, _size: int) -> str:
    with APP.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def hold() -> None:
    """Refuse new work from now on. It ends by itself if no install follows."""
    global _asked
    _asked = time.time()


def ask(op: str, version: str = "") -> None:
    global _asked
    if not SOCKET.exists():
        _asked = 0.0
        raise UpdateError("The updater is not installed. Run deploy/install.sh on the server once.")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(330)
            s.connect(str(SOCKET))
            s.sendall(json.dumps({"op": op, "version": version}).encode() + b"\n")
            answer = b""
            while not answer.endswith(b"\n") and len(answer) < 8192 and (more := s.recv(4096)):
                answer += more
        r = json.loads(answer or b'{"error": "The updater gave no answer"}')
    except (OSError, ValueError) as e:
        _asked = 0.0
        raise UpdateError(f"The updater did not answer: {e}") from None
    if r.get("error"):
        _asked = 0.0
        raise UpdateError(r["error"])
