"""Passwords, one-time codes, sessions and roles."""

from __future__ import annotations

import hashlib
import json
import secrets
import time

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

from .db import Database

ROLES = {
    "viewer": {"view"},
    "operator": {"view", "run"},
    "restorer": {"view", "run", "restore"},
    "admin": {"view", "run", "restore", "admin"},
}
IDLE = 30 * 60
ABSOLUTE = 12 * 3600
MIN_PASSWORD = 10
_ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
_DUMMY = _ph.hash(secrets.token_hex(16))


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401, code: str = ""):
        super().__init__(message)
        self.status, self.code = status, code


def check_password_rules(name: str, pw: str) -> None:
    if len(pw) < MIN_PASSWORD or len(pw) > 256:
        raise AuthError(f"Use a password of at least {MIN_PASSWORD} characters", 400)
    if name.lower() in pw.lower() or len(set(pw)) < 6:
        raise AuthError("That password is too easy to guess", 400)


class Auth:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ users

    def create_user(self, name: str, password: str, role: str, must_change: bool = False) -> int:
        if role not in ROLES or not (1 <= len(name) <= 64) or not name.isprintable():
            raise AuthError("Invalid user name or role", 400)
        check_password_rules(name, password)
        return self.db.x(
            "INSERT INTO users(name,role,pwhash,created,must_change) VALUES(?,?,?,?,?)",
            name, role, _ph.hash(password), time.time(), int(must_change),
        )  # fmt: skip

    def set_password(self, uid: int, password: str, must_change: bool = False, keep: bytes = b"") -> None:
        u = self.db.one("SELECT name FROM users WHERE id=?", uid)
        check_password_rules(u["name"], password)
        self.db.x("UPDATE users SET pwhash=?, must_change=? WHERE id=?", _ph.hash(password), int(must_change), uid)
        self.db.x("DELETE FROM sessions WHERE user=? AND token<>?", uid, keep)

    def _verify(self, user: dict | None, password: str) -> bool:
        try:
            return _ph.verify(user["pwhash"] if user else _DUMMY, password) and user is not None
        except (Argon2Error, InvalidHashError):
            return False

    # ------------------------------------------------------------------ throttling

    def _check_throttle(self, *keys: str) -> None:
        for k in keys:
            r = self.db.one("SELECT until FROM throttle WHERE k=?", k)
            if r and r["until"] > time.time():
                raise AuthError(f"Too many attempts. Try again in {int(r['until'] - time.time()) + 1} seconds", 429)

    def _fail(self, *keys: str) -> None:
        for k in keys:
            with self.db.lock:
                r = self.db.one("SELECT fails,until FROM throttle WHERE k=?", k)
                n = (r["fails"] if r and r["until"] > time.time() - 3600 else 0) + 1
                wait = 0 if n < 5 else min(900, 2 ** (n - 2))
                self.db.x("INSERT OR REPLACE INTO throttle VALUES(?,?,?)", k, n, time.time() + wait)

    # ------------------------------------------------------------------ one-time codes

    def begin_totp(self, uid: int) -> tuple[str, str]:
        u = self.db.one("SELECT name,mfa FROM users WHERE id=?", uid)
        if u["mfa"]:
            raise AuthError("Two-factor sign-in is already on", 400)
        secret = pyotp.random_base32()
        self.db.x("UPDATE users SET totp=? WHERE id=?", self.db.seal(secret, f"totp:{uid}"), uid)
        return secret, pyotp.TOTP(secret).provisioning_uri(u["name"], issuer_name="VMware Backup")

    def finish_totp(self, uid: int, code: str) -> list[str]:
        if not self._totp(uid, code):
            raise AuthError("That code is not right", 400)
        codes = [secrets.token_hex(5) for _ in range(10)]
        hashes = json.dumps([hashlib.sha256(c.encode()).hexdigest() for c in codes])
        self.db.x("UPDATE users SET mfa=1, recovery=? WHERE id=?", hashes, uid)
        return codes

    def stop_totp(self, uid: int) -> None:
        self.db.x("UPDATE users SET mfa=0, totp=NULL, totp_last=0, recovery='[]' WHERE id=?", uid)

    def _totp(self, uid: int, code: str) -> bool:
        with self.db.lock:
            u = self.db.one("SELECT totp,totp_last FROM users WHERE id=?", uid)
            if not u["totp"] or not (code.isascii() and code.isdigit() and len(code) == 6):
                return False
            t = pyotp.TOTP(self.db.unseal(u["totp"], f"totp:{uid}"))
            now = int(time.time()) // 30
            for step in (now - 1, now, now + 1):
                # Each time step works once, so a code seen over someone's shoulder is useless.
                if step > u["totp_last"] and secrets.compare_digest(t.at(step * 30), code):
                    self.db.x("UPDATE users SET totp_last=? WHERE id=?", step, uid)
                    return True
        return False

    def _second_factor(self, u: dict, code: str) -> bool:
        code = code.strip().replace(" ", "").lower()
        if self._totp(u["id"], code):
            return True
        with self.db.lock:
            left = json.loads(self.db.one("SELECT recovery FROM users WHERE id=?", u["id"])["recovery"])
            h = hashlib.sha256(code.encode()).hexdigest()
            if h in left:
                left.remove(h)
                self.db.x("UPDATE users SET recovery=? WHERE id=?", json.dumps(left), u["id"])
                return True
        return False

    # ------------------------------------------------------------------ sessions

    def login(self, name: str, password: str, code: str, ip: str, agent: str) -> tuple[str, dict]:
        keys = (f"u:{name.lower()}", f"ip:{ip}")
        self._check_throttle(*keys)
        u = self.db.one("SELECT * FROM users WHERE name=?", name)
        if not self._verify(u, password) or u["disabled"]:
            self._fail(*keys)
            raise AuthError("Wrong user name, password or code")
        if u["mfa"]:
            if not code:
                raise AuthError("Enter your six-digit code", 401, "need_code")
            if not self._second_factor(u, code):
                self._fail(*keys)
                raise AuthError("Wrong user name, password or code")
        self.db.x("DELETE FROM throttle WHERE k=?", keys[0])
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.db.x(
            "INSERT INTO sessions VALUES(?,?,?,?,?,?)", self.key(token), u["id"], now, now, ip, agent[:200]
        )
        return token, u

    @staticmethod
    def key(token: str) -> bytes:
        return hashlib.sha256(token.encode()).digest()

    def session(self, token: str, present: bool = True) -> dict | None:
        """Whose session this is. ``present`` is False when a page refreshed by itself, which must not keep it open."""
        now = time.time()
        k = self.key(token)
        r = self.db.one(
            "SELECT u.id,u.name,u.role,u.mfa,u.must_change,u.disabled,s.created,s.seen FROM sessions s"
            " JOIN users u ON u.id=s.user WHERE s.token=?", k,
        )  # fmt: skip
        if not r:
            return None
        if r["disabled"] or now - r["seen"] > IDLE or now - r["created"] > ABSOLUTE:
            self.db.x("DELETE FROM sessions WHERE token=?", k)
            return None
        if present and now - r["seen"] > 30:
            self.db.x("UPDATE sessions SET seen=? WHERE token=?", now, k)
        r["key"] = k
        return r

    def logout(self, token: str) -> None:
        self.db.x("DELETE FROM sessions WHERE token=?", self.key(token))

    def reauthenticate(self, uid: int, password: str, code: str) -> None:
        """Ask for proof again before anything that destroys data or weakens security."""
        k = f"r:{uid}"
        self._check_throttle(k)
        u = self.db.one("SELECT * FROM users WHERE id=?", uid)
        if not self._verify(u, password) or (u["mfa"] and not self._second_factor(u, code)):
            self._fail(k)
            raise AuthError("Password or code is not right", 403, "reauth")
        self.db.x("DELETE FROM throttle WHERE k=?", k)
