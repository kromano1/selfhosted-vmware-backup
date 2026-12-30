"""Recovery goals: how much work may be lost (RPO) and how soon a VM must be back (RTO).

They decide what a new job starts with, when a VM counts as overdue, and what is worth an alert.
"""

from __future__ import annotations

import json
import time

from . import alerts, letter, offsite, report, watch
from .policy import next_run

HOUR = 3600
BOOT = 120  # what the operating system itself needs to start, which nobody can measure from outside
SLACK = 1800
START = 60  # starting a VM from a backup, until this server has done it itself
HOLD = 7  # days that a file stays on the remote copy after it disappeared here, even if it was old enough to go
DEFAULTS = {
    "rpo_hours": 24, "rto_minutes": 240, "time": "01:17", "guest_mode": "prefer",
    "retention": {"days": 14, "last": 7, "daily": 0, "weekly": 4, "monthly": 6, "yearly": 0}, "remote_days": 30,
    "immutable_days": 7, "full_every_days": 7, "retries": 2, "retry_minutes": 10, "boot_test": False, "replica": False,
}  # fmt: skip


def load(db) -> dict:
    saved = db.setting("goals") or {}
    return {**DEFAULTS, **saved, "retention": {**DEFAULTS["retention"], **saved.get("retention", {})}, "set": bool(saved)}


def retention(db, policy: dict) -> dict:
    """The rules of a job. One that follows the general default changes along with it."""
    return load(db)["retention"] if policy.get("follow") else policy


def remote_days(db, cfg: dict) -> tuple[int, int]:
    """How many days a backup stays on the remote copy, and the days that anything stays there after it disappeared here."""
    if "keep_days" not in cfg and "keep_deleted_days" in cfg:  # set up before version 1.4, and not changed since
        return int(cfg["keep_deleted_days"]), int(cfg["keep_deleted_days"])
    days = int(cfg.get("keep_days") or load(db)["remote_days"])
    return days, min(HOLD, days)


def gap(schedule: dict) -> float:
    """The most hours that can pass between two runs of a schedule."""
    kind = schedule.get("type", "manual")
    if kind == "interval":
        return float(schedule.get("hours", 24))
    if kind != "daily":
        return float("inf")
    days = sorted(set(schedule.get("days") or range(7)))
    return 24.0 * max(((b - a - 1) % 7) + 1 for a, b in zip(days, [*days[1:], days[0]], strict=True))


def schedule_for(rpo_hours: int, start: str) -> dict:
    if rpo_hours == 24:
        return {"type": "daily", "time": start, "days": [], "hours": 24}
    if rpo_hours == 168:
        return {"type": "daily", "time": start, "days": [5], "hours": 24}
    return {"type": "interval", "time": start, "days": [], "hours": rpo_hours}


def late(last: float | None, rpo_hours: float | None, seconds: float, now: float) -> bool:
    """Whether the newest backup is older than it may be. The next one gets the time that a backup takes."""
    if not last:
        return True
    return now - last > (2 * 24 * HOUR if rpo_hours is None else rpo_hours * HOUR + max(0.0, seconds) + SLACK)


def for_vm(goals: dict, jobs: list[dict]) -> dict:
    """The goals of one VM: the strictest of its jobs, which may have goals of their own."""
    most = min((gap(j["schedule"]) for j in jobs), default=float("inf"))
    return {"rpo_hours": min((j.get("rpo_hours") or goals["rpo_hours"] for j in jobs), default=goals["rpo_hours"]),
            "rto_minutes": min((j.get("rto_minutes") or goals["rto_minutes"] for j in jobs), default=goals["rto_minutes"]),
            "gap": None if most == float("inf") else most}  # fmt: skip


def speeds(db) -> dict:
    """How long recoveries really took here. A speed is None until something was read or written."""
    took = [r["ended"] - r["started"] for r in db.q("SELECT started,ended FROM runs WHERE kind='restore' AND status='success' "
                                                    "AND title LIKE 'Start % from backup' ORDER BY id DESC LIMIT 5")]  # fmt: skip
    out = {"start": sum(took) / len(took) if took else START, "start_measured": bool(took), "rate": None, "rate_from": ""}
    for kind, name in (("restore", "restores"), ("backup", "backups")):
        for r in db.q("SELECT started,ended,stats FROM runs WHERE kind=? AND status IN ('success','warning') "
                      "ORDER BY id DESC LIMIT 20", kind):  # fmt: skip
            s = json.loads(r["stats"])
            t = r["ended"] - r["started"] - s.get("idle", 0)
            n = s.get("read", 0) if kind == "backup" else s.get("work", 0) + s.get("done", 0)
            if n > 1e9 and t > 5:
                return {**out, "rate": n / t, "rate_from": name}
    return out


def way_back(v: dict, kind: str | None, replica: bool, sp: dict) -> dict:
    """The quickest way to have a VM running again, and how long a full restore would take."""
    if kind != "image" and not replica:
        return {"how": "", "seconds": None, "full": None}
    full = v["size"] / sp["rate"] + BOOT if kind == "image" and sp["rate"] and v["size"] else None
    if replica:
        return {"how": "replica", "seconds": 30 + BOOT, "full": full}
    return {"how": "start", "seconds": sp["start"] + BOOT, "full": full}


def status(engine) -> dict:
    """Every VM and every job, held against the goals."""
    db, g = engine.db, load(engine.db)
    sp, standby = speeds(db), {r.get("source_key") for r in _replicas(engine)}
    vms, held = [], {}  # per job, whether one of its VMs has no other job that runs often enough
    for v in watch.coverage(engine):
        if v["excluded"]:
            continue
        rare = v["covered"] and (v["gap"] is None or v["gap"] > v["rpo_hours"])
        for j in v["jobs"]:
            held[j] = held.get(j, False) or rare
        back = way_back(v, v["kind"], v["key"] in standby, sp)
        vms.append({k: v[k] for k in ("key", "name", "covered", "last", "rpo_hours", "rto_minutes", "size", "gap")} | back | {
            "too_rare": rare,
            "rpo_ok": bool(v["covered"] and v["last"]) and not late(v["last"], v["rpo_hours"], v["seconds"], time.time()),
            "rto_ok": back["seconds"] is not None and back["seconds"] <= v["rto_minutes"] * 60})  # fmt: skip
    jobs = []
    for j in db.q("SELECT id,name,enabled,spec FROM jobs ORDER BY name"):
        spec = json.loads(j["spec"])
        rpo, most = spec.get("rpo_hours") or g["rpo_hours"], gap(spec["schedule"])
        last = db.one("SELECT started,ended FROM runs WHERE job=? AND status IN ('success','warning') ORDER BY id DESC LIMIT 1", j["id"])
        took = last["ended"] - last["started"] if last else 0
        jobs.append({"id": j["id"], "name": j["name"], "enabled": bool(j["enabled"]), "schedule": spec["schedule"], "rpo_hours": rpo,
                     "own": bool(spec.get("rpo_hours")), "follows": bool(spec.get("retention", {}).get("follow")),
                     "gap": None if most == float("inf") else most, "took": took,
                     "ok": most <= rpo or held.get(j["id"]) is False, "slow": took > rpo * HOUR,
                     "better": schedule_for(rpo, _start(spec["schedule"], g))})  # fmt: skip
    copies = []
    for r, _, cfg in offsite.copies(db):
        follows = "keep_deleted_days" not in cfg and not cfg.get("keep_days")
        copies.append({**r, "follows": follows, "keep": remote_days(db, cfg)[0]})
    return {"vms": vms, "jobs": jobs, "speeds": sp, "copies": copies}


def _replicas(engine) -> list[dict]:
    return [{"source_key": r["key"].split(":", 2)[2]} for r in watch.instant.replicas(engine) if r.get("synced")]


def _start(schedule: dict, g: dict) -> str:
    return schedule.get("time") or g["time"] if schedule.get("type") == "daily" else g["time"]


def apply(engine, ids: list[int], parts: list[str]) -> list[str]:
    """Bring existing jobs in line. A job that already runs often enough keeps its schedule."""
    db, g, changed = engine.db, load(engine.db), []
    for j in db.q("SELECT id,name,enabled,spec FROM jobs"):
        if j["id"] not in ids:
            continue
        spec = json.loads(j["spec"])
        rpo = spec.get("rpo_hours") or g["rpo_hours"]
        if "schedule" in parts and gap(spec["schedule"]) > rpo:
            spec["schedule"] = schedule_for(rpo, _start(spec["schedule"], g))
        if "keep" in parts:
            spec.update(retention={**g["retention"], "follow": True}, immutable_days=g["immutable_days"],
                        full_every_days=g["full_every_days"])
        if "rest" in parts:
            spec.update(retries=g["retries"], retry_minutes=g["retry_minutes"], guest={**spec.get("guest", {}), "mode": g["guest_mode"]})
        if spec != json.loads(j["spec"]):
            nxt = next_run(spec["schedule"], time.time()) if j["enabled"] else None
            db.x("UPDATE jobs SET spec=?,next_run=? WHERE id=?", json.dumps(spec), nxt, j["id"])
            changed.append(j["name"])
    return changed


def behind(engine) -> dict[str, dict]:
    return {v["key"]: v for v in watch.coverage(engine) if v["covered"] and not v["excluded"] and v["late"]}


def tick(engine, now: float) -> None:
    """Tell people once when a VM falls behind its goal, and once when all have caught up."""
    db = engine.db
    if not load(db)["set"] or now < db.setting("goals_next", 0):
        return
    db.set_setting("goals_next", now + 600)
    try:
        bad = behind(engine)
    except Exception as e:  # noqa: BLE001 - vCenter is away, which the summary and the monitor report
        print(f"Recovery goals were not checked: {e}", flush=True)
        return
    # A VM that is new to its job gets as much time for its first backup as any other backup.
    first = {k: db.setting("goals_new", {}).get(k, now) for k, v in bad.items() if not v["last"]}
    db.set_setting("goals_new", first)
    bad = {k: v for k, v in bad.items() if k not in first or now - first[k] > v["rpo_hours"] * HOUR + SLACK}
    told = set(db.setting("goals_told", []))
    new = [v for k, v in bad.items() if k not in told]
    db.set_setting("goals_told", sorted(bad))
    if new:
        lines = [f"- {v['name']}: newest backup {report.span(now - v['last'])} old, goal {words(v['rpo_hours'])}" if v["last"]
                 else f"- {v['name']}: no backup yet, goal {words(v['rpo_hours'])}" for v in new[:40]]  # fmt: skip
        title = f"{new[0]['name']} has no recent enough backup" if len(new) == 1 else f"{len(new)} VMs have no recent enough backup"
        rows = [[v["name"], "Late" if v["last"] else "No backup yet", letter.when(v["last"]) if v["last"] else "Never",
                 report.span(now - v["last"]) if v["last"] else "", words(v["rpo_hours"])] for v in new]  # fmt: skip
        cols = [["Machine", ""], ["State", ""], ["Newest backup", "n"], ["Age", "nw"], ["Goal", "n"]]
        m = alerts.message(title, "warning", lines, key="vmbackup goals", mail={
            "verdict": f"{'It is' if len(new) == 1 else 'They are'} later than the goal you set under RPO and RTO.",
            "tiles": [[str(len(bad)), "Behind now, in all"]],
            "tables": [{"title": "Behind its goal", "cols": cols, "rows": rows, "tones": ["bad"] * len(rows)}],
            "steps": ["Open Activity to see whether the last run failed, and why.",
                      "If it did not run, check that the job is turned on and that its NAS was on at that time.",
                      "You hear once more when every machine has a recent enough backup again."]})  # fmt: skip
    elif told and not bad:
        m = alerts.message("Every VM has a recent enough backup again", "recovered", [], key="vmbackup goals",
                           mail={"verdict": "All machines in a job meet the goal you set under RPO and RTO."})  # fmt: skip
    else:
        return
    for r in alerts.send(db, m, "warning"):
        if r["error"]:
            print(f"The alert to {r['name']} was not sent. {r['error']}", flush=True)


def words(hours: float) -> str:
    if hours % 168 == 0:
        n, unit = hours // 168, "week"
    elif hours % 24 == 0:
        n, unit = hours // 24, "day"
    else:
        n, unit = hours, "hour"
    return f"{n:g} {unit}{'' if n == 1 else 's'}"
