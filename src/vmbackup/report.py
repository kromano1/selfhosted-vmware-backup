"""The summary that is sent every day or week, the space forecast, and the answer for an uptime monitor."""

from __future__ import annotations

import contextlib
import json
import secrets
import time
from datetime import datetime

from . import __version__, alerts, letter, offsite, update, watch

DAY = 86400
FINE = "All backups are fine"


def gb(n: float) -> str:
    return f"{n / 1e12:.1f} TB" if n >= 1e12 else f"{n / 1e9:.0f} GB"


def size(n: float) -> str:
    for unit, step in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{n / 1e3:.0f} KB"


def span(seconds: float) -> str:
    s = max(1, round(seconds))
    h, m = s // 3600, s % 3600 // 60
    return f"{h} h {m} min" if h else f"{m} min {s % 60} s" if m else f"{s} s"


def log_text(engine, r: dict) -> str:
    """One run as plain text: what it was, what became of each VM, and every line of its log."""
    def at(t: float) -> str:
        return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")

    s = json.loads(r["stats"])
    out = [f"{r['title']} ({r['kind']}, run {r['id']}), Selfhosted VMware Backup {__version__}",
           f"Result: {r['status']}" + (f": {r['error']}" if r["error"] else ""),
           f"Started: {at(r['started'])} by {r['user']}"
           + (f", ended: {at(r['ended'])}, took {span(r['ended'] - r['started'])}" if r["ended"] else "")]  # fmt: skip
    if s.get("repo"):
        out.append(f"Repository: {s['repo']}")
    if s.get("items"):
        out += ["", "Virtual machines:"]
        for i in s["items"]:
            facts = [i["status"], i.get("consistency"), i.get("seconds") and f"took {span(i['seconds'])}",
                     i.get("read") and f"read {size(i['read'])}",
                     i.get("stored") is not None and f"{size(i['stored'])} new", i.get("error")]  # fmt: skip
            out.append(f"  {i['name']}: {', '.join(f for f in facts if f)}")
    out += ["", "Log:"]
    for ln in engine.db.q("SELECT ts,level,msg FROM runlog WHERE run=? ORDER BY rowid", r["id"]):
        out.append(f"{at(ln['ts'])}  {ln['level']:<7}  " + ln["msg"].replace("\n", "\n" + " " * 30))
    return "\n".join(out) + "\n"


def remember_space(engine, now: float) -> None:
    """One measurement a day for each repository, for the last 60 days."""
    for r in engine.db.q("SELECT id FROM repos"):
        try:
            u = engine.usage(r["id"])
        except Exception as e:  # noqa: BLE001 - an offline repository has no measurement today
            print(f"No space measurement: {e}", flush=True)
            continue
        key = f"space:{r['id']}"
        old = [x for x in engine.db.setting(key, []) if now - x[0] < 60 * DAY]
        engine.db.set_setting(key, [*old, [now, u["free"], u["total"]]])


def days_left(marks: list, now: float) -> int | None:
    """When the free space runs out at the pace of the last weeks, or None when it is not shrinking or it is too early to say.

    Everything on the same storage counts, not only backups. A resized volume starts a new series.
    """
    if not marks:
        return None
    pts = [m for m in marks if now - m[0] <= 30 * DAY and abs(m[2] - marks[-1][2]) <= 0.02 * marks[-1][2]]
    if len(pts) < 5 or pts[-1][0] - pts[0][0] < 5 * DAY:
        return None
    t0, n = pts[0][0], len(pts)
    x, y = [(p[0] - t0) / DAY for p in pts], [p[1] for p in pts]
    mx, my = sum(x) / n, sum(y) / n
    slope = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True)) / sum((a - mx) ** 2 for a in x)
    if slope >= -1e6:  # less than a megabyte a day
        return None
    days = y[-1] / -slope
    return round(days) if days <= 3 * 365 else None


def facts(engine, since: float) -> dict:
    db, now = engine.db, time.time()
    runs = db.q("SELECT title,kind,status,error,started FROM runs WHERE started>? "
                "AND kind IN ('backup','verify','maintenance','offsite','boot test')", since)  # fmt: skip
    out = {"runs": runs, "remote": remote(engine, now), "repos": [], "vcenter": "", "vms": [], "machine": engine.machine.advice(now),
           "late": "No backup within the RPO" if db.setting("goals") else ""}
    try:
        out["vms"] = [v for v in watch.coverage(engine) if not v["excluded"]]
    except Exception as e:  # noqa: BLE001 - reported below
        out["vcenter"] = str(e)[:200]
    for r in db.q("SELECT id,name FROM repos ORDER BY name"):
        try:
            u = engine.usage(r["id"])
            out["repos"].append({"name": r["name"], "free": u["free"], "total": u["total"], "bad": len(u["bad_packs"]),
                                 "days": days_left(db.setting(f"space:{r['id']}", []), now)})  # fmt: skip
        except Exception as e:  # noqa: BLE001
            out["repos"].append({"name": r["name"], "error": str(e)[:200]})
    return out


def remote(engine, now: float) -> list[dict]:
    """The copies on other NASes: how old each is, and whether restore points have waited for too long to get there."""
    out = []
    for r, at, cfg in offsite.copies(engine.db):
        st = engine.db.setting(f"offsite_state:{at}") or {}
        done, space = st.get("done"), st.get("space")
        with contextlib.suppress(Exception):  # the repository being away is reported by itself
            waiting = [p["created"] for p in engine.points(r["id"])
                       if p["created"] > (st.get("asof") or done or 0) and offsite.picks(cfg, p["vm_key"])]  # fmt: skip
            late = cfg.get("when") != "manual" and bool(waiting) and now - min(waiting) > 3 * DAY
            busy = st.get("run") in engine.active
            out.append({"name": r["name"], "done": done, "late": late and not busy, "busy": busy, "space": space})
    return out


def is_late(v: dict, now: float) -> bool:
    return v["late"] if "late" in v else not v["last"] or now - v["last"] > 2 * DAY


def problems(f: dict, now: float) -> list[str]:
    """What needs somebody's attention, most urgent first."""
    out = []
    if f["vcenter"]:
        out.append(f"vCenter cannot be read: {f['vcenter']}")
    for r in f["repos"]:
        if "error" in r:
            out.append(f"Repository {r['name']} is not available: {r['error']}")
        elif r["bad"]:
            out.append(f"Repository {r['name']} has {r['bad']} damaged files. Verify your backups.")
        elif r["days"] is not None and r["days"] <= 30:
            out.append(f"Repository {r['name']} will be full in about {r['days']} days")
        elif r["total"] and r["free"] < 0.05 * r["total"]:
            out.append(f"Repository {r['name']} has only {gb(r['free'])} free")
    for r in f["remote"]:
        if r["late"]:
            age = f"is {round((now - r['done']) / DAY)} days old" if r["done"] else "was never finished"
            out.append(f"The offsite copy of {r['name']} {age}")
        if r["space"] and r["space"][0] < 0.05 * r["space"][1]:
            out.append(f"The other NAS with the copy of {r['name']} has only {gb(r['space'][0])} free")
    out += [f"Backup server: {a['what']} {a['why']}" for a in f.get("machine", []) if a.get("bad")]
    late = [v["name"] for v in f["vms"] if v["covered"] and is_late(v, now)]
    if late:
        out.append(f"{f.get('late') or 'No backup in the last two days'}: {', '.join(late[:20])}{' and more' if len(late) > 20 else ''}")
    return out


def summary(engine, days: int, rows: list | None = None, mail: dict | None = None) -> tuple[str, str]:
    """Title and text. With a list for rows, that gets one line for each VM. mail gets the parts for an email, see letter.py."""
    now = time.time()
    f = facts(engine, now - days * DAY)
    bad, vms = problems(f, now), f["vms"]
    if rows is not None and vms:
        rows.append(["Machine", "Result", "Newest backup", "In a job"])
        rows += [[v["name"], "Not in any job" if not v["covered"] else "Backup is late" if is_late(v, now) else "OK",
                  time.strftime("%Y-%m-%d %H:%M", time.localtime(v["last"])) if v["last"] else "Never",
                  "Yes" if v["covered"] else "No"] for v in vms]  # fmt: skip
    good = sum(1 for v in vms if v["covered"] and not is_late(v, now))
    failed = [r for r in f["runs"] if r["status"] == "failed"]
    span = "24 hours" if days == 1 else f"{days} days"
    fresh = "a recent enough backup for your RPO" if f["late"] else "a backup from the last two days"
    have = sum(1 for v in vms if v["last"])
    lines = [f"{good} of {len(vms)} virtual machines have {fresh}." if vms else "No virtual machines to report on."]
    if have > good:
        lines[0] += f" {have} have a backup that you can restore."
    if bad:
        lines += ["", "Needs attention:", *(f"- {b}" for b in bad)]
    lines += ["", f"In the last {span}: {len(f['runs'])} runs, {len(failed)} failed."]
    lines += [f"- {r['title']}, {datetime.fromtimestamp(r['started']):%a %H:%M}: {r['error'] or 'see Activity'}" for r in failed[:20]]
    if missing := [v["name"] for v in vms if not v["covered"]]:
        lines += ["", f"Not in any job: {', '.join(missing[:30])}{' and more' if len(missing) > 30 else ''}"]
    lines += ["", "Repositories:"]
    for r in f["repos"]:
        when = f", full in about {r['days']} days at this pace" if r.get("days") is not None else ""
        lines.append(f"- {r['name']}: " + (r["error"] if "error" in r else f"{gb(r['free'])} of {gb(r['total'])} free{when}"))
    if f["remote"]:
        lines += ["", "Offsite copies:"]
        for r in f["remote"]:
            state = f"finished {datetime.fromtimestamp(r['done']):%a %d %b %H:%M}" if r["done"] else "not finished yet"
            state = "copying now" if r["busy"] else state
            room = f", {gb(r['space'][0])} of {gb(r['space'][1])} free there" if r["space"] else ""
            lines.append(f"- {r['name']}: {state}{room}")
    if new := update.available():
        lines += ["", f"Version {new} is ready to install under Settings, Updates."]
    title = "Backups need attention" if bad or failed else FINE
    if mail is not None:
        mail.update(_letter(f, vms, bad, failed, good, lines[0], span, now, new))
    return title, "\n".join(lines)


def _letter(f: dict, vms: list, bad: list, failed: list, good: int, verdict: str, span: str, now: float, new: str) -> dict:
    """The summary as parts for an email."""
    backups = [r for r in f["runs"] if r["kind"] == "backup"]
    fine = sum(r["status"] in ("success", "warning") for r in backups)
    free = [r for r in f["repos"] if "free" in r]
    tiles = [[f"{good} of {len(vms)}", "Machines with a recent backup"]] if vms else []
    tiles += [[f"{fine} of {len(backups)}", f"Backup jobs that worked, last {span}"]]
    if free:
        low = min(free, key=lambda r: r["free"] / (r["total"] or 1))
        tiles.append([gb(low["free"]), f"Free on {low['name']}"])
    grave = ("vCenter cannot", "is not available", "damaged", "No backup")
    issues = [{"name": b, "tone": "bad" if any(g in b for g in grave) else "warn"} for b in bad]
    lost = [[r["title"], "Failed", letter.when(r["started"]), r["error"] or "Some machines failed. See Activity."] for r in failed[:20]]

    def state(v: dict) -> tuple[str, str, int]:
        if not v["covered"]:
            return "Not in any job", "warn", 1
        return ("Late", "bad", 0) if is_late(v, now) else ("OK", "good", 2)

    order = sorted(((*state(v), v) for v in vms), key=lambda x: (x[2], x[3]["name"].lower()))
    store = [[r["name"], "Not available", "", ""] if "error" in r else
             [r["name"], "Damaged files" if r["bad"] else "OK", f"{gb(r['free'])} of {gb(r['total'])}",
              f"About {r['days']} days" if r["days"] is not None else ""] for r in f["repos"]]  # fmt: skip
    away = [[r["name"], "Late" if r["late"] else "Copying now" if r["busy"] else "OK" if r["done"] else "Not finished yet",
             letter.when(r["done"]) if r["done"] else "", f"{gb(r['space'][0])} of {gb(r['space'][1])}" if r["space"] else ""]
            for r in f["remote"]]  # fmt: skip
    tones = {"OK": "good", "Not available": "bad", "Damaged files": "bad", "Late": "bad"}
    tables = [
        {"title": f"Failed in the last {span}", "cols": [["Task", ""], ["Result", ""], ["When", "n"], ["Why", ""]], "rows": lost,
         "tones": ["bad"] * len(lost)},
        {"title": "Repositories", "cols": [["Name", ""], ["State", ""], ["Free", "n"], ["Full in", "nw"]], "rows": store, "say": ("Free",),
         "tones": [tones.get(r[1], "") for r in store]},
        {"title": "Offsite copies", "cols": [["Copy of", ""], ["State", ""], ["Last finished", "n"], ["Free there", "nw"]], "rows": away,
         "say": ("Free there",), "tones": [tones.get(r[1], "") for r in away]},
        {"title": "Machines", "cols": [["Machine", ""], ["State", ""], ["Newest backup", "n"]],
         "rows": [[v["name"], word, letter.when(v["last"]) if v["last"] else "Never"] for word, _, _, v in order],
         "tones": [t for _, t, _, _ in order]},
    ]  # fmt: skip
    facts = [["Update", f"Version {new} is ready to install under Settings, Updates"]] if new else []
    return {"verdict": verdict, "tiles": tiles, "issues": issues, "tables": tables, "facts": facts}


def tone(title: str) -> str:
    return "good" if title == FINE else "warn"


def tick(engine, now: float) -> None:
    today = datetime.fromtimestamp(now)
    if engine.db.setting("space_day") != str(today.date()):
        engine.db.set_setting("space_day", str(today.date()))
        remember_space(engine, now)
    how = engine.db.setting("report", "off")
    if how == "off" or today.hour < int(engine.db.setting("report_hour", 8)) or (how == "weekly" and today.weekday() != 0):
        return
    if engine.db.setting("reported") == str(today.date()):
        return
    engine.db.set_setting("reported", str(today.date()))
    try:
        rows, mail = [], {}
        title, text = summary(engine, 1 if how == "daily" else 7, rows, mail)
        for r in alerts.send(engine.db, alerts.message(title, "summary", text.split("\n"), tone=tone(title), rows=rows, mail=mail)):
            if r["error"]:
                print(f"The summary to {r['name']} was not sent. {r['error']}", flush=True)
    except Exception as e:  # noqa: BLE001 - a broken mail server must not stop the scheduler
        print(f"The summary was not sent: {e}", flush=True)


def monitor(engine) -> tuple[bool, dict]:
    """For Uptime Kuma and the like. It says how many problems there are, never which machines they are about."""
    now = time.time()
    bad = problems(facts(engine, now), now)
    last = engine.db.one("SELECT status FROM runs WHERE kind='backup' AND ended IS NOT NULL ORDER BY id DESC LIMIT 1")
    if last and last["status"] == "failed":
        bad.append("The last backup failed")
    return not bad, {"ok": not bad, "problems": len(bad)}


def monitor_token(engine, new: bool = False) -> str:
    t = engine.db.setting("monitor_token", "")
    if new:
        t = secrets.token_urlsafe(24)
        engine.db.set_setting("monitor_token", t)
    return t
