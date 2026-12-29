"""Things that watch over the backups: warning signs, reports, approvals, syslog and self-checks."""

from __future__ import annotations

import io
import json
import os
import re
import secrets
import socket
import sqlite3
import statistics
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import __version__, alerts, directory, guestfs, instant, update
from .policy import named, takes
from .repository import Repository, _kek, _write_atomic

# Extensions and note names seen in many ransomware families. A hit is a prompt to look, not proof.
BAD_NAMES = re.compile(
    r"\.(locked|encrypted|crypt|crypted|enc|lockbit|akira|blackcat|royal|medusa|play|ryk|conti|wncry|clop|hive|babuk)$"
    r"|(how[_ -]?to[_ -]?(decrypt|recover|restore)|readme[_ -]?(to[_ -]?)?(decrypt|restore)|restore[_ -]?my[_ -]?files"
    r"|recover[_ -]?your[_ -]?files|decrypt[_ -]?instructions).*\.(txt|html?|hta)$",
    re.I,
)


def inspect(engine, rid: int, point: dict) -> str:
    """Compare a new restore point with its history. Mass encryption shows up as a flood of new,
    incompressible data; mass deletion as a sudden loss of files."""
    prev = [p for p in engine.points(rid) if p["vm_key"] == point["vm_key"] and p["kind"] == point["kind"]
            and p["id"] != point["id"] and p.get("incremental")][:14]  # fmt: skip
    if point["kind"] == "files":
        repo = engine.repo(rid)
        bad = [e["p"] for e in repo.iter_files(point) if e["k"] == "f" and BAD_NAMES.search(e["p"])]
        if len(bad) >= 3:
            return f"possible ransomware: {len(bad)} files have suspicious names, such as {bad[0]}"
        last = prev[0] if prev else None
        if last and last.get("files", 0) > 50 and point["files"] < last["files"] * 0.5:
            return f"half the files are gone since the last backup ({last['files']} then, {point['files']} now)"
        return ""
    if not point.get("incremental") or len(prev) < 5:
        return ""
    usual = statistics.median(p.get("stored", 0) for p in prev)
    if point["stored"] > max(2 << 30, usual * 10):
        return (f"unusual change: {point['stored'] / 1e9:.1f} GB of new data, when {usual / 1e9:.2f} GB is normal. "
                "Check this VM for ransomware. Older restore points are being kept.")  # fmt: skip
    return ""


# ---------------------------------------------------------------------- syslog


def syslog(db, text: str, severity: int = 6) -> None:
    cfg = db.setting("syslog", {})
    if not cfg.get("host"):
        return
    try:
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        clean = "".join(c if c.isprintable() else "?" for c in text)[:1800]
        line = f"<{13 * 8 + severity}>1 {when} {socket.gethostname()} vmbackup - - - {clean}".encode()
        addr = (cfg["host"], int(cfg.get("port", 514)))
        if cfg.get("proto") == "tcp":
            with socket.create_connection(addr, timeout=3) as s:
                s.sendall(f"{len(line)} ".encode() + line)
        else:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.sendto(line, addr)
    except OSError as e:
        print(f"Syslog forwarding failed: {e}", flush=True)


# ---------------------------------------------------------------------- the server's own settings


def save_settings(engine, rid: int) -> None:
    """Keep an encrypted copy of this server's settings beside the backups, under the repository passphrase.

    Stored passwords are re-encrypted for the copy, so a new server can use them without the old key.
    """
    repo: Repository = engine.repo(rid)
    if not repo.protected:
        return  # the copy holds the vCenter and guest passwords, and only a passphrase would keep them secret
    db = engine.db
    row = db.one("SELECT path,passphrase FROM repos WHERE id=?", rid)
    passphrase = db.unseal(row["passphrase"], f"repo:{row['path']}")
    mem = sqlite3.connect(":memory:")
    with db.lock:
        db.c.backup(mem)
    for t in ("sessions", "throttle", "inflight", "runlog", "runs", "load"):
        mem.execute(f"DELETE FROM {t}")  # noqa: S608 # nosec B608 - fixed names
    out = io.StringIO()
    mem.commit()
    for ln in mem.iterdump():
        out.write(ln + "\n")
    mem.close()
    stored = {
        "vcenters": {r["id"]: db.unseal(r["password"], f"vcenter:{r['host']}") for r in db.q("SELECT * FROM vcenters")},
        "repos": {r["id"]: db.unseal(r["passphrase"], f"repo:{r['path']}") for r in db.q("SELECT * FROM repos")},
        "creds": {r["id"]: db.unseal(r["password"], f"cred:{r['id']}") for r in db.q("SELECT * FROM creds")},
        "totp": {r["id"]: db.unseal(r["totp"], f"totp:{r['id']}") for r in db.q("SELECT * FROM users") if r["totp"]},
        "alerts": alerts.export_secrets(db),
        "ldap": db.unseal(bytes.fromhex(ldap["sealed"]), "ldap") if (ldap := db.setting("ldap")) else None,
    }
    body = json.dumps({"version": __version__, "sql": out.getvalue(), "secrets": stored}).encode()
    kdf = {"t": 3, "m": 262144, "p": 4, "salt": secrets.token_hex(16)}
    nonce = secrets.token_bytes(12)
    blob = AESGCM(_kek(passphrase, kdf)).encrypt(nonce, body, b"vmbackup settings")
    _write_atomic(repo.path / "settings" / f"{time.strftime('%Y%m%d')}.json",
                  json.dumps({"kdf": kdf, "nonce": nonce.hex(), "data": blob.hex()}).encode())  # fmt: skip
    for old in sorted((repo.path / "settings").glob("2*.json"))[:-14]:
        old.unlink()


def load_settings(path, passphrase: str, db) -> None:
    """Restore a settings copy into an empty database."""
    d = json.loads(path.read_text())
    body = json.loads(AESGCM(_kek(passphrase, d["kdf"])).decrypt(
        bytes.fromhex(d["nonce"]), bytes.fromhex(d["data"]), b"vmbackup settings"))  # fmt: skip
    if db.one("SELECT 1 FROM users"):
        raise ValueError("This server is already set up. Settings can only be restored to a new one.")
    src = sqlite3.connect(":memory:")
    src.executescript(body["sql"])
    with db.lock:
        src.backup(db.c)
        db.upgrade()
    src.close()
    s = body["secrets"]
    for r in db.q("SELECT id,host FROM vcenters"):
        sealed = db.seal(s["vcenters"][str(r["id"])], f"vcenter:{r['host']}")
        db.x("UPDATE vcenters SET password=? WHERE id=?", sealed, r["id"])
    for r in db.q("SELECT id,path FROM repos"):
        sealed = db.seal(s["repos"][str(r["id"])], f"repo:{r['path']}")
        db.x("UPDATE repos SET passphrase=? WHERE id=?", sealed, r["id"])
    for r in db.q("SELECT id FROM creds"):
        db.x("UPDATE creds SET password=? WHERE id=?", db.seal(s["creds"][str(r["id"])], f"cred:{r['id']}"), r["id"])
    for r in db.q("SELECT id FROM users WHERE totp IS NOT NULL"):
        db.x("UPDATE users SET totp=? WHERE id=?", db.seal(s["totp"][str(r["id"])], f"totp:{r['id']}"), r["id"])
    alerts.import_secrets(db, s.get("alerts", {}))
    if s.get("ldap") and (ldap := db.setting("ldap")):
        db.set_setting("ldap", {**ldap, "sealed": db.seal(s["ldap"], "ldap").hex()})
    if old := db.setting("notify"):  # a copy made by version 1.1 or older
        old.pop("smtp_password", None)
        db.set_setting("notify", old)
    for r in db.q("SELECT k FROM settings WHERE k LIKE 'offsite:%'"):
        db.set_setting(r["k"], {**db.setting(r["k"]), "enabled": False})
    db.x("DELETE FROM settings WHERE k LIKE 'offsite_state:%'")
    # The audit chain is keyed to the old server, so start a new one.
    db.x("DELETE FROM audit")
    db.set_setting("audit_head", 0)


# ---------------------------------------------------------------------- reports


def same_uuid(a: str, b: str) -> bool:
    """Compare SMBIOS UUIDs. Linux may show the first three groups byte-swapped."""
    a, b = (x.replace("-", "").lower() for x in (a, b or ""))
    return a == b or a == b[6:8] + b[4:6] + b[2:4] + b[:2] + b[10:12] + b[8:10] + b[14:16] + b[12:14] + b[16:]


def coverage(engine) -> list[dict]:
    """Every VM in every vCenter, with its newest restore point and whether a job covers it."""
    newest: dict[str, dict] = {}
    away = False
    for r in engine.db.q("SELECT id FROM repos"):
        key, mine = f"newest:{r['id']}", {}
        try:
            for p in engine.points(r["id"]):
                if p["created"] > mine.get(p["vm_key"], {"created": 0})["created"]:
                    mine[p["vm_key"]] = {k: p.get(k) for k in ("created", "consistency", "kind", "seconds")}
            if mine != engine.db.setting(key, {}):
                engine.db.set_setting(key, mine)
        except Exception as e:  # noqa: BLE001 - the backups are still there while their NAS is off, so go by what was seen last
            print(f"Coverage: {e}", flush=True)
            mine, away = engine.db.setting(key, {}), True
        for k, p in mine.items():
            if p["created"] > newest.get(k, {"created": 0})["created"]:
                newest[k] = p
    rows = engine.db.q("SELECT id,name,spec FROM jobs WHERE enabled=1")
    jobs = [{**json.loads(j["spec"]), "id": j["id"], "name": j["name"]} for j in rows]
    from . import goals  # it needs this module too

    aims, now = goals.load(engine.db), time.time()
    never = set(engine.db.setting("exclusions", []))
    standby = {r.get("uuid") for r in instant.replicas(engine)}
    temporary = {s["vm"] for s in instant.live.values()}
    out = []
    for vc in engine.db.q("SELECT id,name,proxy_uuid FROM vcenters"):
        mine = [j for j in jobs if j["vcenter"] == vc["id"]]
        try:
            tags = engine.vcenter(vc["id"]).tagged() if any(j.get("select") == "tag" for j in mine) else {}
        except Exception:  # noqa: BLE001
            tags = {}
        for v in engine.vcenter(vc["id"]).list_vms():
            if v.template:
                continue
            its = [j for j in mine if takes(j, v.instance_uuid, v.name, v.moref in tags.get(j.get("tag", ""), []))]
            p = newest.get(v.instance_uuid)
            aim = goals.for_vm(aims, its)
            seconds = p.get("seconds") or 0 if p else 0
            own = same_uuid(v.uuid, vc["proxy_uuid"])
            words = [j for j in mine if named(v.name, j.get("skip_words", [])) and (
                j.get("select") == "all" or (j.get("select") == "tag" and v.moref in tags.get(j.get("tag", ""), [])))]  # fmt: skip
            by = [j for j in mine if j in words or (j.get("select") == "all" and v.instance_uuid in j.get("vms", []))]
            how = " by a word in its name" if by and by == words else ""
            kind, skip = (
                ("self", "This backup server, which cannot back itself up") if own else
                ("replica", "A replica that this server keeps ready") if v.instance_uuid in standby else
                ("temporary", "Runs from a backup right now") if v.moref in temporary else
                ("never", "Set to never be backed up, under Settings, General") if v.instance_uuid in never else
                ("job", f"Left out in the job {' and '.join(j['name'] for j in by)}{how}") if by and not its else ("", ""))  # fmt: skip
            out.append({
                "vcenter": vc["id"], "vcenter_name": vc["name"], "moref": v.moref, "name": v.name, "path": v.path,
                "key": v.instance_uuid, "uuid": v.uuid, "power": v.power, "guest": v.guest, "tools": v.tools,
                "size": v.size, "disks": v.disks, "excluded": bool(skip), "why": skip, "skip": kind,
                "skip_job": by[0]["id"] if by else None, "away": away, "covered": bool(its),
                "last": p["created"] if p else None, "consistency": p.get("consistency") if p else None,
                "kind": p["kind"] if p else None, "seconds": seconds, "jobs": [j["id"] for j in its], **aim,
                "late": goals.late(p["created"] if p else None, aim["rpo_hours"] if aims["set"] else None, seconds, now),
            })  # fmt: skip
    return out


def self_check(engine) -> list[dict]:
    """Compare this server's setup with good practice."""
    db = engine.db
    out = []

    def rule(name: str, ok: bool, advice: str, where: str = "") -> None:
        """``where`` is the page or the Settings tab of the console that puts it right."""
        out.append({"name": name, "ok": bool(ok), "advice": "" if ok else advice, "open": where})

    users = db.q("SELECT role,mfa,disabled,name FROM users WHERE disabled=0")
    rule("Every account uses two-factor sign-in", all(u["mfa"] for u in users), "Each user can turn it on under Account.", "account")
    if directory.is_on(db):
        safe = any(u["role"] == "admin" and u["source"] == "local" and u["mfa"] for u in db.q("SELECT * FROM users WHERE disabled=0"))
        rule("A local administrator with two-factor sign-in exists", safe,
             "It is your way in when the directory is down or taken over.", "users")  # fmt: skip
    rule("No more than three administrators", sum(u["role"] == "admin" for u in users) <= 3, "Give others smaller roles.", "users")
    rule("A second person must approve deletions", db.setting("four_eyes", False),
         "Turn on approvals in Settings once two administrators exist.", "general")  # fmt: skip
    open_ = [r["name"] for r in db.q("SELECT * FROM repos") if not db.unseal(r["passphrase"], f"repo:{r['path']}")]
    rule("Every repository has a passphrase", not open_,
         f"Anyone who can read the storage can read these backups: {', '.join(open_)}. Only a new repository can have one.")  # fmt: skip
    bare = [r["name"] for r in db.q("SELECT id,name FROM repos") if db.setting(f"nas:{r['id']}")]
    rule("Backups are encrypted before they reach the storage", not bare,
         f"Left to the NAS for {', '.join(bare)}. Use an encrypted dataset, or change it under Repositories.", "repos")  # fmt: skip
    vcs = db.q("SELECT name,fingerprint,user FROM vcenters")
    builtin = any(v["user"].lower().startswith("administrator@") for v in vcs)
    rule("vCenter does not use a built-in administrator", not builtin,
         "Create a least-privilege account under Settings, vCenter, How to make the account.", "vcenter")  # fmt: skip
    jobs = [json.loads(j["spec"]) for j in db.q("SELECT spec FROM jobs WHERE enabled=1")]
    rule("Backups are immutable for at least 7 days", jobs and all(int(j.get("immutable_days", 0)) >= 7 for j in jobs),
         "Set an immutability period on each job, and take storage snapshots of the repository share.", "jobs")  # fmt: skip
    off = any((db.setting(r["k"]) or {}).get("enabled") for r in db.q("SELECT k FROM settings WHERE k LIKE 'offsite:%'"))
    rule("A second copy exists elsewhere", off or (jobs and all(j.get("copy_repo") for j in jobs)),
         "Turn on the offsite NAS copy for each repository.", "repos")  # fmt: skip
    rule("Restores have been tested in the last 90 days",
         db.one("SELECT 1 FROM runs WHERE kind IN ('restore','files','boot test') AND status='success' AND started>?",
                time.time() - 90 * 86400) or any(j.get("boot_test") for j in jobs),
         "Restore something small, or turn on boot tests.", "live")  # fmt: skip
    on, seen = [c for c in alerts.load(db) if c["enabled"]], db.setting("alerts_state", {})
    rule("Failures are reported", on, "Send alerts to a chat, a phone or by email.", "alerts")
    if on:
        lost = [c["name"] for c in on if seen.get(c["id"], {}).get("error")]
        rule("Alerts arrive", not lost, f"The last message did not reach {', '.join(lost)}. Send a test to see why.", "alerts")
    rule("RPO and RTO are chosen", db.setting("goals"), "Say how much work may be lost and how soon a VM must be back.", "goals")
    rule("Audit entries leave this server", (db.setting("syslog") or {}).get("host"), "Forward to a syslog server.", "general")
    up = update.state()
    rule("This server runs the newest version", not up["available"], "Install the new version under Settings, Updates.", "updates")
    rule("New versions are looked for every day", up["ready"] and not up["problem"] and time.time() - (up["checked"] or 0) < 3 * 86400,
         "Finish setting up updates under Settings, Updates.", "updates")  # fmt: skip
    cpus, memory = os.cpu_count() or 0, os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    rule("This server has 4 CPUs and 8 GB of memory", cpus >= 4 and memory > 7,
         f"It has {cpus} CPUs and {memory:.0f} GB. Backups work, but more makes them faster. Shut this VM down to change it in vCenter.")
    rule("Files in backups open quickly", guestfs.fast(),
         "Shut this VM down. In vCenter choose Edit Settings, CPU, and tick Expose hardware assisted virtualization to the guest OS.")
    rule("The audit log is intact", db.verify_audit()["ok"], "Entries were changed or removed. Investigate.", "audit")
    return out
