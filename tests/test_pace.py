"""Speed and time left, with a clock that the test moves."""

import pytest

from vmbackup import engine as eng
from vmbackup.db import Database

MB = 10**6


@pytest.fixture
def run(tmp_path, monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(eng.time, "monotonic", lambda: t[0])
    r = eng.Run(Database(tmp_path / "db", b"k" * 32), 1)

    def go(seconds, speed):
        for _ in range(int(seconds * 4)):
            t[0] += 0.25
            r.bump(done=int(speed / 4)) if speed else None

    r.go = go
    return r


def test_steady_work(run):
    run.go(30, 0)  # the snapshot: nothing moves, and it must not count against the speed
    assert run.pace()["speed"] is None
    run.bump(total=10_000 * MB)
    run.go(2, 100 * MB)
    assert run.pace()["speed"] is None, "too early to say"
    run.go(18, 100 * MB)
    p = run.pace()
    assert p["speed"] == pytest.approx(100 * MB, rel=0.05) and p["left"] == pytest.approx(80, rel=0.05) and not p["more"]


def test_speed_follows_changes_and_a_stall_shows_as_one(run):
    run.bump(total=100_000 * MB)
    run.go(60, 200 * MB)
    run.go(12, 50 * MB)
    p = run.pace()
    assert p["speed"] == pytest.approx(50 * MB, rel=0.1)
    assert p["left"] < (100_000 - 12_600) / 50, "the estimate moves more slowly than the speed"
    run.go(20, 0)
    assert run.pace()["speed"] == 0
    assert len(run._marks) < 100


def test_what_is_still_to_come_is_said(run):
    run.pending = {"a": 0, "b": 1}
    run.bump(total=1000 * MB)
    run.go(5, 100 * MB)
    assert run.pace()["more"] is True
    run.pending.clear()
    assert run.pace()["more"] is False


def test_work_measured_in_percent_has_no_speed(run):
    run.bump(total=100)
    run.go(10, 8)
    assert run.pace() == {"speed": None, "left": None, "more": False}


def test_each_step_has_its_own_bar(run):
    run.phase("Checking", 1000 * MB, 1, 2)
    run.go(10, 100 * MB)
    run.phase("Writing", 500 * MB, 2, 2)
    assert run.stats["done"] == 0 and run.stats["work"] == pytest.approx(1000 * MB, rel=0.05) and run.stats["step"] == 2
    assert run.pace()["speed"] is None, "the speed of the first step says nothing about the second"
    run.go(5, 50 * MB)
    p = run.pace()
    assert p["speed"] == pytest.approx(50 * MB, rel=0.1) and p["left"] == pytest.approx(5, abs=1)


def test_a_speed_that_was_measured_elsewhere(run):
    run.phase("Moving", 1000 * MB)
    for i in range(20):
        run.go(1, 0)
        run.at(i * 10 * MB, 123.0)
    p = run.pace()
    assert p["speed"] == 123 and p["left"] == pytest.approx(81, rel=0.1)


def test_unknown_size_still_has_a_speed(run):
    run.go(20, 10 * MB)
    p = run.pace()
    assert p["speed"] == pytest.approx(10 * MB, rel=0.1) and p["left"] is None


def test_a_machine_keeps_its_own_count(run):
    a, b = {"name": "a"}, {"name": "b"}
    eng.Part(run, a).bump(done=5, total=10)
    eng.Part(run, b).bump(done=1)
    eng.Part(run, a).now("Reading Hard disk 1")
    assert (a["done"], b["done"], run.stats["done"]) == (5, 1, 6)
    assert a["now"] == "Reading Hard disk 1" and run.stats["now"] == "a: Reading Hard disk 1"
