"""SQLite state: configuration, run history, users and the audit trail."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SCHEMA = """
PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON; PRAGMA secure_delete=ON;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL COLLATE NOCASE, role TEXT NOT NULL,
  pwhash TEXT NOT NULL, totp BLOB, totp_last INT DEFAULT 0, mfa INT DEFAULT 0, disabled INT DEFAULT 0,
  recovery TEXT DEFAULT '[]', created REAL, must_change INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions(token BLOB PRIMARY KEY, user INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created REAL, seen REAL, ip TEXT, agent TEXT);
CREATE TABLE IF NOT EXISTS throttle(k TEXT PRIMARY KEY, fails INT, until REAL);
CREATE TABLE IF NOT EXISTS vcenters(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, host TEXT, port INT, user TEXT,
  password BLOB, fingerprint TEXT, proxy_uuid TEXT);
CREATE TABLE IF NOT EXISTS repos(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, path TEXT UNIQUE, passphrase BLOB);
CREATE TABLE IF NOT EXISTS creds(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, user TEXT, password BLOB);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, enabled INT, spec TEXT, next_run REAL);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, job INT, kind TEXT, title TEXT, status TEXT, started REAL,
  ended REAL, user TEXT, stats TEXT DEFAULT '{}', error TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS runs_started ON runs(started);
CREATE TABLE IF NOT EXISTS runlog(run INT, ts REAL, level TEXT, msg TEXT);
CREATE INDEX IF NOT EXISTS runlog_run ON runlog(run);
CREATE TABLE IF NOT EXISTS inflight(id INTEGER PRIMARY KEY, kind TEXT, vcenter INT, vm TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS force_full(vm_key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS agents(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, token BLOB, repo INT, spec TEXT,
  next_run REAL, seen REAL, info TEXT DEFAULT '{}', pending INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, ts REAL, user TEXT, action TEXT, title TEXT, args TEXT,
  status TEXT DEFAULT 'waiting', decided_by TEXT, decided REAL);
CREATE TABLE IF NOT EXISTS load(ts INTEGER PRIMARY KEY, cpu REAL, peak REAL, mem REAL, rx REAL, tx REAL, rd REAL, wr REAL);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts REAL, user TEXT, ip TEXT, action TEXT, detail TEXT, mac TEXT);
"""


def load_master_key(path: Path) -> bytes:
    """Read the server key, creating it on first use. systemd can also supply it as a credential."""
    cred = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred and (Path(cred) / "master.key").exists():
        path = Path(cred) / "master.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    key = bytes.fromhex(path.read_text().strip())
    if len(key) != 32:
        raise ValueError("The master key must be 32 bytes")
    return key


class Database:
    def __init__(self, path: Path, master: bytes):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        old = os.umask(0o077)
        try:
            self.c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        finally:
            os.umask(old)
        self.c.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.c.executescript(SCHEMA)
        self.upgrade()
        self._aead = AESGCM(hashlib.blake2b(b"secrets", key=master, digest_size=32).digest())
        self._mac = hashlib.blake2b(b"audit", key=master, digest_size=32).digest()

    def upgrade(self) -> None:
        """Add what older databases do not have yet. Also for one that came back from a settings copy."""
        have = {r["name"] for r in self.q("PRAGMA table_info(users)")}
        for name, default in (("source", "local"), ("ext", "")):
            if name not in have:
                self.x(f"ALTER TABLE users ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")

    def q(self, sql: str, *a) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.c.execute(sql, a).fetchall()]

    def one(self, sql: str, *a) -> dict | None:
        r = self.q(sql, *a)
        return r[0] if r else None

    def x(self, sql: str, *a) -> int:
        with self.lock:
            cur = self.c.execute(sql, a)
            return cur.lastrowid if sql.lstrip()[:6].upper() == "INSERT" else cur.rowcount

    # Stored secrets are bound to their purpose, so one cannot be pasted over another.
    def seal(self, value: str, purpose: str) -> bytes:
        n = secrets.token_bytes(12)
        return n + self._aead.encrypt(n, value.encode(), purpose.encode())

    def unseal(self, blob: bytes, purpose: str) -> str:
        return self._aead.decrypt(blob[:12], blob[12:], purpose.encode()).decode()

    def setting(self, k: str, default=None):
        r = self.one("SELECT v FROM settings WHERE k=?", k)
        return json.loads(r["v"]) if r else default

    def set_setting(self, k: str, v) -> None:
        self.x("INSERT OR REPLACE INTO settings VALUES(?,?)", k, json.dumps(v))

    # ------------------------------------------------------------------ audit

    def _audit_mac(self, prev: str, row: tuple) -> str:
        return hmac.new(self._mac, (prev + json.dumps(row)).encode(), hashlib.sha256).hexdigest()

    def audit(self, user: str, ip: str, action: str, detail: str = "") -> None:
        with self.lock:
            last = self.one("SELECT id,mac FROM audit ORDER BY id DESC LIMIT 1") or {"id": 0, "mac": ""}
            row = (last["id"] + 1, round(time.time(), 3), user, ip, action, detail[:2000])
            self.x("INSERT INTO audit VALUES(?,?,?,?,?,?,?)", *row, self._audit_mac(last["mac"], row))
            self.set_setting("audit_head", row[0])
        safe = "".join(ch if ch.isprintable() else "?" for ch in f"user={user} ip={ip} action={action} {detail[:500]}")
        print("AUDIT " + safe, flush=True)

    def verify_audit(self) -> dict:
        prev, n = "", 0
        for r in self.q("SELECT * FROM audit ORDER BY id"):
            n += 1
            row = (r["id"], r["ts"], r["user"], r["ip"], r["action"], r["detail"])
            if r["id"] != n or not hmac.compare_digest(self._audit_mac(prev, row), r["mac"]):
                return {"ok": False, "entries": n, "broken_at": r["id"]}
            prev = r["mac"]
        return {"ok": n == self.setting("audit_head", 0), "entries": n}
