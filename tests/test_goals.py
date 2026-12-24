import json
import time

import pytest

from vmbackup import alerts, goals, report, watch
from vmbackup.db import Database
from vmbackup.engine import Engine

H = 3600


@pytest.fixture
def engine(tmp_path):
    e = Engine(Database(tmp_path / "s" / "db", bytes(32)), tmp_path / "s")
    yield e
    e.pool.shutdown()


@pytest.mark.parametrize(("schedule", "hours"), [
    ({"type": "interval", "hours": 4}, 4), ({"type": "daily", "days": []}, 24), ({"type": "daily", "days": [0, 1, 2, 3, 4]}, 72),
    ({"type": "daily", "days": [5]}, 168), ({"type": "daily", "days": [6, 2]}, 96), ({"type": "manual"}, float("inf")),
])  # fmt: skip
def test_the_longest_time_between_two_runs(schedule, hours):
    assert goals.gap(schedule) == hours


@pytest.mark.parametrize("rpo", [1, 2, 4, 6, 8, 12, 24, 36, 168])
def test_a_schedule_made_for_a_goal_reaches_it(rpo):
    assert goals.gap(goals.schedule_for(rpo, "01:17")) <= rpo


def test_overdue():
    now = 1e9
    assert goals.late(None, 24, 0, now)
    assert not goals.late(now - 47 * H, None, 0, now) and goals.late(now - 49 * H, None, 0, now), "two days, until a goal is chosen"
    assert not goals.late(now - 4 * H - 1200, 4, 0, now), "the next backup may still be running"
    assert goals.late(now - 5 * H, 4, 0, now) and not goals.late(now - 5 * H, 4, H, now), "a slow one gets more time"


def spec(**kw):
    return {"vcenter": 1, "repo": 1, "vms": ["a"], "schedule": {"type": "daily", "time": "22:05", "days": [], "hours": 24},
            "retention": {"last": 3}, "guest": {"mode": "off", "pre": "x"}, **kw}  # fmt: skip


def add(e, name, **kw):
    return e.db.x("INSERT INTO jobs(name,enabled,spec,next_run) VALUES(?,1,?,5)", name, json.dumps(spec(**kw)))


def read(e, jid):
    r = e.db.one("SELECT spec,next_run FROM jobs WHERE id=?", jid)
    return json.loads(r["spec"]), r["next_run"]


def test_the_strictest_job_decides():
    g = {"rpo_hours": 24, "rto_minutes": 240}
    a, b = spec(), spec(rpo_hours=4, rto_minutes=15, schedule={"type": "interval", "hours": 6})
    assert goals.for_vm(g, [a, b]) == {"rpo_hours": 4, "rto_minutes": 15, "gap": 6}
    assert goals.for_vm(g, []) == {"rpo_hours": 24, "rto_minutes": 240, "gap": None}


def test_jobs_are_changed_only_where_asked(engine):
    e = engine
    e.db.set_setting("goals", {**goals.DEFAULTS, "rpo_hours": 4})
    rare, often, other = add(e, "rare"), add(e, "often", schedule={"type": "interval", "hours": 2}), add(e, "other")
    assert goals.apply(e, [rare, often], ["schedule"]) == ["rare"]
    s, nxt = read(e, rare)
    assert s["schedule"]["hours"] == 4 and s["retention"] == {"last": 3} and nxt > time.time()
    assert read(e, often)[0]["schedule"]["hours"] == 2 and read(e, other) == (spec(), 5)
    goals.apply(e, [other], ["keep", "rest"])
    s = read(e, other)[0]
    assert s["schedule"]["time"] == "22:05" and s["retention"]["follow"] and s["retention"]["days"] == 14 and s["immutable_days"] == 7
    assert s["guest"] == {"mode": "prefer", "pre": "x"} and s["retries"] == 2, "its scripts stay"


def vm(key, last, **kw):
    return {"key": key, "name": key, "covered": True, "excluded": False, "last": last, "rpo_hours": 4, "rto_minutes": 15, "gap": 4,
            "jobs": [1], "seconds": 60, "size": 50e9, "kind": "image", "late": goals.late(last, 4, 60, time.time()), **kw}  # fmt: skip


def test_falling_behind_is_told_once_and_catching_up_too(engine, monkeypatch):
    e, got, now = engine, [], time.time()
    vms = [vm("web", now - H), vm("db", now - 9 * H), vm("new", None), vm("free", None, covered=False)]
    monkeypatch.setattr(watch, "coverage", lambda _: vms)
    monkeypatch.setattr(alerts, "send", lambda db, m, before="": got.append(m) or [])
    goals.tick(e, now)
    assert not got, "nothing until goals are chosen"
    e.db.set_setting("goals", dict(goals.DEFAULTS))
    goals.tick(e, now)
    assert len(got) == 1 and got[0]["title"] == "db has no recent enough backup" and "goal 4 hours" in got[0]["lines"][0]
    goals.tick(e, now + 60)
    goals.tick(e, now + 700)
    assert len(got) == 1
    goals.tick(e, now + 5 * H)
    assert len(got) == 2 and "new" in got[1]["title"], "a new VM gets the time of one backup first"
    vms[:] = [vm("web", now), vm("db", now), vm("new", now)]
    goals.tick(e, now + 6 * H)
    goals.tick(e, now + 7 * H)
    assert len(got) == 3 and got[2]["status"] == "recovered" and got[2]["key"] == got[0]["key"]


def test_status(engine, monkeypatch):
    e, now = engine, time.time()
    e.db.set_setting("goals", {**goals.DEFAULTS, "rpo_hours": 4})
    j, spare, off = add(e, "Nightly"), add(e, "Weekly archive", schedule={"type": "daily", "days": [5]}), add(e, "Off")
    e.db.x("UPDATE jobs SET enabled=0 WHERE id=?", off)
    vms = [vm("web", now - H, jobs=[j], gap=24.0), vm("files", now, kind="files", jobs=[spare, 99], gap=1.0),
           vm("lone", None, covered=False, jobs=[], gap=None), vm("me", now, excluded=True)]  # fmt: skip
    monkeypatch.setattr(watch, "coverage", lambda _: vms)
    s = goals.status(e)
    json.dumps(s, allow_nan=False)
    by = {v["key"]: v for v in s["vms"]}
    assert set(by) == {"web", "files", "lone"}
    assert by["web"]["rpo_ok"] and by["web"]["too_rare"] and by["web"]["rto_ok"]
    assert by["web"]["how"] == "start" and by["web"]["full"] is None
    assert not by["files"]["rto_ok"] and by["files"]["seconds"] is None and not by["lone"]["rpo_ok"]
    jobs = {x["name"]: x for x in s["jobs"]}
    assert not jobs["Nightly"]["ok"] and jobs["Nightly"]["better"]["hours"] == 4
    assert jobs["Weekly archive"]["ok"], "its VMs have another job that runs often enough"
    assert not s["speeds"]["start_measured"]
    e.db.x("INSERT INTO runs(kind,title,status,started,ended,user) VALUES('restore','Start x from backup','success',10,40,'t')")
    e.db.x("INSERT INTO runs(kind,title,status,started,ended,user,stats) VALUES('backup','n','success',0,100,'t',?)",
           json.dumps({"read": 10**10}))  # fmt: skip
    s = goals.status(e)
    assert s["speeds"]["start"] == 30 and s["speeds"]["rate"] == 1e8 and s["speeds"]["rate_from"] == "backups"
    web = next(v for v in s["vms"] if v["key"] == "web")
    assert web["seconds"] == 150 and web["full"] == 620


def test_the_summary_speaks_of_the_goal(engine, monkeypatch):
    e, now = engine, time.time()
    monkeypatch.setattr(watch, "coverage", lambda _: [vm("web", now - 9 * H)])
    e.db.set_setting("goals", dict(goals.DEFAULTS))
    text = report.summary(e, 1)[1]
    assert "No backup within the RPO: web" in text and "0 of 1 virtual machines have a recent enough backup" in text


def test_words():
    assert [goals.words(n) for n in (1, 4, 24, 48, 168, 36)] == ["1 hour", "4 hours", "1 day", "2 days", "1 week", "36 hours"]


def test_jobs_that_follow_the_default_change_with_it(engine):
    db = engine.db
    own, follow = {"last": 3}, {"follow": True, "days": 99}
    assert goals.retention(db, own) is own and goals.retention(db, follow)["days"] == 14
    db.set_setting("goals", {"retention": {"days": 60}})
    assert goals.retention(db, follow)["days"] == 60 and goals.retention(db, follow)["weekly"] == 4, "goals saved by 1.3 have no days"
