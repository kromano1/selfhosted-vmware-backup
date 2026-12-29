"""Works together with a program that switches a NAS off at night, such as nas-power.

It asks whether the NAS is in use. Before it switches the NAS off it says so: copies that can go on later then stop, and nothing
new starts on that NAS. When the NAS is back it says that too, and what was waiting starts.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time

HELPERS = "nas_power"  # the programs that may ask: name, hash of the key, and which storage they switch off
HOLDS = "nas_off"  # until when the storage of each is off
LONGEST = 14 * 3600  # if nobody says that the NAS is back


def of_repo(db, rid: int) -> str:
    share = db.setting(f"share:{rid}")
    return f"host:{share['host'].lower()}" if share else f"repo:{rid}"


def of_copy(at: str, cfg: dict) -> str:
    if cfg.get("kind") == "share":
        return f"host:{cfg['share']['host'].lower()}"
    return f"host:{cfg['host'].lower()}" if cfg.get("kind") == "ssh" else f"copy:{at}"


def places(db) -> list[dict]:
    """All storage that could be switched off, once for each NAS, with what is on it."""
    from . import offsite

    out: dict[str, list[str]] = {}
    for r in db.q("SELECT id,name FROM repos ORDER BY name"):
        out.setdefault(of_repo(db, r["id"]), []).append(r["name"])
        for at in offsite.slots(db, r["id"]):
            cfg = db.setting(f"offsite:{at}") or {}
            if cfg.get("enabled"):
                out.setdefault(of_copy(at, cfg), []).append(f"the copy of {r['name']} on {offsite.machine(cfg)}")
    return [{"id": k, "label": f"{k[5:]}: {', '.join(v)}" if k.startswith("host:") else ", ".join(v)} for k, v in out.items()]


def add(db, name: str, chosen: list[str]) -> tuple[int, str]:
    have, key = db.setting(HELPERS, []), secrets.token_urlsafe(32)
    hid = max((h["id"] for h in have), default=0) + 1
    new = {"id": hid, "name": name, "places": chosen, "hash": hashlib.sha256(key.encode()).hexdigest(), "made": time.time()}
    db.set_setting(HELPERS, [*have, new])
    return hid, key


def remove(db, hid: int) -> None:
    db.set_setting(HELPERS, [h for h in db.setting(HELPERS, []) if h["id"] != hid])
    back(db, hid)


def identify(db, key: str) -> dict | None:
    got = hashlib.sha256(key.encode()).hexdigest()
    return next((h for h in db.setting(HELPERS, []) if secrets.compare_digest(h["hash"], got)), None)


def seen(db, hid: int) -> None:
    """When it last asked, to the minute."""
    have = db.setting(HELPERS, [])
    for h in have:
        if h["id"] == hid and time.time() - h.get("seen", 0) > 60:
            h["seen"] = time.time()
            db.set_setting(HELPERS, have)


def off(db, hid: int) -> None:
    db.set_setting(HOLDS, {**db.setting(HOLDS, {}), str(hid): time.time() + LONGEST})


def back(db, hid: int) -> bool:
    holds = db.setting(HOLDS, {})
    if str(hid) not in holds:
        return False
    db.set_setting(HOLDS, {k: v for k, v in holds.items() if k != str(hid)})
    return True


def is_off(db, *where: str) -> bool:
    """Whether one of these places is switched off now, or is about to be."""
    now, holds = time.time(), db.setting(HOLDS, {})
    if not any(until > now for until in holds.values()):
        return False
    gone = {p for h in db.setting(HELPERS, []) if holds.get(str(h["id"]), 0) > now for p in h["places"]}
    return bool(gone & set(where))


def repo_off(db, rid: int) -> bool:
    return is_off(db, of_repo(db, rid))


def copy_off(db, at: str, cfg: dict) -> bool:
    """A copy needs both sides."""
    return is_off(db, of_repo(db, int(str(at).split("x")[0])), of_copy(at, cfg))


def uses(engine, helper: dict) -> list[dict]:
    """What needs the storage now. "yields" is work that stops when it is told, and goes on when the NAS is back."""
    from . import instant, offsite

    db, mine, out = engine.db, set(helper["places"]), []
    for rid, run in list(engine.active.items()):
        r = db.one("SELECT title,kind,job FROM runs WHERE id=?", rid)
        if not r:
            continue
        s, where = run.stats, None  # None: it is not known which storage it uses, so it counts
        if s.get("on"):
            where = {of_repo(db, s["on"])}
            if s.get("copy"):
                at = offsite.slot(s["on"], s["copy"])
                where.add(of_copy(at, db.setting(f"offsite:{at}") or {}))
        elif r["job"] and (j := db.one("SELECT spec FROM jobs WHERE id=?", r["job"])):
            where = {of_repo(db, json.loads(j["spec"])["repo"])}
        if where is not None and not where & mine:
            continue
        done, total = s.get("done", 0), s.get("total", 0)
        percent = run.percent() if r["kind"] == "backup" else 100 * done / total if total else None
        out.append({"what": r["title"], "percent": None if percent is None else round(min(100, percent)), "yields": bool(s.get("yields"))})
    for s in list(instant.live.values()):
        if of_repo(db, s["repo"]) in mine:
            out.append({"what": f"{s['name']} is running from a backup", "percent": None, "yields": False})
    return out
