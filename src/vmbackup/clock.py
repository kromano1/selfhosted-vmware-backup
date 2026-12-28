"""The time zone that every schedule follows, and whether the clock itself is right."""

from __future__ import annotations

import json
import os
import subprocess
import time
from functools import cache
from pathlib import Path
from zoneinfo import available_timezones

from . import offsite
from .policy import next_run

_seen: tuple[float, dict | None] = (0.0, None)


@cache
def zones() -> list[str]:
    """The places people choose from, without the old spellings and technical names that are kept for old programs."""
    odd = ("Etc/", "SystemV/", "US/", "posix/", "right/")
    return sorted(z for z in available_timezones() if z == "UTC" or ("/" in z and not z.startswith(odd)))


def machine() -> str:
    """The time zone of the Linux machine, which counts until somebody chooses one here."""
    try:
        return os.readlink("/etc/localtime").split("zoneinfo/", 1)[1]
    except (OSError, IndexError):
        pass
    try:
        return Path("/etc/timezone").read_text().strip() or "UTC"
    except OSError:
        return "UTC"


def apply(db) -> None:
    """Let the whole program, and rsync which it starts, use the chosen time zone."""
    zone = db.setting("zone", "")
    if zone in available_timezones():
        os.environ["TZ"] = zone
    else:
        os.environ.pop("TZ", None)
    time.tzset()


def status(db) -> dict:
    zone = db.setting("zone", "")
    return {"zone": zone or machine(), "chosen": zone, "machine": machine(), "now": time.time(),
            "offset": time.localtime().tm_gmtoff // 60}  # fmt: skip


def kept() -> dict | None:
    """Whether the machine sets its clock by itself, and whether that works. None if it does not say."""
    global _seen
    if time.monotonic() < _seen[0]:
        return _seen[1]
    try:
        r = subprocess.run(["timedatectl", "show", "-p", "NTP", "-p", "NTPSynchronized"], capture_output=True, text=True, timeout=10)
        got = dict(ln.split("=", 1) for ln in r.stdout.splitlines() if "=" in ln)
        out = {"on": got["NTP"] == "yes", "ok": got["NTPSynchronized"] == "yes"}
    except (OSError, subprocess.SubprocessError, KeyError):
        out = None
    _seen = (time.monotonic() + 20, out)
    return out


def look_again() -> None:
    global _seen
    _seen = (0.0, None)


def choose(db, zone: str) -> None:
    """Change the time zone. Schedules keep their numbers: what starts at 01:00 starts at 01:00 in the new zone."""
    db.set_setting("zone", zone)
    apply(db)
    now = time.time()
    for table in ("jobs", "agents"):
        for r in db.q(f"SELECT id,spec FROM {table} WHERE next_run IS NOT NULL"):  # noqa: S608 # nosec B608 - two fixed names
            plan = json.loads(r["spec"]).get("schedule", {})
            if plan.get("type") == "daily":
                db.x(f"UPDATE {table} SET next_run=? WHERE id=?", next_run(plan, now), r["id"])  # noqa: S608 # nosec B608
    for r in db.q("SELECT k FROM settings WHERE k LIKE 'offsite:%'"):
        cfg, key = db.setting(r["k"]) or {}, r["k"].replace("offsite:", "offsite_next:", 1)
        if not cfg.get("enabled") or not db.setting(key):
            continue
        # One that waits for its hours waits for them in the new zone.
        db.set_setting(key, offsite.first(cfg, now) or (now if offsite.allowed(cfg, now) else offsite.opens(cfg, now)))
