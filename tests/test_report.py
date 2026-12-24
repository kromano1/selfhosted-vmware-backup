"""Speed limit, space forecast and the summary. No vCenter needed."""

import json
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from vmbackup import alerts, report, watch
from vmbackup.db import Database
from vmbackup.engine import Engine, Pacer

DAY, GB = 86400, 10**9


@pytest.fixture
def engine(tmp_path):
    e = Engine(Database(tmp_path / "db", b"k" * 32), tmp_path)
    yield e
    e.pool.shutdown()


def marks(free, total=1000 * GB, days=None):
    now = time.time()
    return [[now - (len(free) - 1 - i) * DAY, f * GB, total] for i, f in enumerate(free)], now


def test_forecast():
    m, now = marks([500, 490, 480, 470, 460, 450, 440])
    assert report.days_left(m, now) == 44
    assert report.days_left([], now) is None
    assert report.days_left(m[:4], now) is None, "too early to say"
    assert report.days_left(*marks([440, 450, 460, 470, 480, 490])) is None, "growing"
    assert report.days_left(*marks([500] * 8)) is None
    m, now = marks([100, 90, 80, 70, 60, 50, 40])
    m[-1] = [now, 900 * GB, 2000 * GB]
    assert report.days_left(m, now) is None, "a larger disk starts again"


def test_speed_limit(engine):
    p, stop = Pacer(engine.db), threading.Event()
    t = time.monotonic()
    for _ in range(100):
        p.wait(1 << 20, stop)
    assert time.monotonic() - t < 0.2, "no limit"
    engine.db.set_setting("speed", {"mb": 100})
    p = Pacer(engine.db)
    t = time.monotonic()
    work = [threading.Thread(target=lambda: [p.wait(10**6, stop) for _ in range(25)]) for _ in range(4)]
    [w.start() for w in work]
    [w.join() for w in work]
    assert 0.9 < time.monotonic() - t < 1.6, "100 MB at 100 MB/s, together"
    stop.set()
    engine.db.set_setting("speed", {"mb": 1})
    p = Pacer(engine.db)
    p.wait(10**8, stop)
    t = time.monotonic()
    p.wait(1, stop)
    assert time.monotonic() - t < 0.5, "cancelling does not wait"


@pytest.mark.parametrize(
    ("a", "b", "hour", "on"), [(8, 18, 12, 1), (8, 18, 18, 0), (22, 6, 23, 1), (22, 6, 5, 1), (22, 6, 12, 0), (0, 0, 3, 1)]
)
def test_speed_limit_hours(engine, a, b, hour, on):
    engine.db.set_setting("speed", {"mb": 5, "from": a, "to": b})
    assert bool(Pacer(engine.db).rate(datetime(2026, 5, 5, hour, 30).timestamp())) is bool(on)


def test_the_summary_is_sent_once_a_day(engine, monkeypatch):
    got = []

    class Hook(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    web = HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    now = time.time()
    base = {"excluded": False, "covered": True, "last": now - 3600}
    vms = [{"name": "good", **base}, {"name": "late", **base, "last": now - 5 * DAY},
           {"name": "alone", **base, "covered": False, "last": None}]  # fmt: skip
    monkeypatch.setattr(watch, "coverage", lambda e: vms)
    alerts.save(engine.db, {"kind": "webhook", "name": "w", "enabled": True, "level": "problems", "summary": True, "brief": False,
                            "mention": "", "fields": {"url": f"http://127.0.0.1:{web.server_port}/x"}})  # fmt: skip
    engine.db.set_setting("report", "daily")
    engine.db.x("INSERT INTO runs(kind,title,status,started,ended,error,user) "
                "VALUES('backup','Nightly','failed',?,?,'disk full','t')", now - 60, now)  # fmt: skip
    monday = datetime(2026, 5, 4)
    report.tick(engine, monday.replace(hour=7).timestamp())
    assert not got, "not before its hour"
    for h in (8, 9):
        report.tick(engine, monday.replace(hour=h).timestamp())
    assert len(got) == 1 and got[0]["title"] == "Backups need attention"
    text = got[0]["text"]
    for part in ("1 of 3 virtual machines", "two days: late", "1 failed", "Nightly", "disk full", "Not in any job: alone"):
        assert part in text, (part, text)
    engine.db.set_setting("report", "weekly")
    report.tick(engine, monday.replace(day=5, hour=9).timestamp())
    assert len(got) == 1
    report.tick(engine, monday.replace(day=11, hour=9).timestamp())
    assert len(got) == 2
    vms[:] = vms[:1]
    engine.db.x("DELETE FROM runs")
    assert report.summary(engine, 1)[0] == "All backups are fine"
    monkeypatch.setattr(watch, "coverage", lambda e: 1 / 0)
    assert "vCenter cannot be read" in report.summary(engine, 1)[1]
    web.shutdown()


def test_a_run_that_works_again_is_told_once(engine, monkeypatch):
    got = []
    monkeypatch.setattr(alerts, "send", lambda db, m, before="": got.append((m["status"], before, m)) or [])
    monkeypatch.setattr(engine, "_job", None)

    def run(outcome):
        def body(r):
            r.stats["items"].append({"name": "web", "status": outcome, "error": "disk full" if outcome == "failed" else ""})
            r.bump(read=24_100_000)

        rid = engine.start("backup", "Nightly", "t", body)
        while engine.db.one("SELECT ended FROM runs WHERE id=?", rid)["ended"] is None or rid in engine.active:
            time.sleep(0.01)

    now = time.time()
    for n, outcome in enumerate(("success", "failed", "failed", "success", "success"), 1):
        run(outcome)
        while len(got) < n and time.time() - now < 20:
            time.sleep(0.01)
    assert [g[:2] for g in got] == [("success", ""), ("failed", ""), ("failed", ""), ("recovered", "failed"), ("success", "")]
    bad, back = got[1][2], got[3][2]
    assert bad["title"] == "Nightly failed" and bad["lines"] == ["- web: disk full"] and bad["key"] == back["key"]
    facts = dict(bad["facts"])
    assert facts["Machines"] == "0 of 1 backed up" and facts["Read"] == "24.1 MB" and "Newly stored" not in facts
    assert back["title"] == "Nightly works again"
