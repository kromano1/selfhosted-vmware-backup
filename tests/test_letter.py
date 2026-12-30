"""The email after a job: one sentence, the numbers, what needs attention with its last good backup, and every machine."""

import html
import re
import time

import pytest

from vmbackup import alerts, letter, report
from vmbackup.db import Database
from vmbackup.vsphere import VSphereError

DAY = 86400


@pytest.fixture
def sent(env, monkeypatch):
    got = []
    monkeypatch.setattr(alerts, "send", lambda db, m, before="", only=None: got.append(m) or [])
    return got


def finish(env, status, items=(), error="", kind="backup", repo=True):
    e = env.engine
    run = e.external_run(kind, "Nightly", "alex")
    run.stats["items"] = [dict(i) for i in items]
    run.stats["read"], run.stats["stored"] = (sum(i.get(k, 0) for i in items) for k in ("read", "stored"))
    if repo:
        run.repo, run.stats["repo"] = env.db.one("SELECT id FROM repos")["id"], "NAS"
    env.db.x("UPDATE runs SET started=?, status=?, ended=? WHERE id=?", time.time() - 754, status, time.time(), run.id)
    e.active.pop(run.id, None)
    e.notify(kind, "Nightly", status, error, run)


def ok(name, **kw):
    return {"name": name, "key": name, "status": "success", "read": 4e9, "stored": 1e9, "seconds": 95, "incremental": True, **kw}


def no(name, why="No space <here>"):
    return {"name": name, "key": name, "status": "failed", "error": why}


def words(page):
    return html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<style>.*?</style>", "", page)))


def test_a_success(env, sent):
    finish(env, "success", [ok("web"), ok("sql", incremental=False)])
    m = sent[0]
    page = letter.page(m, "Success")
    t = words(page)
    assert m["mail"]["verdict"] == "Both machines were backed up." and "Needs attention" not in t
    for x in ("2 of 2", "8.0 GB", "2.0 GB", "12 min 34 s", "Incremental", "Full", "1 min 35 s", "Average speed", "NAS, "):
        assert x in t, x
    assert "#27704a" in page and "http" not in page
    assert "sql: Success, Full, 4.0 GB read, 1.0 GB new data, 1 min 35 s" in letter.text(m)


def test_a_failure_leads_with_what_failed(env, sent, monkeypatch):
    now = time.time()
    made = [now - 3 * DAY, now - DAY, now - 5]
    monkeypatch.setattr(env.engine, "points", lambda r: [{"vm_key": "files", "created": t} for t in made])
    warned = {**ok("aaa"), "status": "warning", "error": "No tools"}
    finish(env, "failed", [ok("web"), warned, no("files"), no("m1", "Away"), no("m2", "Away")])
    m = sent[0]
    i = m["mail"]["issues"]
    assert m["mail"]["verdict"] == "3 of 5 machines were not backed up. The other 2 were."
    assert [(x["name"], x["why"], x["tone"]) for x in i] == [
        ("2 machines", "Away", "bad"), ("files", "No space <here>", "bad"), ("aaa", "No tools", "warn")]  # fmt: skip
    assert i[0]["notes"] == ["m1: no good backup yet", "m2: no good backup yet"]
    assert i[1]["notes"] == [f"Last good backup {letter.when(now - DAY)}"], "not what this run left behind"
    assert [r[0] for r in m["mail"]["tables"][0]["rows"]] == ["files", "m1", "m2", "aaa", "web"], "failures first"
    page = letter.page(m, "Failed")
    assert "No space &lt;here&gt;" in page and "<here>" not in page and "#c0362c" in page


def test_the_storage_is_away(env, sent, monkeypatch):
    rid = env.db.one("SELECT id FROM repos")["id"]
    env.db.set_setting(f"newest:{rid}", {"files": {"created": 1_700_000_000}})

    def away(*a):
        raise VSphereError("gone")

    monkeypatch.setattr(env.engine, "usage", away)
    finish(env, "failed", [no("files")])
    m = sent[0]["mail"]
    assert m["verdict"] == "files was not backed up." and letter.when(1_700_000_000) in m["issues"][0]["notes"][0]
    finish(env, "failed", error="The repository NAS is not available", repo=False)
    m = sent[1]
    assert m["mail"]["verdict"] == "The job could not run, so nothing was backed up." and m["mail"]["issues"][0]["name"] == "The whole job"
    assert "Machines" not in words(letter.page(m, "Failed"))


@pytest.mark.parametrize(("status", "items", "want"), [
    ("warning", [ok("a"), {**ok("b"), "status": "warning"}], "Both machines were backed up, 1 with a warning."),
    ("success", [ok("a")], "a was backed up."),
    ("failed", [no("a"), no("b")], "None of the 2 machines were backed up."),
    ("failed", [ok("a"), {**no("b"), "point": "x"}], "1 of 2 machines had a problem."),
    ("cancelled", [ok("a"), {"name": "b", "status": "cancelled"}], "It was stopped. 1 of 2 machines was backed up."),
])  # fmt: skip
def test_the_one_sentence(env, sent, status, items, want):
    finish(env, status, items)
    assert sent[0]["mail"]["verdict"] == want


def test_other_tasks_and_after_a_problem(env, sent):
    finish(env, "failed", error="Two files are damaged", kind="verify")
    assert sent[0]["mail"]["verdict"] == "It did not finish." and sent[0]["mail"]["issues"][0]["why"] == "Two files are damaged"
    finish(env, "success", kind="verify")
    assert sent[1]["status"] == "recovered" and sent[1]["mail"]["verdict"].endswith("The run before this one did not.")
    assert ["Task", "Check"] in sent[1]["mail"]["facts"]


def test_gmail_does_not_cut_it_off(env, sent):
    many = [ok(f"a-long-machine-name-{n:03}.corp.example.lan") for n in range(150)]
    finish(env, "failed", many + [no(f"x{n}", f"Reason {n}" * 40) for n in range(40)])
    page = letter.page(sent[0], "Failed")
    assert len(page.encode()) < 100_000 and "And 90 more" in page and "more problems" in page


def test_the_summary(env, sent):
    rows, mail = [], {}
    title, text = report.summary(env.engine, 1, rows, mail)
    m = alerts.message(title, "summary", text.split("\n"), tone=report.tone(title), rows=rows, mail=mail)
    t = words(letter.page(m, "Summary"))
    assert "Repositories" in t and "Machines" in t and rows[1][0] in t and mail["verdict"] in t
    assert mail["verdict"] in letter.text(m)
    short = alerts.message("The main internet line is back", "recovered", ["It is up.", "", "Copies:", "- one", "- two"])
    page = letter.page(short, "Works again")
    assert page.count("<li") == 2 and ">Copies</h2>" in page


def test_the_link(tmp_path):
    db = Database(tmp_path / "x.db", b"k" * 32)
    alerts.seen_at(db, "backup.example.lan")
    alerts.seen_at(db, "other.example.lan")
    assert alerts.address(db) == "https://backup.example.lan/#activity"
    alerts.seen_at(db, 'x"><b', sure=True)
    alerts.seen_at(db, "other.example.lan:8443", sure=True)
    assert alerts.address(db) == "https://other.example.lan:8443/#activity"
    alerts.seen_at(db, "192.0.2.7", sure=True)
    assert alerts.address(db) == ""
