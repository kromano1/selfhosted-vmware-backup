"""Sign in with the accounts of Active Directory or another LDAP directory.

A small client that knows only what this needs: an encrypted connection, a simple bind and a search. Filters are
built as binary structures from separate values, never as text, so nothing typed at the sign-in page can change
a question. There is no way to use a connection without TLS, because a bind sends the password itself.

The server keeps its own accounts too, and they always win. If the directory is down or taken over, a local
administrator can still get in.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import socket
import ssl
import warnings

from cryptography import x509

from .vsphere import PinnedContext

ROLES = ("admin", "restorer", "operator", "viewer")  # the strongest first: that is the one a person gets
STARTTLS = "1.3.6.1.4.1.1466.20037"
IN_CHAIN = "1.2.840.113556.1.4.1941"  # Active Directory: also members of groups within the group
MOST = 4 << 20
CHECK_EVERY = 600


class DirectoryError(Exception):
    pass


class Unreachable(DirectoryError):
    pass


# ---------------------------------------------------------------------- the protocol


def tlv(tag: int, body: bytes) -> bytes:
    n = len(body)
    size = bytes([n]) if n < 128 else bytes([0x80 | (n.bit_length() + 7) // 8]) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + size + body


def text(s: str | bytes, tag: int = 0x04) -> bytes:
    return tlv(tag, s.encode() if isinstance(s, str) else s)


def number(n: int, tag: int = 0x02) -> bytes:
    return tlv(tag, n.to_bytes(n.bit_length() // 8 + 1, "big"))


def parts(buf: bytes) -> list[tuple[int, bytes]]:
    """The elements in a buffer, each as its tag and its content."""
    out, i = [], 0
    while i < len(buf):
        if i + 2 > len(buf):
            raise DirectoryError("The directory sent an answer that makes no sense")
        tag, n, i = buf[i], buf[i + 1], i + 2
        if n & 0x80:
            k = n & 0x7F
            if not 1 <= k <= 4 or i + k > len(buf):
                raise DirectoryError("The directory sent an answer that makes no sense")
            n, i = int.from_bytes(buf[i : i + k], "big"), i + k
        if i + n > len(buf):
            raise DirectoryError("The directory sent an answer that makes no sense")
        out.append((tag, buf[i : i + n]))
        i += n
    return out


def equal(attr: str, value: str | bytes) -> bytes:
    return tlv(0xA3, text(attr) + text(value))


def every(*f: bytes) -> bytes:
    return tlv(0xA0, b"".join(f))


def either(*f: bytes) -> bytes:
    return tlv(0xA1, b"".join(f))


def has(attr: str) -> bytes:
    return text(attr, 0x87)


def chain(attr: str, value: str) -> bytes:
    return tlv(0xA9, text(IN_CHAIN, 0x81) + text(attr, 0x82) + text(value, 0x83))


class Client:
    """One connection. Encrypted before anything is asked."""

    def __init__(self, cfg: dict, server: str, ctx: ssl.SSLContext | None = None):
        self.id, self.buf, self.server = 0, b"", server
        host, port = split(server, cfg["security"])
        try:
            self.s = socket.create_connection((host, port), timeout=6)
            self.s.settimeout(15)
            if cfg["security"] == "starttls":
                code, why = self._result(self._ask(tlv(0x77, text(STARTTLS, 0x80))), 0x78)
                if code or self.buf:  # anything already waiting would be read as if it had come encrypted
                    raise DirectoryError(f"{server} does not offer encryption on this port. {why}".strip())
            self.s = (ctx or context(cfg)).wrap_socket(self.s, server_hostname=host)
        except ssl.SSLCertVerificationError as e:
            self.close()
            raise DirectoryError(f"The certificate of {server} is not trusted: {e.verify_message}. "
                                 "Paste your certificate authority's certificate, or read the server's.") from e  # fmt: skip
        except ssl.SSLError as e:
            self.close()
            raise DirectoryError(f"No safe connection to {server}: {e}") from e
        except OSError as e:
            self.close()
            raise Unreachable(f"{server} did not answer: {e.strerror or e}") from e
        except DirectoryError:
            self.close()
            raise

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_a) -> None:
        self.close()

    def close(self) -> None:
        with contextlib.suppress(AttributeError, OSError):
            self.s.close()

    def _ask(self, op: bytes) -> list[tuple[int, bytes]]:
        """Send a request and return its answers, up to the one that ends it."""
        self.id += 1
        out, size = [], 0
        try:
            self.s.sendall(tlv(0x30, number(self.id) + op))
            while True:
                m = parts(self._message())
                if len(m) < 2 or m[0][0] != 0x02:
                    raise DirectoryError("The directory sent an answer that makes no sense")
                if int.from_bytes(m[0][1], "big") != self.id:
                    raise DirectoryError("The directory ended the connection")
                size += len(m[1][1])
                if size > MOST:
                    raise DirectoryError("The directory sent far more than was asked for")
                out.append(m[1])
                if m[1][0] not in (0x64, 0x73):  # entries and referrals are followed by more
                    return out
        except OSError as e:
            raise Unreachable(f"The connection to {self.server} dropped: {e.strerror or e}") from e

    def _message(self) -> bytes:
        while True:
            b = self.buf
            if len(b) >= 2:
                k = b[1] & 0x7F if b[1] & 0x80 else 0
                if b[0] != 0x30 or k > 4 or b[1] == 0x80:
                    raise DirectoryError("That does not look like an LDAP server")
                if len(b) >= 2 + k:
                    n = int.from_bytes(b[2 : 2 + k], "big") if k else b[1]
                    if n > MOST:
                        raise DirectoryError("The directory sent far more than was asked for")
                    if len(b) >= 2 + k + n:
                        self.buf = b[2 + k + n :]
                        return b[2 + k : 2 + k + n]
            got = self.s.recv(65536)
            if not got:
                raise OSError(0, "the server closed it")
            self.buf += got

    @staticmethod
    def _result(answers: list[tuple[int, bytes]], tag: int) -> tuple[int, str]:
        kind, body = answers[-1]
        p = parts(body)
        if kind != tag or len(p) < 3:
            raise DirectoryError("The directory sent an answer that makes no sense")
        return int.from_bytes(p[0][1], "big"), p[2][1].decode(errors="replace").strip("\x00 \n")

    def bind(self, dn: str, password: str) -> tuple[bool, str]:
        """Whether this password belongs to this account, and otherwise what the directory says about it."""
        if not dn or not password:
            return False, "no password"  # an empty one would count as an anonymous sign-in, and succeed
        code, why = self._result(self._ask(tlv(0x60, number(3) + text(dn) + text(password, 0x80))), 0x61)
        if code in (0, 49, 50, 53, 19, 32, 34):
            return code == 0, why or f"code {code}"
        raise DirectoryError(f"The directory refused the sign-in: {why or f'code {code}'}")

    def search(self, base: str, only: bytes, attrs: list[str], one: bool = False, most: int = 2) -> list[dict]:
        """Entries under a place, or just that place itself. Values are bytes, by lower-case attribute name."""
        op = text(base) + number(0 if one else 2, 0x0A) + number(0, 0x0A) + number(most) + number(10) + tlv(0x01, b"\0")
        got = self._ask(tlv(0x63, op + only + tlv(0x30, b"".join(text(a) for a in attrs))))
        code, why = self._result(got, 0x65)
        if code == 32 and one:
            return []
        if code not in (0, 4):  # 4: there are more than we wanted to know about
            raise DirectoryError(f"The directory did not answer a search: {why or f'code {code}'}")
        out = []
        for tag, body in got[:-1]:
            if tag != 0x64:
                continue
            p = parts(body)
            entry = {"dn": p[0][1].decode()}
            for _, a in parts(p[1][1]):
                k, values = parts(a)
                entry[k[1].decode().lower()] = [v for _, v in parts(values[1])]
            out.append(entry)
        return out


def split(server: str, security: str) -> tuple[str, int]:
    host, _, port = server.partition(":")
    return host, int(port) if port else 636 if security == "ldaps" else 389


def context(cfg: dict) -> ssl.SSLContext:
    if cfg.get("fingerprints"):
        return PinnedContext(set(cfg["fingerprints"]))
    c = ssl.create_default_context(cadata=cfg.get("ca") or None)
    c.minimum_version = ssl.TLSVersion.TLSv1_2
    c.verify_flags &= ~ssl.VERIFY_X509_STRICT  # home-made authorities often leave out fields that have no part in the proof
    return c


# ---------------------------------------------------------------------- settings


def load(db) -> dict | None:
    return db.setting("ldap")


def public(db) -> dict:
    c = dict(load(db) or {"enabled": False})
    has = bool(c.pop("sealed", ""))
    return {**c, "has_password": has}


def names(c: dict) -> dict:
    c = {**c, "servers": [s.strip().lower() for s in c["servers"] if s.strip()]}
    if not c["servers"]:
        raise DirectoryError("Enter at least one server")
    for s in c["servers"]:
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:\d{1,5})?", s):
            raise DirectoryError(f"{s[:60]} is not a server name. Enter a name such as dc1.example.lan, or name:port")
    return c


def draft(db, new: dict) -> dict:
    """What was filled in, made complete. The stored password is only ever used with the servers it was given for."""
    old = load(db) or {}
    c = {k: v for k, v in new.items() if k not in ("password", "proof")}
    c = names(c)
    if c.get("ca"):
        try:
            x509.load_pem_x509_certificates(c["ca"].encode())
        except ValueError as e:
            raise DirectoryError("That is not a certificate. It starts with -----BEGIN CERTIFICATE-----") from e
    same = all(old.get(k) == c.get(k) for k in ("servers", "user", "security", "ca", "fingerprints"))
    if new.get("password"):
        c["_password"] = new["password"]
    elif old.get("sealed") and same:
        c["_password"] = _password(db, old)
    else:
        raise DirectoryError("Enter the lookup account's password again, because the servers, the account or the certificate changed"
                             if old.get("sealed") else "Enter the lookup account's password")  # fmt: skip
    return c


def save(db, c: dict) -> None:
    keep = {k: v for k, v in c.items() if k[0] != "_"}
    db.set_setting("ldap", {**keep, "sealed": db.seal(c["_password"], "ldap").hex()})


def _password(db, c: dict) -> str:
    return c.get("_password") or db.unseal(bytes.fromhex(c["sealed"]), "ldap")


def certificates(c: dict) -> list[dict]:
    """The certificate that each server shows, for a person to compare. Nothing is trusted yet, and nothing is sent."""
    look = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    look.check_hostname = False
    look.verify_mode = ssl.CERT_NONE
    out = []
    for s in c["servers"]:
        with Client(c, s, look) as conn:
            raw = conn.s.getpeercert(binary_form=True)
        out.append({"server": s, "fingerprint": hashlib.sha256(raw).hexdigest(), "until": None, "issuer": ""})
        with contextlib.suppress(ValueError), warnings.catch_warnings(action="ignore"):  # some are made carelessly
            cert = x509.load_der_x509_certificate(raw)
            out[-1].update(until=cert.not_valid_after_utc.timestamp(), issuer=cert.issuer.rfc4514_string()[:200])
    return out


# ---------------------------------------------------------------------- people


@contextlib.contextmanager
def lookup(db, c: dict):
    """A connection signed in as the lookup account, to the first server that answers."""
    why = None
    for s in c["servers"]:
        try:
            conn = Client(c, s)
        except Unreachable as e:
            why = e
            continue
        with conn:
            ok, said = conn.bind(c["user"], _password(db, c))
            if not ok:
                raise DirectoryError(f"The directory refused the lookup account: {explain(said)}")
            yield conn
        return
    raise why or Unreachable("No directory server is set up")


def explain(said: str) -> str:
    """What Active Directory means by its codes."""
    m = re.search(r"data ([0-9a-f]{3})", said)
    return {"525": "no such account", "52e": "wrong password", "530": "not allowed at this hour", "531": "not allowed from this server",
            "532": "the password has expired", "533": "the account is disabled", "701": "the account has expired",
            "773": "the password must be changed first", "775": "the account is locked"}.get(m[1] if m else "", said[:200])  # fmt: skip


def _first(e: dict, *attrs: str) -> bytes:
    return next((e[a.lower()][0] for a in attrs if e.get(a.lower())), b"")


def find(conn: Client, c: dict, name: str) -> dict | None:
    """The person with this sign-in name."""
    if not 1 <= len(name) <= 128 or not name.isprintable():
        return None
    if c["kind"] == "ad":
        name = name.rsplit("\\", 1)[-1]  # EXAMPLE\sam
        who = every(equal("objectClass", "user"), equal("objectCategory", "person"),
                    either(equal("sAMAccountName", name), equal("userPrincipalName", name)))  # fmt: skip
        attrs = ["sAMAccountName", "objectGUID", "userAccountControl"]
    else:
        who = every(has("objectClass"), equal(c["attribute"], name))
        attrs = [c["attribute"], "entryUUID", "ipaUniqueID", "nsUniqueId"]
    got = conn.search(c["base"], who, attrs)
    if len(got) != 1:
        return None  # nobody, or not clear who
    e = got[0]
    shown = _first(e, attrs[0]).decode(errors="replace")
    if not shown or len(shown) > 64 or not shown.isprintable():
        return None
    ident = _first(e, *attrs[1:2 if c["kind"] == "ad" else None])
    off = c["kind"] == "ad" and int(_first(e, "userAccountControl") or b"0") & 2
    return {"dn": e["dn"], "name": shown, "id": ident.hex() if ident else e["dn"].lower(), "disabled": bool(off)}


def role_of(conn: Client, c: dict, who: dict) -> str | None:
    """The strongest role that this person's groups give, or nothing."""
    for role in ROLES:
        group = (c.get("groups") or {}).get(role)
        if not group:
            continue
        if c["kind"] == "ad":
            hit = conn.search(who["dn"], chain("memberOf", group), ["cn"], one=True)
        else:
            hit = (conn.search(group, either(equal("member", who["dn"]), equal("uniqueMember", who["dn"]),
                                             equal("memberUid", who["name"])), ["cn"], one=True)
                   or conn.search(who["dn"], equal("memberOf", group), ["cn"], one=True))  # fmt: skip
        if hit:
            return role
    return None


def resolve_groups(conn: Client, c: dict) -> dict:
    """Groups by their full names. People may type just the short one."""
    out = {}
    for role in ROLES:
        want = ((c.get("groups") or {}).get(role) or "").strip()
        if not want:
            continue
        if "=" in want:
            got = conn.search(want, has("objectClass"), ["cn"], one=True)
        else:
            kinds = [equal("objectClass", k) for k in ("group", "groupOfNames", "groupOfUniqueNames", "posixGroup")]
            got = conn.search(c["base"], every(either(*kinds), equal("cn", want)), ["cn"])
        if len(got) != 1:
            raise DirectoryError(f"The group {want[:100]} was {'found more than once. Enter its full name' if got else 'not found'}")
        out[role] = got[0]["dn"]
    if not out:
        raise DirectoryError("Choose a group for at least one role, or nobody can sign in this way")
    return out


def check(db, c: dict, name: str = "", password: str = "") -> dict:
    """Try settings before they are kept: the connection, the lookup account, the groups, and a person if one is given."""
    with lookup(db, c) as conn:
        if not conn.search(c["base"], has("objectClass"), ["objectClass"], one=True):
            raise DirectoryError(f"There is no {c['base']} in this directory")
        out = {"server": conn.server, "groups": resolve_groups(conn, c)}
        if name:
            who = find(conn, c, name)
            if not who:
                raise DirectoryError(f"{name[:64]} was not found under {c['base']}")
            out |= {"name": who["name"], "dn": who["dn"], "disabled": who["disabled"], "role": role_of(conn, {**c, **out}, who)}
            if password:
                ok, said = conn.bind(who["dn"], password)
                out |= {"password": ok, "said": "" if ok else explain(said)}
        return out


def sign_in(db, name: str, password: str) -> tuple[dict | None, str]:
    """The person, if name and password are right, and otherwise the reason for the audit log."""
    c = load(db)
    with lookup(db, c) as conn:
        who = find(conn, c, name)
        if not who:
            return None, "not in the directory"
        role = role_of(conn, c, who)
        ok, said = conn.bind(who["dn"], password)
        if not ok or who["disabled"]:
            return None, explain(said) if not ok else "the account is disabled"
        return {**who, "role": role}, ""


def tick(db, now: float) -> None:
    """Follow the directory for everyone who is signed in: a removed or disabled person is out within minutes."""
    c = load(db)
    if not c or not c.get("enabled") or now < db.setting("ldap_next", 0):
        return
    db.set_setting("ldap_next", now + CHECK_EVERY)
    people = db.q("SELECT id,name,role,ext FROM users WHERE source='ldap' AND id IN (SELECT user FROM sessions)")
    if not people:
        return
    try:
        with lookup(db, c) as conn:
            for u in people:
                who = find(conn, c, u["name"])
                role = role_of(conn, c, who) if who and who["id"] == u["ext"] and not who["disabled"] else None
                if role == u["role"]:
                    continue
                if role:
                    db.x("UPDATE users SET role=? WHERE id=?", role, u["id"])
                    db.audit(u["name"], "directory", "role changed", f"{u['role']} to {role}")
                else:
                    db.x("DELETE FROM sessions WHERE user=?", u["id"])
                    db.audit(u["name"], "directory", "signed out", "no longer allowed by the directory")
    except (DirectoryError, OSError, ValueError) as e:
        print(f"The directory was not checked: {e}", flush=True)


def is_on(db) -> bool:
    return bool((load(db) or {}).get("enabled"))
