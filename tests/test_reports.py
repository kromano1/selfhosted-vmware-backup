"""Reports that somebody asks for, on the page and as files."""

import csv
import io
import json
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime

import pytest
from test_api import add_user, world  # noqa: F401
from test_vcenter_check import client  # noqa: F401

from vmbackup import reports

ALL = "&".join(f"parts={p}" for p in reports.PARTS)
YEAR = 400 * 86400


@pytest.fixture
def past(env):
    """Made-up runs: good ones, one with a failure in it, a job that broke, a restore, and a run of last year."""
    now = time.time()
    env.db.x("DELETE FROM runs")

    def run(kind, title, status, ago, items=(), error="", user="alex"):
        env.db.x("INSERT INTO runs(kind,title,status,started,ended,user,stats,error) VALUES(?,?,?,?,?,?,?,?)", kind, title, status,
                 now - ago, now - ago + 600, user, json.dumps({"items": list(items), "repo": "NAS"}), error)  # fmt: skip

    ok = {"status": "success", "seconds": 90, "read": 5e9, "stored": 1.5e9, "incremental": True}
    broken = {"name": "db<01>", "status": "failed", "error": "No space & no luck"}
    run("backup", "Nightly", "success", 6, [{"name": "web01", **ok}, {"name": "=cmd()", **ok}])
    run("backup", "Nightly", "failed", 12, [{"name": "web01", **ok}, broken])
    run("backup", "Weekly", "failed", 18, error="vCenter did not answer")
    run("restore", "Restore web01", "success", 20, user="sam")
    run("offsite", "Copy NAS", "warning", 22, error="It was slow")
    run("backup", "Nightly", "success", YEAR, [{"name": "web01", **ok}])
    return env


def part(r, name):
    return next(p for p in r["parts"] if p["id"] == name)


def test_the_page(client, past):  # noqa: F811
    r = client("GET", f"/api/report?{ALL}&period=7")
    assert [p["id"] for p in r["parts"]] == list(reports.PARTS)
    facts = dict(part(r, "overview")["facts"])
    assert facts["Backups made"] == "3" and facts["Backups failed"] == "2" and facts["Success rate"] == "60%" and facts["Restores"] == "1"
    assert facts["Newly stored"] == "4.5 GB"
    b = part(r, "backups")
    assert b["count"] == 5 and b["rows"][0][2:7] == ["Success", "Incremental", "1 min 30 s", "5.0 GB", "1.5 GB"]
    looks = {(row[0], tone) for row, tone in zip(b["rows"], b["tones"], strict=True)}
    assert looks == {("db<01>", "bad"), ("web01", "good"), ("The whole job", "bad"), ("=cmd()", "good")}
    assert [row[4] for row in part(r, "problems")["rows"]] == ["No space & no luck", "vCenter did not answer", "It was slow"]
    assert [row[1:4] for row in part(r, "restores")["rows"]] == [["Restore web01", "Restore", "sam"]]
    names = {v["name"] for v in client("GET", "/api/vms")}
    assert {row[0] for row in part(r, "machines")["rows"]} == names and names
    assert part(r, "storage")["rows"] and part(r, "audit")["rows"] and "complete" in part(r, "audit")["lines"][0]


def test_only_some_machines_and_parts(client, past):  # noqa: F811
    r = client("GET", "/api/report?parts=backups&parts=overview&period=7&name=WEB")
    assert [p["id"] for p in r["parts"]] == ["overview", "backups"] and r["name"] == "WEB"
    assert {row[0] for row in part(r, "backups")["rows"]} == {"web01"} and dict(part(r, "overview")["facts"])["Success rate"] == "100%"


def test_files(client, past):  # noqa: F811
    page = client("GET", f"/api/report?{ALL}&form=html").text
    assert "db&lt;01&gt;" in page and "db<01>" not in page and "No space &amp; no luck" in page
    assert "<script" not in page and "://" not in page  # nothing runs, and nothing comes from elsewhere
    rows = list(csv.reader(io.StringIO(client("GET", "/api/report?parts=backups&form=csv").content.decode("utf-8-sig"))))
    assert rows[0][0] == "Machine" and rows[0][5] == "Read, bytes" and len(rows) == 6
    assert {x[0] for x in rows} >= {"'=cmd()", "db<01>"} and rows[1][5] == "5000000000"
    r = client("GET", f"/api/report?{ALL}&form=xlsx")
    assert "backup-report-" in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        trees = {n: ET.fromstring(z.read(n)) for n in z.namelist()}  # every file in it is well-formed
    ns = {"m": reports.MAIN}
    assert [s.get("name") for s in trees["xl/workbook.xml"].findall(".//m:sheet", ns)] == list(reports.PARTS.values())
    third = trees["xl/worksheets/sheet3.xml"]
    day = float(third.findall(".//m:row", ns)[1].findall("m:c", ns)[1].find("m:v", ns).text)
    assert abs((datetime.now() - datetime(1899, 12, 30)).total_seconds() / 86400 - day) < 0.05
    assert not third.findall(".//m:f", ns)  # nothing is a formula
    log = past.db.one("SELECT detail FROM audit WHERE action='report downloaded' ORDER BY id DESC")
    assert log["detail"].startswith("xlsx, overview, machines")


def test_periods():
    now = datetime(2027, 1, 15, 13, 30).timestamp()

    def days(*a):
        return tuple(datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") for t in reports.period(*a, now=now))

    assert days("1") == ("2027-01-15 00:00", "2027-01-15 13:30") and days("7")[0] == "2027-01-09 00:00"
    assert days("month") == ("2026-12-01 00:00", "2027-01-01 00:00")
    assert days("dates", "2026-12-30", "2026-12-31") == ("2026-12-30 00:00", "2027-01-01 00:00")
    assert days("dates", "2027-01-15", "2027-01-15")[1] == "2027-01-15 13:30"
    for a in (("", ""), ("2027-01-02", "2027-01-01"), ("x", "y")):
        with pytest.raises(reports.ReportError):
            reports.period("dates", *a)


def test_who_may_ask_for_what(world):  # noqa: F811
    a = world[3]
    a.enrol()
    v = add_user(world, "vera", "viewer")
    v("GET", "/api/report?parts=audit&parts=overview", status=403)
    assert v("GET", "/api/report?parts=overview&parts=storage")["by"] == "vera"
    a("GET", "/api/report?parts=audit")
    a("GET", "/api/report?parts=nonsense", status=422)
    a("GET", "/api/report?parts=overview&period=dates", status=400)


def test_a_report_without_vcenter(env, past, monkeypatch):
    def down(*a):
        raise RuntimeError("no route to host")

    monkeypatch.setattr("vmbackup.watch.coverage", down)
    r = reports.build(env.engine, ["overview", "machines", "backups"], time.time() - 900, time.time())
    assert "no route to host" in str(part(r, "overview")["lines"]) and "no route to host" in part(r, "machines")["lines"][0]
    assert len(part(r, "backups")["rows"]) == 5
