"""Makes the backup account in vCenter, gives it its role, and gives it new passwords before the old ones expire.

Users of vCenter's own directory cannot be made through the vSphere API that pyVmomi speaks. vCenter has a second one for
that: ask its token service for a token with a name and a password, then show that token to the directory service. Both are
plain SOAP, and only the few calls that are needed here are written out.

The administrator's password is used for that and nothing else. It is never stored and never logged.
"""

from __future__ import annotations

import http.client
import re
import secrets
import ssl
import threading
import time
import uuid as uuids
import xml.etree.ElementTree as ET  # nosec B405
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape  # nosec B406

from pyVmomi import vim, vmodl

from . import alerts, letter, vcenter_role
from .vsphere import LoginRejected, PinMismatch, PinnedContext, VCenter, VSphereError, msg

ACCOUNT = "svc-vmbackup"
ROLE_NAME = "VM Backup"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
TRUST = "http://docs.oasis-open.org/ws-sx/ws-trust/200512"
LIFE = 90  # days, VMware's default for how long a password lasts
DAY = 86400


STATES = {
    "expired": "The password of {} has expired",
    "locked": "vCenter has locked {} after too many wrong passwords. That ends by itself after some minutes",
    "disabled": "{} is disabled in vCenter",
}


class AccountError(VSphereError):
    pass


class Refused(AccountError):
    """vCenter answered with a fault. Its name is in kind."""

    def __init__(self, kind: str, text: str):
        super().__init__(text or kind)
        self.kind = kind


# ---------------------------------------------------------------------- the directory service


def read(body: bytes) -> ET.Element:
    """An answer of the vCenter whose certificate the administrator trusts. Entities, the usual way to abuse a parser, are refused."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise AccountError("vCenter sent an answer that is not allowed")
    try:
        return ET.fromstring(body)  # noqa: S314 # nosec B314
    except ET.ParseError as e:
        raise AccountError("vCenter's sign-on service sent an answer that cannot be read") from e


def tag(e: ET.Element) -> str:
    return e.tag.rpartition("}")[2]


def child(e: ET.Element | None, *path: str) -> ET.Element | None:
    for name in path:
        e = next((c for c in e if tag(c) == name), None) if e is not None else None
    return e


def words(e: ET.Element | None, *path: str) -> str:
    x = child(e, *path)
    return (x.text or "").strip() if x is not None else ""


class Directory:
    """vCenter's own directory (vsphere.local, or whatever it was named), signed in as one person."""

    def __init__(self, host: str, port: int, fingerprint: str, sts: str, admin: str, user: str, password: str,
                 cookie: str = "", clock: datetime | None = None):  # fmt: skip
        self.sts, self.path, self.user, self._password = sts, admin, user, password
        self.domain = admin.rstrip("/").rpartition("/")[2] if admin.count("/") > 2 else "vsphere.local"
        ctx = PinnedContext({fingerprint}) if fingerprint else ssl.create_default_context()
        self._http = http.client.HTTPSConnection(host, port, timeout=60, context=ctx)
        self._jar = dict([cookie.split(";")[0].strip().split("=", 1)]) if "=" in cookie else {}
        # The token service refuses messages that seem old or from the future, so go by vCenter's clock and not ours.
        self._ahead = clock - datetime.now(UTC) if clock else timedelta()
        self._services: ET.Element | None = None

    def __enter__(self) -> Directory:
        try:
            token = self._token()
            self._services = self._call("SsoAdminServiceInstance", "SsoAdminServiceInstance", "SsoAdminServiceInstance")
            self._on("sessionManager", "Login", security=token)
        except BaseException:
            self._http.close()
            raise
        return self

    def __exit__(self, *_) -> None:
        try:
            self._on("sessionManager", "Logout")
        except (AccountError, OSError, http.client.HTTPException):
            pass  # the session ends by itself
        self._http.close()

    def _post(self, path: str, action: str, body: str, security: str = "") -> bytes:
        stamp = self._now()
        head = (f'<S:Header><wsse:Security xmlns:wsse="{WSSE}" xmlns:wsu="{WSU}"><wsu:Timestamp wsu:Id="_{uuids.uuid4()}">{stamp}'
                f"</wsu:Timestamp>{security}</wsse:Security></S:Header>") if security else ""  # fmt: skip
        text = (f'<?xml version="1.0" encoding="UTF-8"?><S:Envelope xmlns:S="http://schemas.xmlsoap.org/soap/envelope/">{head}'
                f"<S:Body>{body}</S:Body></S:Envelope>")  # fmt: skip
        headers = {"Content-Type": 'text/xml; charset="UTF-8"', "SOAPAction": action}
        if self._jar:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._jar.items())
        try:
            self._http.request("POST", path, text.encode(), headers)
            r = self._http.getresponse()
            answer = r.read(4 << 20)
        except PinMismatch as e:
            raise AccountError(str(e)) from e
        except ssl.SSLError as e:
            raise AccountError(f"vCenter certificate is not trusted: {e}. Pin its fingerprint instead.") from e
        except (OSError, http.client.HTTPException) as e:
            raise AccountError(f"vCenter's sign-on service did not answer: {msg(e)}") from e
        for c in r.headers.get_all("Set-Cookie") or []:
            name, _, value = c.split(";")[0].partition("=")
            self._jar[name.strip()] = value.strip()
        if r.status == 200:
            return answer
        if r.status != 500:
            raise AccountError(f"vCenter's sign-on service answered with error {r.status}")
        fault = child(read(answer), "Body", "Fault")
        detail = child(fault, "detail")
        kind = tag(detail[0]) if detail is not None and len(detail) else words(fault, "faultcode").rpartition(":")[2]
        raise Refused(kind, words(fault, "faultstring"))

    def _now(self) -> str:
        now = datetime.now(UTC) + self._ahead
        times = {"Created": now, "Expires": now + timedelta(minutes=5)}
        return "".join(f"<wsu:{k}>{t:%Y-%m-%dT%H:%M:%S}.000Z</wsu:{k}>" for k, t in times.items())

    def _token(self) -> str:
        body = (f'<RequestSecurityToken xmlns="{TRUST}" xmlns:wsu="{WSU}"><TokenType>urn:oasis:names:tc:SAML:2.0:assertion</TokenType>'
                f"<RequestType>{TRUST}/Issue</RequestType><Lifetime>{self._now()}</Lifetime>"
                f'<Renewing Allow="false" OK="false"/><Delegatable>false</Delegatable><KeyType>{TRUST}/Bearer</KeyType>'
                "<SignatureAlgorithm>http://www.w3.org/2001/04/xmldsig-more#rsa-sha256</SignatureAlgorithm>"
                "</RequestSecurityToken>")  # fmt: skip
        who = (f"<wsse:UsernameToken><wsse:Username>{escape(self.user)}</wsse:Username>"
               f"<wsse:Password>{escape(self._password)}</wsse:Password></wsse:UsernameToken>")  # fmt: skip
        try:
            answer = self._post(self.sts, f'"{TRUST}/RST/Issue"', body, who)
        except Refused as e:
            for sign, why in STATES.items():
                if sign in str(e).lower() and "message" not in e.kind.lower():
                    raise LoginRejected(why.format(self.user)) from e
            if "authentic" in f"{e.kind} {e}".lower() or "credential" in str(e).lower():
                raise LoginRejected("vCenter rejected the user name or password") from e
            raise AccountError(f"vCenter gave no token to {self.user}: {e}") from e
        # The token is signed, so it is passed on exactly as it came.
        m = re.search(rb"<((?:[\w.-]+:)?)Assertion[\s>].*</\1Assertion>", answer, re.S)
        if not m:
            raise AccountError("vCenter's token service sent no token")
        return m[0].decode()

    def _call(self, kind: str, value: str, method: str, body: str = "", security: str = "") -> ET.Element | None:
        """One method of the directory service. Returns its result, or None if it has none."""
        body = f'<{method} xmlns="urn:sso"><_this type="{escape(kind)}">{escape(value)}</_this>{body}</{method}>'
        out = self._post(self.path, "urn:sso/version2", body, security)
        return child(read(out), "Body", f"{method}Response", "returnval")

    def _on(self, service: str, method: str, body: str = "", security: str = "") -> ET.Element | None:
        ref = child(self._services, service)
        if ref is None:
            raise AccountError(f"This vCenter has no {service}")
        kind = next((v for k, v in ref.attrib.items() if k.rpartition("}")[2] == "type"), "").rpartition(":")[2]
        return self._call(kind, ref.text or "", method, body, security)

    def has(self, name: str) -> bool:
        who = f"<userId><name>{escape(name)}</name><domain>{escape(self.domain)}</domain></userId>"
        return self._on("principalDiscoveryService", "FindPersonUser", who) is not None

    def add(self, name: str, password: str) -> None:
        about = "<description>Signs in for backups. Made by the backup server.</description>"
        about = f"<userDetails>{about}<firstName>VM</firstName><lastName>Backup</lastName></userDetails>"
        body = f"<userName>{escape(name)}</userName>{about}<password>{escape(password)}</password>"
        self._on("principalManagementService", "CreateLocalPersonUser", body)

    def set_password(self, name: str, password: str) -> None:
        self._on("principalManagementService", "ResetLocalPersonUserPassword",
                 f"<userName>{escape(name)}</userName><newPassword>{escape(password)}</newPassword>")  # fmt: skip

    def set_own_password(self, password: str) -> None:
        self._on("principalManagementService", "ResetSelfLocalPersonUserPassword", f"<newPassword>{escape(password)}</newPassword>")

    def policy(self) -> dict:
        """What a password has to look like, and how many days it lasts. 0 is for ever, None is unknown."""
        p = {"days": None, "min": 8, "max": 20, "upper": 1, "lower": 1, "digit": 1, "special": 1}
        try:
            r = self._on("passwordPolicyService", "GetLocalPasswordPolicy")
        except Refused:
            return p  # not every account may read it
        if r is None:
            return p
        f = child(r, "passwordFormat")

        def num(*path: str) -> int:
            t = words(f, *path)
            return int(t) if t.isdigit() else 0

        size, letters = "lengthRestriction", "alphabeticRestriction"
        p.update(min=num(size, "minLength"), max=num(size, "maxLength") or 20, upper=num(letters, "minUppercaseCount"))
        p.update(lower=num(letters, "minLowercaseCount"), digit=num("minNumericCount"), special=num("minSpecialCharCount"))
        return {**p, "days": int(words(r, "passwordLifetimeDays") or 0)}


def make_password(p: dict) -> str:
    """As long as is allowed (up to 40), with what the policy asks for and nothing twice in a row."""
    sets = {"upper": "ABCDEFGHJKLMNPQRSTUVWXYZ", "lower": "abcdefghijkmnopqrstuvwxyz", "digit": "23456789", "special": "!#%+-=@_"}
    size = min(max(p["min"], 40), p["max"])
    rnd = secrets.SystemRandom()
    while True:
        chars = [rnd.choice(s) for k, s in sets.items() for _ in range(max(p[k], 1))]
        chars += [rnd.choice("".join(sets.values())) for _ in range(size - len(chars))]
        rnd.shuffle(chars)
        if all(a != b for a, b in zip(chars, chars[1:], strict=False)):
            return "".join(chars)


# ---------------------------------------------------------------------- making the account


def directory(vc: VCenter, password: str) -> Directory:
    """The directory of the vCenter that this is signed in to, as the same person."""
    c, home = vc.si.content, vc.user.partition("@")[2] or "vsphere.local"
    paths = {"config.vpxd.sso.sts.uri": f"/sts/STSService/{home}", "config.vpxd.sso.admin.uri": f"/sso-adminserver/sdk/{home}"}
    for k in paths:
        try:
            paths[k] = urlsplit(str(c.setting.QueryOptions(k)[0].value)).path or paths[k]
        except (vmodl.MethodFault, IndexError, AttributeError):
            pass  # an account with few rights may not read the settings. The usual paths are right nearly always
    clock = vc.si.CurrentTime()
    return Directory(vc.host, vc.port, vc.fingerprint, *paths.values(), vc.user, password, vc.si._stub.cookie or "",
                     clock if clock.tzinfo else clock.replace(tzinfo=UTC))  # fmt: skip


def principal(user: str) -> str:
    """The way that permissions name somebody: DOMAIN\\name"""
    name, at, domain = user.rpartition("@")
    return f"{domain.upper()}\\{name}" if at else user


def bare(user: str) -> str:
    return user.strip().partition("@")[0].rpartition("\\")[2].lower()


def grant(vc: VCenter, user: str) -> None:
    """Make or complete the role, and give it to the account on everything."""
    am, root = vc.si.content.authorizationManager, vc.si.content.rootFolder
    known = {p.privId for p in am.privilegeList or []}
    want = [p for _, _, group in vcenter_role.ROLE for p in group if not known or p in known]
    role = next((r for r in am.roleList if r.name == ROLE_NAME), None)
    if role is None:
        rid = am.AddAuthorizationRole(ROLE_NAME, want)
    else:
        rid = role.roleId
        if set(want) - set(role.privilege):
            # vCenter puts the System ones in every role by itself.
            am.UpdateAuthorizationRole(rid, ROLE_NAME, sorted({p for p in role.privilege if not p.startswith("System.")} | set(want)))
    p = vim.AuthorizationManager.Permission(principal=principal(user), group=False, roleId=rid, propagate=True)
    for again in range(6):
        try:
            return am.SetEntityPermissions(root, [p])
        except vim.fault.UserNotFound as e:
            if again == 5:
                raise AccountError(f"vCenter does not know the account {user}") from e
            time.sleep(2)  # a new account takes a moment to be known everywhere


def setup(factory, *, host: str, port: int, fingerprint: str, proxy_uuid: str, admin: str, admin_password: str,
          account: str = ACCOUNT, mode: str = "make") -> dict:  # fmt: skip
    """Make the backup account as a vCenter administrator. Safe to do again.

    mode: "make" for a new account, "reset" to give one that exists a new password, "keep" to only see to its permissions.
    Nothing is changed when the answer has exists=True: the caller has to ask first.
    """
    vc = factory(host, admin, admin_password, fingerprint, port)
    try:
        try:
            lack = vc.missing_privileges(["Authorization.ModifyRoles", "Authorization.ModifyPermissions"])
        except LoginRejected as e:
            raise LoginRejected(f"vCenter rejected the password of {admin}") from e
        if lack:
            raise AccountError(f"{admin} is not allowed to make roles and permissions. Use administrator@vsphere.local.")
        if not vc.find_vm_by_uuid(proxy_uuid):
            raise AccountError("This vCenter has no VM with that UUID. Enter the UUID of the backup server's own VM.")
        name, _, domain = account.strip().partition("@")
        if bare(account) in ("administrator", bare(admin)):
            raise AccountError("Choose another name for the backup account. It must not be an administrator's own account.")
        if mode == "keep":
            grant(vc, account)
            return {"exists": False, "user": account, "password": None, "days": None}
        with directory(vc, admin_password) as d:
            if domain and domain.lower() != d.domain.lower():
                raise AccountError(f"Accounts can only be made in vCenter's own domain, {d.domain}. Leave out @{domain}.")
            user = f"{name}@{d.domain}"
            try:
                there = d.has(name)
                if there and mode != "reset":
                    return {"exists": True, "user": user, "password": None, "days": None}
                rules = d.policy()
                pw = make_password(rules)
                (d.set_password if there else d.add)(name, pw)
            except Refused as e:
                if "permission" in e.kind.lower() or "auth" in e.kind.lower():
                    raise AccountError(f"{admin} is not allowed to make users. Use administrator@vsphere.local.") from e
                raise AccountError(f"vCenter did not make the account: {e}") from e
        grant(vc, user)
        return {"exists": False, "user": user, "password": pw, "days": rules["days"]}
    except vim.fault.NoPermission as e:
        raise AccountError(f"{admin} is not allowed to do this. Use administrator@vsphere.local.") from e
    except (vmodl.MethodFault, OSError) as e:
        raise AccountError(f"vCenter did not finish setting up the account: {msg(e)}") from e
    finally:
        vc.close()


def why_not(host: str, port: int, fingerprint: str, user: str, password: str) -> str:
    """vCenter only says that a sign-in was wrong. Its token service also knows whether the account is locked or expired."""
    home = user.partition("@")[2]
    if not home:
        return "The user name needs its domain, such as svc-vmbackup@vsphere.local." if "\\" not in user else ""
    d = Directory(host, port, fingerprint, f"/sts/STSService/{home}", f"/sso-adminserver/sdk/{home}", user, password)
    try:
        d._token()
    except LoginRejected as e:
        if "rejected" not in str(e):
            return f"{e}. A vCenter administrator can give it a new password."
    except AccountError:
        pass  # a person of another domain, or a clock that is wrong. The first message stands
    finally:
        d._http.close()
    return "Check for a typing mistake, and that the user is in vCenter. This is not about its permissions."


# ---------------------------------------------------------------------- keeping it


def own_uuid() -> str:
    for p in ("/etc/vmbackup/proxy-uuid", "/sys/class/dmi/id/product_uuid"):
        try:
            return Path(p).read_text().strip()
        except OSError:
            continue
    return ""


def store(db, factory, *, name: str, host: str, port: int, user: str, password: str, fingerprint: str, proxy_uuid: str,
          vid: int | None = None, fresh: bool = False) -> int:  # fmt: skip
    """Sign in once to be sure, then save the vCenter. fresh: the account or its password was made a second ago."""
    for tries in (2, 1, 0) if fresh else (0,):
        vc = factory(host, user, password, fingerprint, port)
        try:
            vc.about()
            if not vc.find_vm_by_uuid(proxy_uuid):
                raise AccountError("This vCenter has no VM with that UUID. Enter the UUID of the backup server's own VM.")
            break
        except VSphereError:
            if not tries:
                raise
            time.sleep(2)  # it may not work everywhere yet
        finally:
            vc.close()
    row = (name, host, port, user, db.seal(password, f"vcenter:{host}"), fingerprint, proxy_uuid)
    if vid:
        db.x("UPDATE vcenters SET name=?,host=?,port=?,user=?,password=?,fingerprint=?,proxy_uuid=? WHERE id=?", *row, vid)
        return vid
    return db.x("INSERT INTO vcenters(name,host,port,user,password,fingerprint,proxy_uuid) VALUES(?,?,?,?,?,?,?)", *row)


def key(vid: int) -> str:
    return f"vcenter_account:{vid}"


def manage(db, vid: int, days: int | None) -> None:
    """From now on this server gives the account a new password in time."""
    db.set_setting(key(vid), {"changed": time.time(), "days": LIFE if days is None else days})


def leave(db, vid: int) -> None:
    db.x("DELETE FROM settings WHERE k=?", key(vid))


def due(s: dict) -> float | None:
    """When the next password comes. Halfway, so that there are weeks left to find out why if it does not work."""
    return s["changed"] + s["days"] * DAY / 2 if s["days"] else None


def renew(engine, vid: int, now: float) -> None:
    """Give the account a new password. It is written down before vCenter hears of it, so that it cannot get lost halfway."""
    db, s = engine.db, engine.db.setting(key(vid))
    v = db.one("SELECT * FROM vcenters WHERE id=?", vid)
    seal, was = f"vcenter-next:{v['host']}", db.unseal(v["password"], f"vcenter:{v['host']}")

    def done(pw: str, days: int | None) -> None:
        sealed = db.seal(pw, f"vcenter:{v['host']}")
        db.x("UPDATE vcenters SET password=? WHERE id=? AND password=?", sealed, vid, v["password"])
        manage(db, vid, s["days"] if days is None else days)
        engine.vcenter(vid)  # whoever uses it now hears of it
        db.audit("(this server)", "local", "vCenter password renewed", f"{v['user']} on {v['host']}")

    if s.get("pending"):  # it was cut short, and only vCenter knows which one counts
        try:
            pw = db.unseal(bytes.fromhex(s["pending"]), seal)
        except Exception:  # noqa: BLE001 - sealed by another server, before these settings were restored here
            pw = None
        if pw:
            vc = engine.vcenter_factory(v["host"], v["user"], pw, v["fingerprint"], v["port"])
            try:
                vc.about()
                return done(pw, None)
            except LoginRejected:
                pass
            finally:
                vc.close()
        s.pop("pending")
        db.set_setting(key(vid), s)
    vc = engine.vcenter_factory(v["host"], v["user"], was, v["fingerprint"], v["port"])
    try:
        with directory(vc, was) as d:
            rules = d.policy()
            pw = make_password(rules)
            db.set_setting(key(vid), {**s, "pending": db.seal(pw, seal).hex()})
            try:
                d.set_own_password(pw)
            except Refused as e:  # a clear no, so the old one still counts
                db.set_setting(key(vid), s)
                raise AccountError(f"vCenter did not take a new password: {e}") from e
    finally:
        vc.close()
    done(pw, rules["days"])


_busy = threading.Lock()


def tick(engine, now: float) -> None:
    db = engine.db
    todo = [r["id"] for r in db.q("SELECT id FROM vcenters") if (s := db.setting(key(r["id"]))) and now >= s.get("next", 0)
            and (s.get("pending") or (due(s) or now + 1) <= now)]  # fmt: skip
    if todo and _busy.acquire(blocking=False):
        threading.Thread(target=_renew_all, args=(engine, todo, now), daemon=True, name="vCenter passwords").start()


def _renew_all(engine, todo: list[int], now: float) -> None:
    try:
        for vid in todo:
            try:
                renew(engine, vid, now)
            except Exception as e:  # noqa: BLE001 - one vCenter must not keep the others from getting theirs
                _failed(engine.db, vid, now, msg(e))
    finally:
        _busy.release()


def _failed(db, vid: int, now: float, why: str) -> None:
    s, v = db.setting(key(vid)), db.one("SELECT name,user FROM vcenters WHERE id=?", vid)
    if not s or not v:
        return
    left = (s["changed"] + s["days"] * DAY - now) / DAY
    print(f"The password of {v['user']} in {v['name']} was not renewed. {why}", flush=True)
    level = 3 if left < 3 else 14 if left < 14 else None
    tell = level is not None and s.get("told", 99) > level
    db.set_setting(key(vid), {**s, "error": why, "next": now + (600 if s.get("pending") else DAY), **({"told": level} if tell else {})})
    if tell:
        when = f"in about {max(int(left), 1)} days" if left > 0 else "now"
        m = alerts.message(f"The vCenter password for backups runs out {when}", "warning",
                           [f"The backup server could not give {v['user']} a new password in {v['name']}. {why}",
                            "Backups stop when it runs out. Open Settings > vCenter and choose Set up the account for a new one."],
                           key=f"vmbackup vcenter account {vid}", mail={
                               "verdict": "Backups stop when it runs out.",
                               "tiles": [[str(max(int(left), 0)), "Days left"]],
                               "issues": [{"name": "This server could not set a new password", "why": why, "tone": "warn"}],
                               "steps": ["Open Settings, vCenter.", "Choose Set up the account and sign in as a vCenter administrator.",
                                         "Tick Also give the account a new password."],
                               "facts": [["Account", v["user"]], ["vCenter", v["name"]],
                                         ["Runs out", letter.when(s["changed"] + s["days"] * DAY)]]})  # fmt: skip
        for r in alerts.send(db, m, "warning"):
            if r["error"]:
                print(f"The alert to {r['name']} was not sent. {r['error']}", flush=True)
