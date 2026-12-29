"""The page about the machine that this server runs on."""

import os
import threading
import time

import pytest

from vmbackup import alerts
from vmbackup import machine as mod
from vmbackup.db import Database

GB = 2**30


class Fake:
    """A kernel whose counters the test moves."""

    def __init__(self, tmp):
        self.proc, self.net = tmp / "proc", tmp / "net"
        (self.proc / "net").mkdir(parents=True)
        (self.net / "ens192/device").mkdir(parents=True)
        (self.net / "docker0").mkdir()
        self.busy = self.idle = self.wait = self.rx = self.tx = self.rd = self.own = 0
        self.free = 6 * GB
        self.disks = ["sda"]
        self.write()

    def write(self):
        (self.proc / "stat").write_text(f"cpu  {self.busy} 0 0 {self.idle} {self.wait} 0 0 0 0 0\ncpu0 1 1 1 1\n")
        (self.proc / "meminfo").write_text(f"MemTotal: {8 * GB // 1024} kB\nMemFree: 1 kB\nMemAvailable: {self.free // 1024} kB\n")
        nic = lambda n, r, t: f"{n}: {r} 0 0 0 0 0 0 0 {t} 0 0 0 0 0 0 0\n"  # noqa: E731
        (self.proc / "net/dev").write_text("a\nb\n" + nic("lo", 10**9, 0) + nic("docker0", 10**9, 0) + nic("ens192", self.rx, self.tx))
        disk = lambda n, r: f"8 0 {n} 1 0 {r // 512} 0 1 0 0 0 0 0 0\n"  # noqa: E731
        (self.proc / "diskstats").write_text("".join(disk(d, self.rd) + disk(d + "1", self.rd) for d in self.disks) + disk("dm-0", 10**9))
        (self.proc / "77").mkdir(exist_ok=True)
        (self.proc / "77/stat").write_text(f"77 (a) b) S 1 1 1 0 0 0 0 0 0 0 {self.own} 0 0 0 0")
        (self.proc / "77/statm").write_text("5000 3000 1000 0 0 0 0")


class Engine:
    def __init__(self, db):
        self.db, self.stop = db, threading.Event()


@pytest.fixture
def box(tmp_path, monkeypatch):
    k, clock = Fake(tmp_path), [1000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda p: k.usage)
    k.usage = type("U", (), {"free": 30 * 10**9, "total": 40 * 10**9})
    k.m = mod.Machine(Engine(Database(tmp_path / "db", bytes(32))), tmp_path, k.proc, k.net)
    k.clock, k.path = clock, tmp_path

    def step(now=None, secs=5, **up):
        for n, v in up.items():
            setattr(k, n, v if n in ("free", "disks") else getattr(k, n) + v)
        k.write()
        clock[0] += secs
        return k.m.look(now or time.time())

    k.step = step
    return k


def test_measuring(box):
    assert box.m.look(time.time()) is None, "one look tells nothing about speed"
    x = box.step(busy=300, idle=600, wait=100, rx=50_000_000, tx=5_000_000, rd=10_240_000, own=200)
    assert round(x["cpu"]) == 30, "waiting for a disk is not work"
    assert (x["rx"], x["tx"]) == (10_000_000, 1_000_000), "only the real network card"
    assert x["rd"] == 2_048_000 and x["mem"] == 2 * GB and x["total"] == 8 * GB, "partitions do not count twice"
    assert round(x["own_cpu"]) == 20 and x["own_mem"] == 2000 * os.sysconf("SC_PAGE_SIZE")
    # A disk that is attached in between starts with what it did before: that is not speed.
    assert box.step(busy=1, idle=99, disks=["sda", "sdb"], rd=5120)["rd"] == 1024
    box.busy = box.idle = box.wait = 0
    assert box.step() is None, "counters that start again"


def test_every_minute_is_kept(box):
    box.m.look(0)
    start = int(time.time() // 60 - 30) * 60
    for i in range(36):  # three minutes
        box.m.keep(box.step(start + i * 5, busy=90 if i == 3 else 10, idle=10 if i == 3 else 90))
    db = box.m.db
    rows = db.q("SELECT * FROM load ORDER BY ts")
    assert [r["ts"] for r in rows] == [start, start + 60]
    assert 16 < rows[0]["cpu"] < 17 and rows[0]["peak"] == 90
    db.x("INSERT INTO runs(title,status,started,ended) VALUES('Nightly','success',?,?)", start, start + 60)
    for span in ("hour", "day", "week", "month"):
        r = box.m.report(span)
        assert r["ran"] == [["Nightly", start, start + 60]] and max(p["peak"] for p in r["points"]) == 90, span
    assert not box.m.report("live")["points"], "half an hour old"
    box.step(busy=1, idle=1)
    assert box.m.report("live")["points"]
    db.x("INSERT INTO load(ts,cpu) VALUES(5,1)")
    box.m.keep(box.step(start + 7200, busy=1, idle=1))
    assert not db.q("SELECT 1 FROM load WHERE ts=5"), "older than a month"


def test_advice(box):
    box.m.look(0)
    box.step(busy=1, idle=99)
    now = time.time()
    assert box.m.advice(now) == [], "too early to say"

    def fill(cpu, mem, n):
        box.m.db.x("DELETE FROM load")
        for i in range(1500):
            box.m.db.x("INSERT INTO load(ts,cpu,mem) VALUES(?,?,?)", int(now // 60 - i) * 60, cpu if i < n else 5, mem if i < n else GB)
        return [a["what"] for a in box.m.advice(now)]

    assert fill(5, GB, 0) == ["This server is large enough."]
    assert fill(97, GB, 40) == ["The processor was the limit."]
    assert fill(5, 7.8 * GB, 20) == ["Memory was short."]
    box.usage.free = 10**9
    assert fill(5, GB, 0) == ["The system disk is nearly full."]


def test_a_full_disk_or_memory_is_told_once(box, monkeypatch):
    sent, done = [], threading.Event()
    monkeypatch.setattr(alerts, "send", lambda db, m, before="": sent.append((m["status"], m["title"])) or done.set() or [])

    def warn(now, wait=False):
        done.clear()
        box.m.warn(box.m.live[-1], now)
        assert done.wait(5 if wait else 0.05) == wait

    box.m.look(0)
    box.step(busy=1, idle=9)
    warn(0)
    box.usage.free = 3 * 10**9
    warn(5, True)
    warn(10)
    box.usage.free = 5 * 10**9
    warn(15)
    box.usage.free = 30 * 10**9
    warn(20, True)
    assert [s for s, _ in sent] == ["warning", "recovered"] and "system disk is nearly full" in sent[0][1]
    sent.clear()
    box.step(busy=1, idle=9, free=GB // 2)
    warn(100)
    warn(500)
    warn(701, True)
    box.step(busy=1, idle=9, free=4 * GB)
    warn(710, True)
    assert [s for s, _ in sent] == ["warning", "recovered"] and "memory is short" in sent[0][1]
