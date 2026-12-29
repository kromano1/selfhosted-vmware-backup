import errno
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import pyotp
import pytest
from fastapi.testclient import TestClient

from vmbackup import update
from vmbackup.api import create_app
from vmbackup.db import Database
from vmbackup.engine import Engine, EngineError

PW = "Tr0ub4dor&3-long-enough"


class Client:
    """A browser-like client that also knows how to prove who it is."""

    def __init__(self, app):
        self.c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
        self.h = {"X-Requested-With": "vmbackup"}
        self.secret = None
        self.pw = PW
        self.clock = 0

    def __call__(self, method, path, body=None, status=200, **kw):
        r = self.c.request(method, path, json=body, headers={**self.h, **kw.pop("headers", {})}, **kw)
        assert r.status_code == status, (r.status_code, r.text)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    def code(self, db):
        db.x("UPDATE users SET totp_last=0")  # tests cannot wait 30 seconds between codes
        return pyotp.TOTP(self.secret).now()

    def proof(self, db):
        return {"password": self.pw, "code": self.code(db)}

    def enrol(self):
        self.secret = self("POST", "/api/me/mfa/begin", {"proof": {"password": self.pw}})["secret"]
        return self("POST", "/api/me/mfa/finish", {"code": pyotp.TOTP(self.secret).now()})["recovery"]


@pytest.fixture
def world(tmp_path):
    db = Database(tmp_path / "s" / "db", secrets.token_bytes(32))
    engine = Engine(db, tmp_path / "s")
    token = tmp_path / "s" / "setup-code"
    token.write_text("setupsetup")
    app = create_app(db, engine, token, "ab" * 32)
    a = Client(app)
    a("POST", "/api/setup", {"token": "wrong", "name": "alex", "password": PW}, 403)
    a("POST", "/api/setup", {"token": "setupsetup", "name": "alex", "password": "short"}, 400)
    a("POST", "/api/setup", {"token": "setupsetup", "name": "alex", "password": "q7-Lw2xVz"}, 400)  # nine characters
    a("POST", "/api/setup", {"token": "setupsetup", "name": "alex", "password": PW})
    a("POST", "/api/setup", {"token": "setupsetup", "name": "x", "password": PW}, 409)
    a("POST", "/api/login", {"name": "alex", "password": PW})
    yield app, db, engine, a, tmp_path
    engine.stop.set()


def add_user(world, name, role):
    app, db, _, a, _ = world
    first = "a-temporary-Password-1"
    a("POST", "/api/users", {"name": name, "role": role, "password": first, "proof": a.proof(db)})
    c = Client(app)
    c("POST", "/api/login", {"name": name, "password": first})
    assert c("GET", "/api/jobs", status=403)["code"] == "must_change"
    c("POST", "/api/me/password", {"old": first, "new": PW + "-new"})
    c.pw = PW + "-new"
    c.enrol()
    return c


def test_mfa_is_optional(world):
    app, db, _, a, _ = world
    a("GET", "/api/jobs")
    me = a("GET", "/api/me")
    assert not me["mfa"] and not me["need_mfa"] and not me["mfa_required"]
    assert a("GET", "/api/settings")["require_mfa"] is False
    a("PUT", "/api/settings", {"proof": {"password": "wrong"}}, 403)  # sensitive changes still ask for the password
    a("PUT", "/api/settings", {"proof": {"password": PW}})
    a.enrol()
    a("PUT", "/api/settings", {"proof": {"password": PW}}, 403)  # and for a code from those who use one
    a("POST", "/api/me/mfa/off", {"proof": {"password": PW}}, 403)
    a("POST", "/api/me/mfa/off", {"proof": a.proof(db)})
    b = Client(app)
    b("POST", "/api/login", {"name": "alex", "password": PW})
    a.enrol()
    a("PUT", "/api/settings", {"proof": a.proof(db), "require_mfa": True})
    a("POST", "/api/me/mfa/off", {"proof": a.proof(db)}, 409)


def test_mfa_can_be_required_and_codes_work_once(world):
    app, db, _, a, _ = world
    db.set_setting("require_mfa", True)
    assert a("GET", "/api/jobs", status=403)["code"] == "need_mfa"
    recovery = a.enrol()
    a("GET", "/api/jobs")
    b = Client(app)
    assert b("POST", "/api/login", {"name": "alex", "password": PW}, 401)["code"] == "need_code"
    code = a.code(db)
    b("POST", "/api/login", {"name": "alex", "password": PW, "code": code})
    b("POST", "/api/login", {"name": "alex", "password": PW, "code": code}, 401)
    b("POST", "/api/login", {"name": "alex", "password": PW, "code": recovery[0]})
    b("POST", "/api/login", {"name": "alex", "password": PW, "code": recovery[0]}, 401)


def test_brute_force_is_slowed(world):
    app, *_ = world
    c = Client(app)
    for _ in range(5):
        c("POST", "/api/login", {"name": "alex", "password": "nope"}, 401)
    c("POST", "/api/login", {"name": "alex", "password": PW}, 429)


def test_cross_site_requests_and_headers(world):
    _, _, _, a, _ = world
    a.enrol()
    r = a.c.post("/api/logout")
    assert r.status_code == 403, "a cookie alone is not enough to change anything"
    r = a.c.get("/")
    assert "default-src 'none'" in r.headers["content-security-policy"] and r.headers["x-frame-options"] == "DENY"
    cookie = a.c.post("/api/login", json={"name": "alex", "password": "x"}).headers.get("set-cookie", "")
    assert "vmbackup" not in cookie
    assert a.c.get("/docs").status_code == 404 and a.c.get("/openapi.json").status_code == 404
    assert a.c.get("/static/../api.py").status_code == 404


def test_every_route_needs_sign_in(world):
    app, *_ = world
    c = Client(app)
    open_routes = {"/", "/api/status", "/api/setup", "/api/login"}
    seen = 0
    for r in app.routes:
        path = getattr(r, "path", "")
        if path in open_routes or path.startswith(("/static", "/health/")):
            continue
        for m in getattr(r, "methods", None) or ():
            if m == "HEAD":
                continue
            url = path
            for k in ("{aid}", "{uid}", "{vid}", "{rid}", "{jid}", "{cid}", "{vol}", "{n}"):
                url = url.replace(k, "1")
            url = url.replace("{decision}", "approve").replace("{kind}", "sql").replace("{sid}", "x").replace("{name}", "x")
            url = url.replace("{pid}", "x")
            got = c.c.request(m, url, headers=c.h).status_code
            assert got in (401, 422, 429), (m, path, got)
            if got == 422:  # body checked first; prove that a session is still demanded by the dependency list
                assert any("check" in str(d.call) or "partial" in str(d.call) or "agent" in str(d.call)
                           for d in r.dependant.dependencies), path  # fmt: skip
            seen += 1
    assert seen > 55


def test_roles(world):
    _, db, _, a, tmp = world
    a.enrol()
    v, o = add_user(world, "vera", "viewer"), add_user(world, "otto", "operator")
    v("GET", "/api/jobs")
    v("POST", "/api/jobs/1/run", status=403)
    v("GET", "/api/users", status=403)
    v("GET", "/api/audit", status=403)
    o("POST", "/api/browse", {"repo": 1, "vm_key": "x", "point": "y"}, 403)
    o("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "x" * 20}, 403)


def test_repository_secrets_and_step_up(world):
    _, db, _, a, tmp = world
    a.enrol()
    phrase = "a very secret passphrase"
    a("POST", "/api/repos", {"name": "r", "path": "/etc/x", "passphrase": phrase}, 409)
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": phrase})["id"]
    assert a("GET", "/api/repos")[0]["points"] == 0
    assert a("GET", "/api/repos")[0]["system_disk"] is (tmp.stat().st_dev == Path("/").stat().st_dev)
    for code, says in ((errno.EACCES, "sudo install -d -o vmbackup"), (errno.EROFS, "only write under /mnt")):
        with mock.patch("vmbackup.api.Repository.create", side_effect=OSError(code, "no")):
            assert says in a("POST", "/api/repos", {"name": "z", "path": "/mnt/z y", "passphrase": phrase}, 409)["error"]
    a("POST", "/api/creds", {"name": "c", "user": "svc", "password": "hunter2hunter2"})
    raw = b"".join(p.read_bytes() for p in (tmp / "s").glob("db*"))
    assert phrase.encode() not in raw and b"hunter2" not in raw and PW.encode() not in raw
    assert "hunter2" not in json.dumps(a("GET", "/api/creds"))
    a("POST", f"/api/repos/{rid}/delete", {"proof": {"password": "wrong", "code": ""}}, 403)
    a("POST", f"/api/repos/{rid}/delete", {"proof": a.proof(db)})
    assert (tmp / "r" / "vmbackup-repo.json").exists(), "removing a repository never deletes its data"


def test_the_nas_can_be_left_to_compress(world):
    _, db, engine, a, tmp = world
    a.enrol()
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "x" * 20})["id"]
    asked = "Backups are encrypted before they reach the storage"
    ok = lambda: next(r["ok"] for r in a("GET", "/api/checkup") if r["name"] == asked)  # noqa: E731
    assert a("GET", "/api/repos")[0]["nas"] is False, "this server does it, unless it is told not to"
    assert ok()
    a("PUT", f"/api/repos/{rid}/nas", {"on": True, "proof": {"password": "wrong", "code": ""}}, 403)
    assert not engine.repo(rid).plain
    a("PUT", f"/api/repos/{rid}/nas", {"on": True, "proof": a.proof(db)})
    engine.close_repo(rid)
    assert engine.repo(rid).plain and a("GET", "/api/repos")[0]["nas"] and not ok()
    a("PUT", f"/api/repos/{rid}/nas", {"on": False})
    assert not engine.repo(rid).plain and ok()
    new = a("POST", "/api/repos", {"name": "n", "path": str(tmp / "n"), "nas": True})["id"]
    assert engine.repo(new).plain
    a("POST", f"/api/repos/{new}/delete", {"proof": a.proof(db)})
    assert db.setting(f"nas:{new}") is None, "a later repository must not inherit it"


def test_the_log_of_a_run_is_read_in_pieces_and_as_a_file(world):
    _, db, _, a, _ = world
    a.enrol()
    n = db.x("INSERT INTO runs(kind,title,status,started,ended,user,error,stats) "
             "VALUES('backup','My: job/1','failed',1e9,1e9+75,'scheduler','x',?)",
             json.dumps({"items": [{"name": "vm-1", "status": "failed", "error": "it broke"}]}))  # fmt: skip
    for i, lv in enumerate(("info", "detail", "error")):
        db.x("INSERT INTO runlog VALUES(?,?,?,?)", n, 1e9 + i, lv, f"line {i}")
    log = a("GET", f"/api/runs/{n}")["log"]
    assert [x["msg"] for x in log] == ["line 0", "line 1", "line 2"]
    assert [x["msg"] for x in a("GET", f"/api/runs/{n}?after={log[1]['n']}")["log"]] == ["line 2"]
    r = a.c.get(f"/api/runs/{n}/log")
    assert r.status_code == 200 and "attachment; filename=\"My-job-1-2001-09-" in r.headers["content-disposition"]
    assert "vm-1: failed, it broke" in r.text and "detail   line 1" in r.text and "took 1 min 15 s" in r.text
    a("GET", "/api/runs/99999", status=404)
    assert a.c.get("/api/runs/99999/log").status_code == 404


def test_the_old_port_can_be_given_up(world):
    from vmbackup import ports

    _, db, engine, a, _ = world
    a.enrol()
    assert a("GET", "/api/settings")["old_port"] is None, "a new server has nothing to give up"
    engine.ports, was = (443, ports.OLD), engine.ports
    db.set_setting("old_port", True)
    s = a("GET", "/api/settings")
    del s["monitor"]
    assert s["old_port"] is True
    base = a.c.base_url
    try:
        a.c.base_url = f"https://testserver:{ports.OLD}"
        assert a.c.get("/").status_code == 200
        db.set_setting("old_port", False)
        assert a.c.get("/").status_code == 421
        a.c.base_url = base
        a("PUT", "/api/settings", {**s, "proof": a.proof(db)})
        assert db.setting("old_port") is True
        a("PUT", "/api/settings", {**s, "old_port": None, "proof": a.proof(db)})
        assert db.setting("old_port") is True, "a client that does not know it leaves it alone"
    finally:
        a.c.base_url, engine.ports = base, was


def test_runs_can_be_narrowed_down(world):
    _, db, _, a, _ = world
    a.enrol()
    for job, at in ((1, 100), (1, 200), (2, 200)):
        db.x("INSERT INTO runs(job,kind,title,status,started,stats) VALUES(?,'backup','x','success',?,'{}')", job, at)
    got = lambda q: [(r["job"], r["started"]) for r in a("GET", f"/api/runs?{q}") if r["started"] < 1000]  # noqa: E731
    assert got("job=1") == [(1, 200), (1, 100)]
    assert got("since=150") == [(2, 200), (1, 200)]
    assert got("since=100&until=200") == [(1, 100)]


def test_the_site_name_is_kept(world):
    _, db, _, a, tmp = world
    a.enrol()
    s = a("GET", "/api/settings")
    del s["monitor"]
    assert s["site"], "the machine's name stands in until somebody chooses one"
    a("PUT", "/api/settings", {**s, "site": " Main office ", "proof": a.proof(db)})
    assert a("GET", "/api/settings")["site"] == "Main office"
    del s["site"]
    a("PUT", "/api/settings", {**s, "proof": a.proof(db)})
    assert a("GET", "/api/settings")["site"] == "Main office", "a client that does not know it leaves it alone"
    a("PUT", "/api/settings", {**s, "site": "", "proof": a.proof(db)})
    assert a("GET", "/api/settings")["site"] == ""
    a("PUT", "/api/settings", {**s, "site": "a/b", "proof": a.proof(db)}, 422)


def test_schedules_follow_the_chosen_time_zone(world):
    from vmbackup import clock

    _, db, engine, a, tmp = world
    a.enrol()
    before = os.environ.get("TZ")

    def put(zone, status=200):
        return a("PUT", "/api/clock", {"zone": zone, "proof": a.proof(db)}, status)

    def job(name, **plan):
        return db.x("INSERT INTO jobs(name,enabled,spec,next_run) VALUES(?,1,?,?)", name, json.dumps({"schedule": plan}), 5.0)

    def tokyo(t):
        return time.strftime("%H:%M", time.gmtime(t + 9 * 3600))

    try:
        put("Mars/Olympus", 400)
        assert put("UTC")["offset"] == 0 and a("GET", "/api/me")["clock"]["zone"] == "UTC"
        daily, every = job("daily", type="daily", time="07:15"), job("every", type="interval", hours=6)
        cfg = {"enabled": True, "when": "daily", "time": "08:00", "from": "", "until": ""}
        db.set_setting("offsite:7", cfg)
        db.set_setting("offsite_next:7", 5.0)
        soon = time.time() + 11 * 3600  # hours that are not now, wherever in the day this test runs
        db.set_setting("offsite:8", {**cfg, "when": "after", "from": tokyo(soon), "until": tokyo(soon + 3600)})
        db.set_setting("offsite_next:8", 5.0)
        db.set_setting("offsite:9", {**cfg, "when": "after"})  # nothing is planned, and that stays so
        assert put("Asia/Tokyo")["offset"] == 540
        runs = {j["id"]: j["next_run"] for j in db.q("SELECT id,next_run FROM jobs")}
        assert tokyo(runs[daily]) == "07:15" and time.time() < runs[daily] < time.time() + 86401 and runs[every] == 5.0
        assert tokyo(db.setting("offsite_next:7")) == "08:00" and db.setting("offsite_next:9") is None
        assert tokyo(db.setting("offsite_next:8")) == tokyo(soon) and db.setting("offsite_next:8") > time.time()

        put("")
        assert "TZ" not in os.environ and a("GET", "/api/clock")["zone"] == clock.machine()
        db.set_setting("zone", "Gone/Nowhere")
        clock.apply(db)
        assert "TZ" not in os.environ, "a zone that this machine lacks counts as none, not silently as UTC"
        zones = a("GET", "/api/clock")["zones"]
        assert "America/New_York" in zones and "UTC" in zones and not [z for z in zones if z.startswith(("US/", "Etc/"))]
    finally:
        os.environ.pop("TZ", None)
        if before is not None:
            os.environ["TZ"] = before
        time.tzset()


def test_two_person_approval(world):
    _, db, _, a, tmp = world
    a.enrol()
    s = {"four_eyes": True}
    a("PUT", "/api/settings", {**s, "proof": a.proof(db)}, 409)
    b = add_user(world, "bea", "admin")
    a("PUT", "/api/settings", {**s, "proof": a.proof(db)})
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "x" * 20})["id"]
    w = a("POST", f"/api/repos/{rid}/delete", {"proof": a.proof(db)})["waiting"]
    assert len(a("GET", "/api/repos")) == 1
    a("POST", f"/api/approvals/{w}/approve", {"proof": a.proof(db)}, 403)
    b("POST", f"/api/approvals/{w}/approve", {"proof": b.proof(db)})
    assert a("GET", "/api/repos") == []
    b("POST", f"/api/approvals/{w}/approve", {"proof": b.proof(db)}, 404)
    a("PUT", "/api/settings", {"four_eyes": False, "proof": a.proof(db)})
    assert a("GET", "/api/settings")["four_eyes"], "turning approvals off needs approval too"


class Asked(list):
    offer = None


@pytest.fixture
def updater(tmp_path, monkeypatch):
    """Stands in for the root updater: records what the console asks for."""
    monkeypatch.setattr(update, "SOCKET", tmp_path / "up.sock")
    monkeypatch.setattr(update, "STATUS", tmp_path / "status.json")
    monkeypatch.setattr(update, "APP", tmp_path / "app.exe")
    monkeypatch.setattr(update, "_asked", 0.0)
    asked = Asked()
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(update.SOCKET))
    srv.listen()

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                asked.append(json.loads(c.recv(1024)))
                c.sendall(b'{"error": "Nope"}\n' if asked[-1]["version"] == "6.6.6" else b'{"ok": true}\n')

    threading.Thread(target=loop, daemon=True).start()
    asked.offer = lambda v: update.STATUS.write_text(json.dumps({"available": {"version": v}, "ready": True})) if v else None
    yield asked
    srv.close()


def test_update_from_the_console(world, updater):
    _, db, engine, a, _ = world
    a.enrol()
    go = "/api/update/install"
    a("POST", go, {"version": "9.0.0", "proof": a.proof(db)}, 409)  # nothing is on offer
    updater.offer("9.0.0")
    assert a("GET", "/api/me")["update"] == "9.0.0"
    a("POST", go, {"version": "9.0.0", "proof": {"password": a.pw}}, 403)
    a("POST", go, {"version": "9.0.0", "proof": {"password": "wrong", "code": a.code(db)}}, 403)
    a("POST", go, {"version": "9.0.0; id", "proof": a.proof(db)}, 422)
    run = engine.external_run("backup", "Nightly", "alex")
    assert "Nightly" in a("POST", go, {"version": "9.0.0", "proof": a.proof(db)}, 409)["error"]
    engine.active.pop(run.id)
    assert not updater, "nothing reached the updater yet"
    a("POST", go, {"version": "9.0.0", "proof": a.proof(db)})
    assert list(updater) == [{"op": "install", "version": "9.0.0"}]
    with pytest.raises(EngineError, match="being updated"):
        engine.start("backup", "x", "x", lambda r: None)
    update._asked = 0.0
    updater.offer("6.6.6")
    assert a("POST", go, {"version": "6.6.6", "proof": a.proof(db)}, 409)["error"] == "Nope"
    assert not update.running(), "a refused update must not block new jobs"
    for role in ("viewer", "operator", "restorer"):
        c = add_user(world, role, role)
        c("GET", "/api/update", status=403)
        c("POST", "/api/update/check", {}, 403)
        assert c("GET", "/api/me")["update"] == ""
        assert c("GET", "/api/app/windows")["version"] == ""
        c("GET", "/api/app/windows/file", status=404)
        update.APP.write_bytes(b"MZ")
        assert c("GET", "/api/app/windows/file").content == b"MZ" and len(c("GET", "/api/app/windows")["sha256"]) == 64
        update.APP.unlink()


def test_audit_log_detects_tampering(world):
    _, db, _, a, _ = world
    a.enrol()
    assert a("GET", "/api/audit")["check"]["ok"]
    db.x("UPDATE audit SET user='someone' WHERE id=2")
    assert a("GET", "/api/audit")["check"] == {"ok": False, "entries": 2, "broken_at": 2}
    db.x("DELETE FROM audit WHERE id>=2")
    assert not a("GET", "/api/audit")["check"]["ok"], "cutting off the end is noticed as well"


def test_bad_input(world):
    _, _, _, a, tmp = world
    a.enrol()
    a("POST", "/api/repos", {"name": "<script>", "path": str(tmp / "r"), "passphrase": "x" * 20}, 422)
    a("POST", "/api/repos", {"name": "r", "path": "relative", "passphrase": "x" * 20}, 422)
    a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "x" * 20, "extra": 1}, 422)


def test_settings_survive_a_new_server(world):
    _, db, engine, a, tmp = world
    from vmbackup.watch import load_settings, save_settings

    a.enrol()
    phrase = "a very secret passphrase"
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": phrase})["id"]
    a("POST", "/api/creds", {"name": "c", "user": "svc", "password": "hunter2hunter2"})
    save_settings(engine, rid)
    f = next((tmp / "r" / "settings").glob("*.json"))
    assert b"hunter2" not in f.read_bytes()
    new = Database(tmp / "n" / "db", secrets.token_bytes(32))
    load_settings(f, phrase, new)
    assert new.unseal(new.one("SELECT * FROM creds")["password"], "cred:1") == "hunter2hunter2"
    assert new.one("SELECT name FROM users")["name"] == "alex"


# ---------------------------------------------------------------------- the real agent, over real TLS


@pytest.fixture
def https(world):
    import socket

    import uvicorn

    from vmbackup.cli import fingerprint_of, make_certificate

    app, _, _, _, tmp = world
    make_certificate(tmp / "c.pem", tmp / "k.pem")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, port=port, ssl_certfile=tmp / "c.pem", ssl_keyfile=tmp / "k.pem", log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    yield f"https://127.0.0.1:{port}", fingerprint_of(tmp / "c.pem")
    srv.should_exit = True


def test_agent_protocol_end_to_end(world, https):
    """Drives the same requests as the Go agent, and restores what it sent."""
    import hashlib

    _, _, engine, a, tmp = world
    a.enrol()
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "x" * 20})["id"]
    t = a("POST", "/api/agents", {"name": "rdm-host", "repo": rid, "volumes": ["D:"]})
    other = a("POST", "/api/agents", {"name": "other", "repo": rid, "volumes": ["D:"]})
    h = {"Authorization": f"Bearer {t['token']}"}
    raw = {**h, "Content-Type": "application/octet-stream"}
    mb = 1 << 20
    data = [secrets.token_bytes(mb), bytes(mb), secrets.token_bytes(512)]
    info = {"os": "Test", "volumes": [{"id": "v", "name": "D:", "size": 2 * mb + 512}]}
    zero = bytes(32)

    def backup(send, blocks):
        s = a.c.post("/agent/v1/begin", json=info, headers=h).json()
        base = f"/agent/v1/runs/{s['run']}"
        for i in send:
            assert a.c.put(f"{base}/volumes/0/blocks/{i}", content=blocks[i], headers=raw).status_code == 200
        sums = b"".join(zero if not b.strip(b"\0") else hashlib.sha256(b).digest() for b in blocks)
        r = a.c.put(f"{base}/volumes/0/sums", content=sums, headers=raw)
        return s, base, r

    s, base, r = backup([0], data)
    assert r.status_code == 400 and "never received" in r.text
    a.c.post(f"{base}/finish", json={"error": "gave up"}, headers=h)
    assert engine.points(rid) == []

    s, base, r = backup([0, 2], data)
    assert r.status_code == 200 and not s["volumes"][0]["known"]
    assert a.c.post(f"{base}/finish", json={"error": "", "consistency": "application"}, headers=h).status_code == 200
    data[2] = secrets.token_bytes(512)
    s, base, r = backup([2], data)
    assert s["volumes"][0]["known"] and r.status_code == 200
    a.c.post(f"{base}/finish", json={"error": ""}, headers=h)

    pts = a.c.get("/agent/v1/points", headers=h).json()
    assert len(pts) == 2
    got = [a.c.get(f"/agent/v1/points/{pts[0]['id']}/volumes/0/blocks/{i}", headers=h).content for i in range(3)]
    assert got == [data[0], b"", data[2]]
    assert engine.repo(rid).verify_point(engine.repo(rid).load_point("agent-1", pts[0]["id"]))["errors"] == []
    engine.repo(rid).collect_garbage()
    assert engine.repo(rid).verify_point(engine.repo(rid).load_point("agent-1", pts[0]["id"]))["errors"] == []

    s = a.c.post("/agent/v1/begin", json=info, headers=h).json()
    assert "can be paused" in str(a("POST", f"/api/runs/{s['run']}/pause", status=409)), "the work is done elsewhere"
    a("POST", f"/api/runs/{s['run']}/cancel")
    r = a.c.put(f"/agent/v1/runs/{s['run']}/volumes/0/blocks/0", content=data[0], headers=raw)
    assert r.status_code == 400 and "cancelled in the console" in r.text
    assert a("GET", f"/api/runs/{s['run']}")["status"] == "cancelled" and len(engine.points(rid)) == 2

    evil = {"Authorization": f"Bearer {other['token']}"}
    assert a.c.get("/agent/v1/points", headers=evil).json() == [], "agents cannot see each other's backups"
    assert a.c.get("/api/jobs", headers=h).status_code == 401, "an agent token is useless on the main API"


def test_agent_binary_enrols_and_checks_the_certificate(world, https, tmp_path):
    import os

    exe = os.environ.get("VMBACKUP_AGENT")
    if not exe:
        pytest.skip("set VMBACKUP_AGENT to the built agent")
    url, fp = https
    _, db, _, a, tmp = world
    a.enrol()
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "x" * 20})["id"]
    t = a("POST", "/api/agents", {"name": "h", "repo": rid})["token"]
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}

    def enrol(pin):
        return subprocess.run([exe, "enroll", "-config", str(tmp_path / "a" / "c.json"), "-server", url, "-fingerprint", pin],
                              input=t + "\n", capture_output=True, text=True, env=env, timeout=90)  # fmt: skip

    r = enrol(fp)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "a" / "c.json").stat().st_mode & 0o77 == 0
    assert db.one("SELECT seen FROM agents")["seen"]


def seeded(world):
    from vmbackup.repository import BLOCK_SIZE, BlockMap, Session

    _, db, engine, a, tmp = world
    a.enrol()
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "a very secret passphrase"})["id"]
    repo = engine.repo(rid)

    def add(pid):
        data = secrets.token_bytes(BLOCK_SIZE)
        with Session(repo) as s:
            m = BlockMap(BLOCK_SIZE)
            m[0] = s.add(data)
            d = {"label": "Hard disk 1", "capacity": BLOCK_SIZE, "segments": m.save(s)}
            s.flush()
            repo.save_point({"id": pid, "vm_key": "v", "vm_name": "v", "created": time.time(), "disks": [d], "kind": "image"})
        return data

    return db, engine, a, tmp, rid, repo, add


def test_deleting_every_backup_of_a_vm_that_is_gone(world):
    db, engine, a, tmp, rid, repo, add = seeded(world)
    for pid in ("free1", "free2", "locked", "kept"):
        add(pid)
    q = repo.load_point("v", "locked")
    repo._point_path("v", "locked").unlink()
    repo.save_point({**q, "immutable_until": time.time() + 3600})
    a("POST", "/api/points/keep", {"repo": rid, "vm_key": "v", "point": "kept", "keep": True, "note": "audit"})
    engine._points.clear()
    a("POST", "/api/points/delete-vm", {"vm_key": "v", "proof": {"password": "wrong", "code": ""}}, 403)
    assert len(a("GET", "/api/points")) == 4
    r = a("POST", "/api/points/delete-vm", {"vm_key": "v", "proof": a.proof(db)})
    assert (r["deleted"], r["locked"], r["kept"]) == (2, 1, 1)
    left = {p["id"]: p["leaving"] for p in a("GET", "/api/points")}
    assert set(left) == {"locked", "kept"} and left["locked"]
    a("POST", "/api/points/keep-vm", {"vm_key": "v"})
    assert not any(p["leaving"] for p in a("GET", "/api/points")), "somebody changed their mind"

    a("POST", "/api/points/delete-vm", {"vm_key": "v", "proof": a.proof(db)})
    add("later")  # the VM is back, and this was made after somebody asked for the old ones to go
    q = repo.load_point("v", "locked")
    repo._point_path("v", "locked").unlink()
    repo.save_point({**q, "immutable_until": time.time() - 1})
    engine._points.clear()
    engine._leave(time.time())
    assert {p["id"] for p in a("GET", "/api/points")} == {"kept", "later"} and db.setting("leaving") == {}


def finish(db, engine, rid, ok="success"):
    for _ in range(600):
        r = db.one("SELECT * FROM runs WHERE id=?", rid)
        if r["ended"] and rid not in engine.active:
            assert r["status"] == ok, r
            return r
        time.sleep(0.05)
    raise AssertionError("still running")


def read_copy(folder, tmp, pid):
    from vmbackup.repository import DiskReader, Repository

    back = Repository.open(folder, "a very secret passphrase", tmp / ("c" + secrets.token_hex(3)), read_only=True)
    r = DiskReader(back, back.load_point("v", pid)["disks"][0])
    return r.pread(r.size, 0)


def test_offsite_folder_copy(world, monkeypatch):
    import os

    from vmbackup import offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one, two = add("p1"), add("p2")
    far = tmp / "far"
    body = {"kind": "folder", "path": str(far), "keep_days": 5}
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "proof": a.proof(db)}, 409)  # not mounted
    far.mkdir()
    r = a("PUT", f"/api/repos/{rid}/offsite", {**body, "proof": a.proof(db)}, 409)
    assert "own disk" in r["error"]
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "proof": a.proof(db)})
    copy = far / repo.id
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    assert read_copy(copy, tmp, "p1") == one and read_copy(copy, tmp, "p2") == two
    done = json.loads(db.one("SELECT stats FROM runs ORDER BY id DESC LIMIT 1")["stats"])
    assert done["done"] == done["total"] > len(one), "the progress bar gets to the end, with any version of rsync"
    for line in ("  2,097,152 100%    1.00MB/s", "  2,097,152B 100%    1.00MB/s", "        2097152  50%  1.00MB/s"):
        assert offsite.PROGRESS.match(line)[1].replace(",", "") == "2097152"
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/check")["run"])

    # What is deleted here stays there, and can still be restored from there.
    def sync():
        return finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])

    def later(days, old):
        """Let time pass: files on the far side get older, and so does the note of when they disappeared here."""
        key, then = f"offsite_gone:{repo.id}", (date.today() - timedelta(days=days)).isoformat()
        db.set_setting(key, dict.fromkeys(db.setting(key), then))
        os.utime(copy / "points" / "v" / "p1.vmbp", (time.time() - old * 86400,) * 2)

    packs = {f.name for f in (repo.path / "packs").rglob("*") if f.is_file()}
    repo.delete_point("v", "p1")
    repo.collect_garbage()
    only_there = packs - {f.name for f in (repo.path / "packs").rglob("*") if f.is_file()}
    assert only_there
    sync()
    assert read_copy(copy, tmp, "p1") == one and read_copy(copy, tmp, "p2") == two
    later(4, 100)
    sync()
    assert read_copy(copy, tmp, "p1") == one, "old enough, but it has not been gone for long"
    later(5, 4)
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "keep_days": 6, "proof": a.proof(db)})
    sync()
    assert read_copy(copy, tmp, "p1") == one, "not old enough"
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "proof": a.proof(db)})
    later(5, 6)
    (copy / "packs" / "stranger").write_text("not ours to judge, but known")
    r = sync()
    assert not (copy / "points" / "v" / "p1.vmbp").exists() and read_copy(copy, tmp, "p2") == two
    assert not only_there & {f.name for f in (copy / "packs").rglob("*")} and (copy / "packs" / "stranger").exists()
    assert set(db.setting(f"offsite_gone:{repo.id}")) == {"packs/stranger"}
    (copy / "packs" / "stranger").unlink()
    assert next(x for x in a("GET", "/api/repos"))["offsite"]["keep"] == 5

    # What an older version had set aside still goes in the end.
    (copy / ".deleted" / "2020-01-01" / "points").mkdir(parents=True)
    sync()
    assert list((copy / ".deleted").iterdir()) == []

    # Damage on the far side is found, and then repaired by a deep check followed by a copy.
    pack = next(p for p in (copy / "packs").rglob("*") if p.is_file())
    raw = bytearray(pack.read_bytes())
    raw[100] ^= 1
    st = pack.stat()
    pack.write_bytes(raw)
    os.utime(pack, ns=(st.st_atime_ns, st.st_mtime_ns))  # bit rot does not touch the date
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/check")["run"], "failed")
    assert "missing or different" in r["error"]
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    assert read_copy(copy, tmp, "p2") == two

    # An unmounted share must stop the copy, never fill the local disk.
    (copy / ".vmbackup-offsite").unlink()
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"], "failed")
    assert "not ready" in r["error"]


@pytest.mark.parametrize("plain", [False, True])
@pytest.mark.parametrize("locked", [False, True])
def test_offsite_copy_over_ssh(world, locked, plain):
    import getpass
    import os
    import shutil
    import socket

    sshd = shutil.which("sshd", path="/usr/sbin")
    if not sshd or os.geteuid() != 0:
        pytest.skip("needs root and an SSH server")
    db, engine, a, tmp, rid, repo, add = seeded(world)
    engine.let_nas(rid, plain)
    data = add("p1")
    os.makedirs("/run/sshd", exist_ok=True)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp / "hk")], check=True)
    lock = f'command="{shutil.which("rrsync") or "rrsync"} {tmp}/far",restrict ' if locked else ""  # as docs/offsite.md advises
    if locked and not shutil.which("rrsync"):
        pytest.skip("rrsync is not installed")
    (tmp / "auth").write_text(lock + a("GET", "/api/offsite/key")["public_key"] + "\n")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (tmp / "sshd.conf").write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {tmp}/hk\nAuthorizedKeysFile {tmp}/auth\nStrictModes no\n"
        "PasswordAuthentication no\nUsePAM no\nPermitRootLogin prohibit-password\nPidFile none\n"
    )
    srv = subprocess.Popen([sshd, "-D", "-e", "-f", str(tmp / "sshd.conf")], stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        k = a("POST", "/api/offsite/host-key", {"host": "127.0.0.1", "port": port})
        assert k["fingerprint"].startswith("SHA256:")
        home = tmp / "far" / "mnt" / "repo" if locked else tmp / "far"
        home.mkdir(parents=True)
        path = "/mnt/repo" if locked else str(tmp / "far")
        body = {"kind": "ssh", "host": "127.0.0.1", "port": port, "user": getpass.getuser(), "path": path, "mbit": 800}
        a("PUT", f"/api/repos/{rid}/offsite", {**body, "host_key": k["host_key"], "proof": a.proof(db)})
        finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
        assert read_copy(home / repo.id, tmp, "p1") == data
        add("p0")
        repo.delete_point("v", "p1")
        repo.collect_garbage()
        finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
        assert read_copy(home / repo.id, tmp, "p1") == data, "it stays there after it is deleted here"
        key, far = f"offsite_gone:{repo.id}", home / repo.id / "points" / "v" / "p1.vmbp"
        db.set_setting(key, dict.fromkeys(db.setting(key), "2020-01-01"))
        os.utime(far, (0, 0))
        add("p2")
        finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
        assert not far.exists() and (far.parent / "p2.vmbp").exists()
        # Another machine answering at that address is refused.
        other = "ssh-ed25519 " + "AAAAC3NzaC1lZDI1NTE5AAAAIJ1lb2x0aGVydGhhbnRoZXJlYWxrZXlmb3J0aGlzdGVzdHgx"
        r = a("PUT", f"/api/repos/{rid}/offsite", {**body, "host_key": other, "proof": a.proof(db)}, 409)
        assert "key has changed" in r["error"]
    finally:
        srv.terminate()


@pytest.mark.parametrize("change", [{"path": "/x/../etc"}, {"path": "/a b/c"}, {"path": "relative/x"}, {"user": "-oProxyCommand=x"},
                                    {"host": "-oProxyCommand=x"}, {"host_key": "ssh-ed25519 AAAA\nevil * x"}])  # fmt: skip
def test_offsite_settings_cannot_inject_options(change):
    from vmbackup.offsite import OffsiteError, check_config

    good = {"kind": "ssh", "host": "nas.example.lan", "user": "backup", "path": "/mnt/tank/x", "host_key": "ssh-ed25519 AAAA"}
    check_config(good)
    with pytest.raises(OffsiteError):
        check_config({**good, **change})


def test_health_address_for_a_monitor(world):
    app, db, _, a, _ = world
    a.enrol()
    anyone = Client(app)
    assert anyone.c.get("/health/").status_code == 404 and anyone.c.get("/health/x").status_code == 404, "off until it is asked for"
    token = a("POST", "/api/settings/monitor")["token"]
    r = anyone.c.get(f"/health/{token}")
    assert r.status_code == 200 and r.json() == {"ok": True, "problems": 0}
    db.x("INSERT INTO runs(kind,title,status,started,ended,user) VALUES('backup','Secret name','failed',1,2,'t')")
    r = anyone.c.get(f"/health/{token}")
    assert r.status_code == 503 and r.json()["problems"] == 1 and "Secret" not in r.text
    new = a("POST", "/api/settings/monitor")["token"]
    assert new != token and anyone.c.get(f"/health/{token}").status_code == 404
    for _ in range(9):
        anyone.c.get("/health/guess")
    assert anyone.c.get("/health/guess").status_code == 429


def test_a_kept_restore_point_cannot_be_deleted(world):
    from vmbackup.repository import Session

    _, db, eng, a, tmp = world
    a.enrol()
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": ""})["id"]
    repo = eng.repo(rid)
    with Session(repo):
        repo.save_point({"id": "p1", "vm_key": "v", "vm_name": "vm", "kind": "image", "created": 5, "disks": [], "config": {}})
    ref = {"repo": rid, "vm_key": "v", "point": "p1"}
    a("POST", "/api/points/keep", {**ref, "keep": True, "note": "Before the upgrade"})
    assert a("GET", "/api/points")[0]["kept"] == "Before the upgrade"
    assert "marked to be kept" in a("POST", "/api/points/delete", {**ref, "proof": a.proof(db)}, 409)["error"]
    a("POST", "/api/points/keep", {**ref, "keep": False})
    assert a("GET", "/api/points")[0]["kept"] is None
    a("POST", "/api/points/delete", {**ref, "proof": a.proof(db)})
    assert a("GET", "/api/points") == []


def test_a_test_message_says_what_is_wrong(world):
    _, db, _, a, _ = world
    a.enrol()
    assert "Add an alert first" in a("POST", "/api/alerts/test", status=409)["error"]
    draft = {"kind": "webhook", "name": "Hook", "fields": {"url": "http://127.0.0.1:9/hidden-part"}}
    assert "cannot be reached" in a("POST", "/api/alerts/try", draft, 409)["error"]
    assert a("GET", "/api/alerts") == [], "testing saves nothing"
    a("POST", "/api/alerts", {**draft, "proof": {"password": "wrong"}}, status=403)
    cid = a("POST", "/api/alerts", {**draft, "proof": a.proof(db)})["id"]
    assert "cannot be reached" in a("POST", f"/api/alerts/test?id={cid}")[0]["error"]
    [seen] = a("GET", "/api/alerts")
    assert seen["to"] == "127.0.0.1" and seen["bad"] and "hidden-part" not in json.dumps(seen)
    assert any(r["name"] == "Alerts arrive" and not r["ok"] for r in a("GET", "/api/checkup"))
    a("PUT", f"/api/alerts/{cid}", {**draft, "fields": {}, "name": "Renamed", "enabled": False, "proof": a.proof(db)})
    [seen] = a("GET", "/api/alerts")
    assert seen["name"] == "Renamed" and seen["has"] == ["url"] and not seen["enabled"]
    assert "Add an alert first" in a("POST", "/api/alerts/test", status=409)["error"], "one that is off is not tested with the rest"
    a("POST", f"/api/alerts/{cid}/delete", {"proof": a.proof(db)})
    assert a("GET", "/api/alerts") == []
    said = json.dumps(a("GET", "/api/audit")["entries"])
    assert "alert added" in said and "alert removed" in said and "hidden-part" not in said


def test_settings_can_be_saved_as_they_come_on_a_new_server(world):
    _, db, _, a, _ = world
    a.enrol()
    s = a("GET", "/api/settings")
    del s["monitor"]
    a("PUT", "/api/settings", {**s, "speed_mb": 50, "speed_from": 8, "speed_to": 18, "report": "weekly", "proof": a.proof(db)})
    t = a("GET", "/api/settings")
    assert (t["speed_mb"], t["speed_from"], t["speed_to"], t["report"], t["report_hour"]) == (50, 8, 18, "weekly", 8)


def test_a_page_that_refreshes_by_itself_does_not_stay_signed_in(world, monkeypatch):
    from vmbackup import auth

    _, db, _, a, _ = world
    a.enrol()
    now, alone = time.time(), {"X-Unattended": "1"}
    clock = [now]
    monkeypatch.setattr(auth.time, "time", lambda: clock[0])
    for minute in range(1, 30):
        clock[0] = now + minute * 60
        assert a.c.get("/api/me", headers=alone).status_code == 200
    clock[0] = now + 31 * 60
    assert a.c.get("/api/me", headers=alone).status_code == 401, "nobody was there"
    a("POST", "/api/login", {"name": "alex", "password": PW, "code": a.proof(db)["code"]})
    for minute in range(32, 80, 8):
        clock[0] = now + minute * 60
        assert a.c.get("/api/me").status_code == 200, "somebody is using it"


def test_the_security_check_says_where_to_put_things_right(world):
    _, _, _, a, _ = world
    a.enrol()
    rules = {r["name"]: r for r in a("GET", "/api/checkup")}
    assert rules["Failures are reported"]["open"] == "alerts" and rules["Restores have been tested in the last 90 days"]["open"] == "live"


def test_activity_says_where_a_run_went(world):
    _, db, _, a, tmp = world
    a.enrol()
    a("POST", "/api/repos", {"name": "Main NAS", "path": str(tmp / "r"), "passphrase": ""})
    j = db.x("INSERT INTO jobs(name,enabled,spec) VALUES('Nightly',1,?)", json.dumps({"repo": 1}))
    for i, stats in enumerate(({}, {"repo": "Old NAS", "read": 5})):
        db.x("INSERT INTO runs(job,kind,title,status,started,user,stats) VALUES(?,'backup','n','success',?,'scheduler',?)",
             j, i, json.dumps(stats))  # fmt: skip
    assert [r["repo"] for r in a("GET", "/api/runs?limit=5000")] == ["Old NAS", "Main NAS"]


def test_goals_set_what_jobs_start_with(world):
    _, db, _, a, _ = world
    a.enrol()
    g = a("GET", "/api/goals")
    assert not g["set"] and g["rpo_hours"] == 24
    del g["set"]
    a("PUT", "/api/goals", {**g, "rpo_hours": 0, "proof": a.proof(db)}, status=422)
    a("PUT", "/api/goals", {**g, "rpo_hours": 4, "proof": {"password": "wrong"}}, status=403)
    a("PUT", "/api/goals", {**g, "rpo_hours": 4, "rto_minutes": 15, "boot_test": True, "proof": a.proof(db)})
    g = a("GET", "/api/goals")
    assert g["set"] and g["rpo_hours"] == 4 and g["boot_test"]
    assert a("GET", "/api/goals/status")["vms"] == []
    assert a("POST", "/api/goals/apply", {"jobs": [1], "parts": ["schedule"]}) == {"changed": []}
    assert any("RPO 4 hours, RTO 15 min" in x["detail"] for x in a("GET", "/api/audit")["entries"])
    assert next(r for r in a("GET", "/api/checkup") if r["name"] == "RPO and RTO are chosen")["ok"]


def test_only_some_backups_are_copied_offsite(world, monkeypatch):
    from vmbackup import offsite
    from vmbackup.repository import Repository

    db, engine, a, tmp, rid, repo, add = seeded(world)
    data, week = {}, 7 * 86400
    monday = time.time() - (time.time() - 4 * 86400) % week - 6 * week + 43200  # the epoch was a Thursday
    for pid, days in (("a1", 0), ("a2", 1), ("b1", 7), ("b2", 9)):
        data[pid] = add(pid)
        p = repo.load_point("v", pid) | {"created": monday + days * 86400, "vm_name": "one"}
        repo.save_point(p)
        os.utime(repo._point_path("v", pid), (p["created"],) * 2)
    add("other")
    q = repo.load_point("v", "other") | {"vm_key": "w", "vm_name": "two", "created": monday}
    repo.delete_point("v", "other")
    repo.save_point(q)
    engine._points.clear()
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    body, copy = {"kind": "folder", "path": str(tmp / "far")}, tmp / "far" / repo.id

    def sync(**kw):
        a("PUT", f"/api/repos/{rid}/offsite", {**body, **kw, "proof": a.proof(db)})
        return finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])

    def over():
        return {f"{f.parent.name}/{f.stem}" for f in (copy / "points").rglob("*.vmbp")}

    def size():
        return sum(f.stat().st_size for f in (copy / "packs").rglob("*") if f.is_file())

    a("PUT", f"/api/repos/{rid}/offsite", {**body, "vms": "only", "proof": a.proof(db)}, 400)
    r = sync(vms="only", vm_keys=["v"], every="week")
    assert over() == {"v/a1", "v/b1"} and read_copy(copy, tmp, "a1") == data["a1"] and read_copy(copy, tmp, "b1") == data["b1"]
    assert json.loads(r["stats"])["route"] == {"from": "r", "to": str(tmp / "far"), "what": "2 new backups of one"}
    assert "a2" not in str(over()) and size() < sum(f.stat().st_size for f in (repo.path / "packs").rglob("*") if f.is_file())
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/check")["run"])  # what was left out is not missing
    state = a("GET", f"/api/repos/{rid}/offsite")
    assert state["holds"] == {"vms": 1, "points": 2, "size": size()} and state["to"] == str(tmp / "far")

    # The first of a week that goes away here does not make the next one a new choice.
    repo.delete_point("v", "a1")
    repo.collect_garbage()
    sync(vms="only", vm_keys=["v"], every="week")
    assert over() == {"v/a1", "v/b1"} and read_copy(copy, tmp, "a1") == data["a1"]
    seen = {(p["vm_name"], p["point"], p["here"]) for p in a("GET", f"/api/repos/{rid}/offsite/there")}
    assert seen == {("one", "a1", False), ("one", "b1", True)}
    assert [p["point"] for p in a("GET", f"/api/repos/{rid}/offsite/points")] == ["a1"]

    # Left out from now on: nothing new is copied, and what is there stays whole although its data moved to other files.
    add("b3")
    sync(vms="except", vm_keys=["v"])
    assert over() == {"v/a1", "v/b1", "w/other"} and read_copy(copy, tmp, "b1") == data["b1"]
    sync()
    assert over() == {"v/a1", "v/a2", "v/b1", "v/b2", "v/b3", "w/other"}
    back = Repository.open(copy, "a very secret passphrase", tmp / "whole", read_only=True)
    assert all(back.complete(p) for p in back.list_points())

    db.set_setting(f"offsite:{rid}", {**db.setting(f"offsite:{rid}"), "when": "manual"})
    offsite.after_job(engine, rid)
    offsite.tick(engine, time.time())
    assert not offsite.running(engine, rid), "only when somebody starts it"


def test_a_repository_with_several_copies(world, monkeypatch):
    from vmbackup import goals, offsite, report

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one = add("p1")
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    far = [tmp / "far1", tmp / "far2"]
    for f in far:
        f.mkdir()

    def new(f, n=0, status=200, **kw):
        body = {"kind": "folder", "path": str(f), **kw, "proof": a.proof(db)}
        return a("PUT", f"/api/repos/{rid}/offsite?n={n}", body, status)

    assert new(far[0], keep_days=3)["n"] == 1
    assert "Choose another" in new(far[0], status=409)["error"], "two copies in one folder would empty each other"
    assert new(far[1], when="manual")["n"] == 2
    copies = a("GET", "/api/repos")[0]["copies"]
    assert [(c["n"], c["to"], c["keep"]) for c in copies] == [(1, str(far[0]), 3), (2, str(far[1]), 30)]
    offsite.after_job(engine, rid)
    finish(db, engine, db.one("SELECT MAX(id) n FROM runs")["n"])
    assert read_copy(far[0] / repo.id, tmp, "p1") == one and not list((far[1] / repo.id).rglob("*.vmbp")), "the second is started by hand"
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy?n=2")["run"])
    assert read_copy(far[1] / repo.id, tmp, "p1") == one
    add("p2")
    repo.delete_point("v", "p1")
    repo.collect_garbage()
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy?n=2")["run"])
    assert db.setting(f"offsite_gone:{repo.id}-2") and not db.setting(f"offsite_gone:{repo.id}"), "each keeps its own notes"
    there = lambda n: {p["point"] for p in a("GET", f"/api/repos/{rid}/offsite/there?n={n}")}  # noqa: E731
    assert there(1) == {"p1"} and there(2) == {"p1", "p2"}
    assert [c["name"] for c in report.remote(engine, time.time())] == [f"r on {f}" for f in far]
    assert len(goals.status(engine)["copies"]) == 2

    a("PUT", f"/api/repos/{rid}/offsite?n=1", {"enabled": False, "proof": a.proof(db)})
    assert [c["n"] for c in a("GET", "/api/repos")[0]["copies"]] == [2]
    assert new(far[0])["n"] == 1
    a("POST", f"/api/repos/{rid}/delete", {"proof": a.proof(db)})
    assert not db.q("SELECT k FROM settings WHERE k LIKE 'offsite:%' OR k LIKE 'offsite_state:%'")


def test_the_speed_of_a_copy_can_be_tried(world, monkeypatch):
    from vmbackup import offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one = add("p1")
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    a("PUT", f"/api/repos/{rid}/offsite", {"kind": "folder", "path": str(tmp / "far"), "mbit": 1, "proof": a.proof(db)})
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/speed")["run"], "failed")
    assert "too little backup data" in r["error"]
    for i in range(17):
        with open(repo.path / "packs" / f"{i:02x}stand-in", "wb") as f:
            f.truncate(20_000_000)
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/speed")["run"])
    speed = a("GET", f"/api/repos/{rid}/offsite")["speed"]
    assert speed["at_once"] in (4, 8) and "Sending 8 files at a time" in str(a("GET", f"/api/runs/{r['id']}"))
    mb = 1e6
    assert "The other NAS is the slow part" in offsite._why(246 * mb, 38 * mb, 56 * mb, 110 * mb)
    assert "The line between" in offsite._why(246 * mb, 38 * mb, 56 * mb, 60 * mb)
    assert "Reading the backups here" in offsite._why(60 * mb, 38 * mb, 56 * mb, 110 * mb)
    assert "Each connection by itself" in offsite._why(246 * mb, 10 * mb, 56 * mb, None)
    assert min(speed["reads"], speed["alone"], speed["sends"]) > 1e6 and speed["why"] in str(a("GET", f"/api/runs/{r['id']}"))
    # On a share, reading back what the other NAS has in memory shows what the line can do.
    cfg, asked = db.setting(f"offsite:{rid}"), []
    share = {"kind": "nfs", "host": "nas", "share": "/x", "folder": "y"}
    db.set_setting(f"offsite:{rid}", {**cfg, "kind": "share", "mount": "m", "share": share})
    monkeypatch.setattr(offsite.storage, "ask", lambda op, **kw: asked.append((op, kw)) or {})
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/speed")["run"])
    assert "from the other NAS's memory" in str(a("GET", f"/api/runs/{r['id']}")) and asked == [("again", {"name": "m", "fast": True})]
    assert a("GET", f"/api/repos/{rid}/offsite")["speed"]["back"] > 1e6
    db.set_setting(f"offsite:{rid}", cfg)
    left = {p.name for p in (tmp / "far" / repo.id).iterdir()}
    assert offsite.TRIAL not in left and offsite.MARKER in left, "a trial leaves nothing behind"
    for f in (repo.path / "packs").glob("*stand-in"):
        f.unlink()
    a("PUT", f"/api/repos/{rid}/offsite", {"kind": "folder", "path": str(tmp / "far"), "proof": a.proof(db)})
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    assert read_copy(tmp / "far" / repo.id, tmp, "p1") == one


def test_a_copy_can_be_paused_and_cancelled(world, monkeypatch):
    """Also while rsync is busy with a file, or says nothing at all."""
    from vmbackup import offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one = add("p1")
    big = {}
    for i in range(3):
        f = repo.path / "packs" / f"{i:02x}stand-in"
        f.write_bytes(os.urandom(6_000_000))
        big[f.name] = f.read_bytes()
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    body = {"kind": "folder", "path": str(tmp / "far"), "mbit": 24}  # 750 KB a second for each connection: about eight seconds
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "proof": a.proof(db)})
    far = tmp / "far" / repo.id

    def until(what, n=30):
        for _ in range(n * 20):
            if what():
                return
            time.sleep(0.05)
        raise AssertionError("it took too long")

    def rsyncs():
        return [c for c in Path("/proc").glob("[0-9]*/cmdline") if str(tmp).encode() in c.read_bytes()] if Path("/proc").exists() else []

    n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
    run = engine.active[n]
    until(lambda: run.stats["done"] > 1_000_000)
    a("POST", f"/api/runs/{n}/pause")
    until(lambda: not rsyncs())
    at = run.stats["done"]
    s = a("GET", f"/api/runs/{n}")["stats"]
    assert s["can_pause"] and s["paused"]["until"] > time.time() + 11 * 3600, "nothing waits for it"
    time.sleep(1.5)
    assert run.stats["done"] == at and not rsyncs(), "nothing is sent while it is paused"
    a("POST", f"/api/runs/{n}/resume")
    r = finish(db, engine, n)
    stats = json.loads(r["stats"])
    assert stats["done"] == stats["total"] and "paused" not in stats and "can_pause" not in stats
    assert read_copy(far, tmp, "p1") == one and all((far / "packs" / k).read_bytes() == v for k, v in big.items())

    (repo.path / "packs" / "aastand-in").write_bytes(os.urandom(40_000_000))
    n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
    until(lambda: engine.active[n].stats["done"] > 500_000)
    a("POST", f"/api/runs/{n}/cancel")
    finish(db, engine, n, "cancelled")
    assert not rsyncs() and not (far / "packs" / "aastand-in").exists()

    # Something that is silent is stopped as well.
    quiet = tmp / "rsync"
    quiet.write_text("#!/bin/sh\nexec sleep 600\n")
    quiet.chmod(0o755)
    monkeypatch.setattr(offsite, "_tool", lambda name: str(quiet))
    n = a("POST", f"/api/repos/{rid}/offsite/check")["run"]
    time.sleep(1)
    a("POST", f"/api/runs/{n}/cancel")
    t0 = time.time()
    finish(db, engine, n, "cancelled")
    assert time.time() - t0 < 5


def test_the_speed_limit_holds_and_can_change_while_copying(world, monkeypatch):
    from vmbackup import offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one = add("p1")
    big = {}
    for i in range(180):  # small ones: what is under way starts over when the speed changes
        f = repo.path / "packs" / f"{i:02x}stand-in"
        f.write_bytes(os.urandom(500_000))
        big[f.name] = f.read_bytes()
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    hour = (time.localtime().tm_hour + 5) % 24
    # Slower for all of the day but one hour, which is not now. A person starts it, and is held to that too.
    hours = {"outside": "slow", "slow_mbit": 16, "from": f"{hour:02d}:00", "until": f"{hour:02d}:59"}
    slow = {"kind": "folder", "path": str(tmp / "far"), **hours}
    a("PUT", f"/api/repos/{rid}/offsite", {**slow, "proof": a.proof(db)})
    n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
    run = engine.active[n]

    def rate(seconds):
        time.sleep(0.5)
        t, was = time.monotonic(), run.stats["done"]
        time.sleep(seconds)
        return (run.stats["done"] - was) / (time.monotonic() - t) / 1e6

    while not run.stats.get("limit") or not run.stats["done"]:
        time.sleep(0.1)
    assert run.stats["limit"] == run.stats["held"] == 16
    assert 0.8 < rate(4) < 3.2, "16 Mbit/s are 2 MB/s"
    a("PUT", f"/api/repos/{rid}/offsite", {**slow, "slow_mbit": 48, "proof": a.proof(db)})
    time.sleep(2)
    assert run.stats["limit"] == 48 and 3 < rate(3) < 9, "another limit counts for the copy that is running"
    ignore = f"/api/repos/{rid}/offsite/limit"
    a("POST", ignore, {"ignore": "run", "mbit": 24})
    time.sleep(2)
    assert run.stats["limit"] == 24 and run.stats["held"] == 48 and run.stats["over"] and rate(2) < 5
    a("POST", ignore, {"ignore": "run"})
    finish(db, engine, n)
    assert read_copy(tmp / "far" / repo.id, tmp, "p1") == one
    assert all((tmp / "far" / repo.id / "packs" / k).read_bytes() == v for k, v in big.items())
    s = a("GET", f"/api/runs/{n}")
    assert "until this copy is finished: full speed, chosen by" in str(s["log"]) and "limit" not in s["stats"]

    # Without a running copy: for some hours or for good, until somebody wants it back or saves the settings again.
    def now():
        o = a("GET", f"/api/repos/{rid}/offsite")
        return o["limit"], o.get("free") or 0

    assert now() == (48, 0), "that was for one copy only"
    a("POST", ignore, {"ignore": "run", "mbit": 100})
    assert now() == (100, offsite.ONCE), "also for the next one"
    a("POST", ignore, {"ignore": "hours", "hours": 2})
    assert now()[0] == 0 and 7100 < now()[1] - time.time() < 7201
    a("POST", ignore, {"ignore": "no"})
    assert now() == (48, 0)
    a("POST", ignore, {"ignore": "always"})
    assert now() == (0, -1)
    a("PUT", f"/api/repos/{rid}/offsite", {**slow, "proof": a.proof(db)})
    assert now() == (16, 0), "somebody who sets a limit wants it"


def test_an_override_lasts_until_the_copy_is_complete(world, monkeypatch):
    """It can be set while nothing holds the copy back, and it outlives the night. It also lets a copy go on outside its hours."""
    from vmbackup import naspower, offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    add("p1")
    for i in range(4):
        (repo.path / "packs" / f"{i:02x}stand-in").write_bytes(os.urandom(5_000_000))
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    hour, ignore = time.localtime().tm_hour, f"/api/repos/{rid}/offsite/limit"
    at = lambda n: f"{(hour + n) % 24:02d}:00"  # noqa: E731
    base = {"kind": "folder", "path": str(tmp / "far"), "slow_mbit": 16, "proof": None}
    # Full speed at this hour, so nothing holds it back now, and the console still has to know that there is a limit.
    a("PUT", f"/api/repos/{rid}/offsite", {**base, "outside": "slow", "from": at(-1), "until": at(2), "proof": a.proof(db)})
    o = a("GET", f"/api/repos/{rid}/offsite")
    assert (o["rules"], o["over"], o["limit"], o["held"]) == (True, False, 0, 0)

    # Limited to 16 for now, so that the night comes in the middle.
    a("POST", ignore, {"ignore": "run", "mbit": 16})
    n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
    while "rules" not in engine.active[n].stats:
        time.sleep(0.01)
    assert engine.active[n].stats["rules"] and engine.active[n].stats["over"]
    while not engine.active[n].stats["done"]:
        time.sleep(0.05)
    with monkeypatch.context() as m:
        m.setattr(naspower, "copy_off", lambda *x: True)
        finish(db, engine, n)
    free = lambda: db.setting(f"offsite:{rid}").get("free")  # noqa: E731
    assert db.setting(f"offsite_state:{rid}")["waiting"] > 0 and free() == offsite.ONCE, "still for this copy"
    a("POST", ignore, {"ignore": "run"})
    offsite.tick(engine, time.time())
    finish(db, engine, db.setting(f"offsite_state:{rid}")["run"])
    assert db.setting(f"offsite_state:{rid}")["waiting"] == 0 and not free(), "and over with it"

    # Only between two times, which is not now: the rest waits, unless somebody overrides that too.
    a("PUT", f"/api/repos/{rid}/offsite", {**base, "from": at(3), "until": at(5), "proof": a.proof(db)})
    db.set_setting(f"offsite_state:{rid}", {**db.setting(f"offsite_state:{rid}"), "waiting": 5})
    db.set_setting(f"offsite_next:{rid}", time.time() + 9000)
    before = db.setting(f"offsite_state:{rid}")["run"]
    a("POST", ignore, {"ignore": "run"})
    offsite.tick(engine, time.time())
    assert db.setting(f"offsite_state:{rid}")["run"] == before, "only the speed was overridden"
    a("POST", ignore, {"ignore": "run", "past": True})
    offsite.tick(engine, time.time())
    n = db.setting(f"offsite_state:{rid}")["run"]
    assert n != before
    finish(db, engine, n)
    assert not free() and not offsite.allowed(db.setting(f"offsite:{rid}"), time.time())

    # Whoever cancels a copy is done with it.
    (repo.path / "packs/05stand-in").write_bytes(os.urandom(20_000_000))
    a("POST", ignore, {"ignore": "run", "mbit": 8})
    n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
    time.sleep(1)
    a("POST", f"/api/runs/{n}/cancel")
    finish(db, engine, n, "cancelled")
    assert not free()


def test_a_copy_stays_off_the_second_internet_line(world, monkeypatch):
    from vmbackup import line, offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one = add("p1")
    for i in range(60):
        (repo.path / "packs" / f"{i:02x}stand-in").write_bytes(os.urandom(500_000))
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    monkeypatch.setattr(line, "STEADY", 0)
    ip = ["73.1.2.3"]
    who = {"73.1.2.3": "AS7922 Comcast", "172.56.1.1": "AS21928 T-Mobile"}
    monkeypatch.setattr(line, "_get", lambda u, t="": json.dumps({"org": who[u.split("/")[3]]}) if "ipinfo" in u else f"ip={ip[0]}")

    def over(x):
        ip[0] = x
        engine.line.look()

    path, limit = f"/api/repos/{rid}/offsite", f"/api/repos/{rid}/offsite/limit"
    base = {"kind": "folder", "path": str(tmp / "far"), "mbit": 16}
    a("PUT", path, {**base, "line": "stop", "proof": a.proof(db)})
    assert db.setting("line")["name"] == "Comcast" and offsite.line_used(engine) == line.IDLE
    assert (a("GET", path)["rules"], a("GET", path)["second"]) == (True, False) and a("GET", "/api/line")["now"] == "Comcast"

    # It fails over in the middle of a copy that somebody started by hand.
    n = a("POST", path + "/copy")["run"]
    while not engine.active[n].stats["done"]:
        time.sleep(0.05)
    assert offsite.line_used(engine) == line.BUSY
    over("172.56.1.1")
    finish(db, engine, n)
    assert "over another line now, T-Mobile" in str(a("GET", f"/api/runs/{n}")["log"])
    o = a("GET", path)
    assert o["second"] and o["waiting"] > 0 and o["other_line"] and "T-Mobile" in o["line_why"]
    offsite.tick(engine, time.time())
    offsite.after_job(engine, rid)
    assert not offsite.running(engine, rid)
    assert "Override the limit" in str(a("POST", path + "/copy", {}, 409))

    # Somebody lets it go over that line all the same, but only a little faster than nothing, and then it fails back.
    a("POST", limit, {"ignore": "run", "mbit": 8})
    offsite.tick(engine, time.time())
    assert not offsite.running(engine, rid), "another speed is not another line"
    a("POST", limit, {"ignore": "run", "mbit": 8, "line": True})
    offsite.tick(engine, time.time())
    n = db.setting(f"offsite_state:{rid}")["run"]
    assert n in engine.active
    a("POST", limit, {"ignore": "no"})
    finish(db, engine, n)
    assert a("GET", path)["waiting"] > 0, "taken back, so it stops again"
    over("73.1.2.3")
    db.set_setting(f"offsite:{rid}", {**db.setting(f"offsite:{rid}"), "mbit": 0})
    offsite.tick(engine, time.time())
    finish(db, engine, db.setting(f"offsite_state:{rid}")["run"])
    assert a("GET", path)["waiting"] == 0 and read_copy(tmp / "far" / repo.id, tmp, "p1") == one

    # Or slower instead of not at all.
    a("PUT", path, {**base, "line": "slow", "line_mbit": 5, "proof": a.proof(db)})
    assert a("GET", path)["limit"] == 16
    over("172.56.1.1")
    assert a("GET", path)["limit"] == 5
    a("POST", limit, {"ignore": "hours", "mbit": 0})
    assert a("GET", path)["limit"] == 5, "full speed was meant for the main line"
    a("POST", limit, {"ignore": "hours", "mbit": 0, "line": True})
    assert a("GET", path)["limit"] == 0
    x = a("GET", "/api/line")
    assert x["copies"] == [{"repo": rid, "n": 1, "name": x["copies"][0]["name"], "line": "slow", "line_mbit": 5}] and x["used"]
    change = {"by": "provider", "copies": [{"repo": rid, "n": 1, "line": "stop"}]}
    a("PUT", "/api/line", {**change, "now_main": True, "steady": 0, "proof": a.proof(db)})
    assert db.setting("line")["name"] == "T-Mobile" and not a("GET", path)["second"], "the main line is another one now"
    assert db.setting(f"offsite:{rid}")["line"] == "stop" and db.setting(f"offsite:{rid}")["mbit"] == 16, "the rest stays"
    a("PUT", "/api/line", {**change, "by": "second", "second": "nonsense", "proof": a.proof(db)}, 409)
    a("PUT", "/api/line", {**change, "by": "second", "second": "21928", "proof": a.proof(db)})
    assert a("GET", path)["second"]
    def silent(u, t=""):
        raise OSError

    monkeypatch.setattr(line, "_get", silent)
    a("PUT", "/api/line", {**change, "proof": a.proof(db)}, 409)


def test_a_clean_up_can_be_cancelled_without_losing_anything(world, monkeypatch):
    db, engine, a, tmp, rid, repo, add = seeded(world)
    data = {p: add(p) for p in ("p1", "p2")}
    repo.delete_point("v", "p1")
    before = {f.name for f in (repo.path / "packs").rglob("*") if f.is_file()}
    real = repo.list_points

    def slow(*args):
        run = next(iter(engine.active.values()))
        assert run.longest == 1800, "backups wait for it, so it is not paused for hours"
        run.stop("alex")
        return real(*args)

    with monkeypatch.context() as m:
        m.setattr(repo, "list_points", slow)
        finish(db, engine, a("POST", f"/api/repos/{rid}/maintain")["run"], "cancelled")
    assert {f.name for f in (repo.path / "packs").rglob("*") if f.is_file()} == before
    finish(db, engine, a("POST", f"/api/repos/{rid}/maintain")["run"])
    assert {f.name for f in (repo.path / "packs").rglob("*") if f.is_file()} != before
    assert repo.complete(repo.load_point("v", "p2")) and data

    n = engine.start("restore", "Discard x", "alex", lambda r: time.sleep(1), stop="no")
    assert "cannot be stopped" in a("POST", f"/api/runs/{n}/cancel", status=409)["error"]
    finish(db, engine, n)


def test_what_is_new_after_an_update(world, monkeypatch, tmp_path):
    _, db, _, a, _ = world
    uid = db.one("SELECT id FROM users")["id"]
    log = update.changes()
    assert log[0]["version"] == update.__version__ and all(x["changes"] for x in log), "the change log comes along"
    assert not a("GET", "/api/me")["news"], "a new server has nothing to tell"
    status = tmp_path / "status.json"
    monkeypatch.setattr(update, "STATUS", status)
    old = log[2]["version"]

    def fresh(**kw):
        db.x("DELETE FROM settings WHERE k='seen_version'")
        status.write_text(json.dumps({"state": "done", "version": update.__version__, "previous": old, "finished": time.time(), **kw}))
        return a("GET", "/api/me")["news"]

    assert not fresh(finished=time.time() - 30 * 86400) and not fresh(version="1.0.0") and fresh()
    n = a("GET", "/api/news")
    assert [p["version"] for p in n["parts"]] == [log[0]["version"], log[1]["version"]] and n["version"] == update.__version__
    a("POST", "/api/news/seen")
    assert not a("GET", "/api/me")["news"] and not a("GET", "/api/news")["parts"], "once is enough"
    assert len(a("GET", "/api/news?every=true")["parts"]) > 2
    db.set_setting("seen_version", {str(uid): old})  # updated by hand, without the updater
    status.unlink()
    assert a("GET", "/api/me")["news"]


def test_the_first_page_after_a_start_does_not_wait(world):
    db, engine, a, tmp, rid, repo, add = seeded(world)
    add("p1")
    engine.close_repo(rid)
    engine.warm()
    for _ in range(100):
        if engine._points.get(rid):
            break
        time.sleep(0.05)
    assert engine._points[rid], "read before anybody asked"


def test_a_nas_that_is_switched_off_at_night(world, monkeypatch):
    from vmbackup import instant, naspower, offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one = add("p1")
    for i in range(3):
        (repo.path / "packs" / f"{i:02x}stand-in").write_bytes(os.urandom(6_000_000))
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    a("PUT", f"/api/repos/{rid}/offsite", {"kind": "folder", "path": str(tmp / "far"), "mbit": 16, "proof": a.proof(db)})
    db.set_setting(f"share:{rid}", {"host": "NAS.lan", "share": "/x", "folder": "y", "name": "n", "kind": "nfs"})
    x = a("GET", "/api/nas-power")
    assert [p["id"] for p in x["places"]] == ["host:nas.lan", f"copy:{rid}"] and not x["helpers"]
    a("POST", "/api/nas-power", {"name": "n", "places": ["host:other"], "proof": a.proof(db)}, 400)
    key = a("POST", "/api/nas-power", {"name": "nas-power", "places": ["host:nas.lan"], "proof": a.proof(db)})["key"]
    other = a("POST", "/api/nas-power", {"name": "far", "places": [f"copy:{rid}"], "proof": a.proof(db)})["key"]
    assert key not in str(db.q("SELECT * FROM settings")) and key not in str(a("GET", "/api/nas-power"))

    def nas(says=None, k=key, status=200):
        h = {"Authorization": f"Bearer {k}"}
        r = a.c.post("/nas-power", json={"nas": says}, headers=h) if says else a.c.get("/nas-power", headers=h)
        assert r.status_code == status, r.text
        return r.json()

    nas(k="wrong", status=401)
    signed_in, a.c.cookies = a.c.cookies, {}
    assert a.c.get("/api/repos", headers={"Authorization": f"Bearer {key}"}).status_code == 401, "the key opens nothing else"
    a.c.cookies = signed_in
    assert nas() == {"busy": [], "off": False}

    # A restore keeps the NAS on. A copy lets go of it and carries on when it is back, also one that a person started.
    done = threading.Event()
    r1 = engine.start("restore", "Restore dc-01", "alex", lambda run: done.wait(20))
    n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
    while engine.active[n].stats["done"] < 1_000_000:
        time.sleep(0.05)
    busy = {b["what"]: b["yields"] for b in nas()["busy"]}
    assert len(busy) == 2 and busy["Restore dc-01"] is False and [v for k, v in busy.items() if k.startswith("Copy r to")] == [True]
    done.set()
    finish(db, engine, r1)
    assert nas("off")["off"]
    r = finish(db, engine, n)
    assert "The rest follows when it is back" in str(a("GET", f"/api/runs/{r['id']}"))
    assert db.setting(f"offsite_state:{rid}")["waiting"] > 0 and nas()["busy"] == []

    # Nothing starts while it is off, and nothing is forgotten.
    started = []
    monkeypatch.setattr(engine, "run_job", lambda j, u: started.append(j))
    job = db.x("INSERT INTO jobs(name,enabled,spec,next_run) VALUES('j',1,?,5)", json.dumps({"repo": rid, "schedule": {"type": "daily"}}))
    engine._tick(time.time())
    assert not started and not offsite.running(engine, rid) and a("GET", "/api/repos")[0]["off"]
    assert not nas(k=other)["off"], "the other NAS is not concerned"
    nas("on", k=other)
    assert nas()["off"], "and does not speak for this one"
    assert nas("on") == {"busy": [], "off": False}
    engine._tick(time.time())
    assert started == [job] and offsite.running(engine, rid)
    db.set_setting(f"offsite:{rid}", {**db.setting(f"offsite:{rid}"), "mbit": 0})
    finish(db, engine, db.setting(f"offsite_state:{rid}")["run"])
    assert read_copy(tmp / "far" / repo.id, tmp, "p1") == one

    # A VM that runs from a backup needs the NAS too, and a hold ends by itself if nobody says that it is back.
    monkeypatch.setitem(instant.live, "x", {"name": "x", "repo": rid})
    assert nas()["busy"] == [{"what": "x is running from a backup", "percent": None, "yields": False}]
    nas("off")
    now = time.time()
    monkeypatch.setattr(naspower.time, "time", lambda: now + 15 * 3600)
    assert not naspower.repo_off(db, rid)
    monkeypatch.undo()
    hid = a("GET", "/api/nas-power")["helpers"][0]["id"]
    a("POST", f"/api/nas-power/{hid}/delete", {"proof": a.proof(db)})
    nas(status=401)


def test_the_offsite_copy_is_never_emptied_because_this_side_is(world, monkeypatch):
    import os

    from vmbackup import offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    data = add("p1")
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    a("PUT", f"/api/repos/{rid}/offsite", {"kind": "folder", "path": str(tmp / "far"), "keep_days": 1, "proof": a.proof(db)})
    copy = tmp / "far" / repo.id
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    for part in ("packs", "points"):
        for f in (repo.path / part).rglob("*"):
            if f.is_file():
                f.unlink()
    db.set_setting(f"offsite_gone:{repo.id}", {str(f.relative_to(copy)): "2020-01-01" for f in copy.rglob("*") if f.is_file()})
    os.utime(copy / "points" / "v" / "p1.vmbp", (0, 0))
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    assert "nothing was removed" in str(a("GET", f"/api/runs/{r['id']}"))
    assert read_copy(copy, tmp, "p1") == data


def test_how_long_backups_are_kept_on_the_other_side(world):
    from vmbackup.goals import remote_days

    _, db, *_ = world
    assert remote_days(db, {"keep_days": None}) == (30, 7) and remote_days(db, {"keep_days": 3}) == (3, 3)
    db.set_setting("goals", {"remote_days": 90})
    assert remote_days(db, {"keep_days": None}) == (90, 7)
    assert remote_days(db, {"keep_deleted_days": 45}) == (45, 45), "an older setup keeps its promise until it is changed"


def test_the_offsite_copy_tries_again_after_a_dropped_connection(world, monkeypatch):
    from vmbackup import offsite

    db, engine, a, tmp, rid, repo, add = seeded(world)
    data = add("p1")
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    a("PUT", f"/api/repos/{rid}/offsite", {"kind": "folder", "path": str(tmp / "far"), "proof": a.proof(db)})
    real, left = offsite.Target.run, [3]

    def flaky(self, args, *rest, **kw):
        if "--info=progress2,name0" in args and left[0]:
            left[0] -= 1
            raise offsite.LinkDown("The connection to the NAS failed or dropped.")
        return real(self, args, *rest, **kw)

    monkeypatch.setattr(offsite.Target, "run", flaky)
    monkeypatch.setattr(offsite, "WAITS", (0.001, 0.001, 0.001))
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    assert read_copy(tmp / "far" / repo.id, tmp, "p1") == data
    assert str(a("GET", f"/api/runs/{r['id']}")).count("Trying again") >= 3
    left[0] = 99
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"], "failed")
    assert "dropped" in r["error"] and left[0] == 95, "it gives up in the end, and says why"
    monkeypatch.setattr(offsite, "WAITS", (60,))
    n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
    time.sleep(0.5)
    a("POST", f"/api/runs/{n}/cancel")
    finish(db, engine, n, "cancelled")


def test_copying_only_at_night(world, monkeypatch):
    from datetime import datetime

    from vmbackup import offsite

    def at(h, m=0):
        return datetime(2026, 12, 22, h, m).timestamp()

    night = {"from": "22:00", "until": "06:00"}
    assert [offsite.allowed(night, at(h)) for h in (21, 22, 23, 0, 5, 6, 12)] == [False, True, True, True, True, False, False]
    assert offsite.allowed({"from": "09:00", "until": "17:00"}, at(12)) and not offsite.allowed({"from": "09:00", "until": "17:00"}, at(17))
    assert offsite.allowed({}, at(3)) and datetime.fromtimestamp(offsite.opens(night, at(12))).hour == 22

    slower = {**night, "outside": "slow", "slow_mbit": 20}
    assert offsite.allowed(slower, at(12)) and [offsite.limit(slower, at(h)) for h in (12, 23)] == [20, 0]
    assert offsite.limit({**slower, "mbit": 10}, at(12)) == 10 and offsite.limit({**slower, "mbit": 500}, at(23)) == 500
    assert offsite.limit({**slower, "free": -1}, at(12)) == offsite.limit({**slower, "free": at(13)}, at(12)) == 0
    assert offsite.limit({**slower, "free": at(11)}, at(12)) == 20 and offsite.limit({**night, "mbit": 7}, at(23)) == 7

    db, engine, a, tmp, rid, repo, add = seeded(world)
    one = add("p1")
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    body = {"kind": "folder", "path": str(tmp / "far")}
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "from": "22:00", "proof": a.proof(db)}, 400)
    a("PUT", f"/api/repos/{rid}/offsite", {**body, **night, "proof": a.proof(db)})
    assert a("GET", "/api/repos")[0]["offsite"]["from"] == "22:00"

    # By day nothing starts by itself, and what is running stops after its batch and carries on at night.
    monkeypatch.setattr(offsite, "allowed", lambda cfg, now: False)
    offsite.after_job(engine, rid)
    assert db.setting(f"offsite_next:{rid}") > time.time() and not db.setting(f"offsite_state:{rid}")
    r = finish(db, engine, offsite.start(engine, rid, "scheduler"))
    assert "The rest follows" in str(a("GET", f"/api/runs/{r['id']}")) and not list((tmp / "far" / repo.id).glob("points/*/*"))
    assert not db.setting(f"offsite_state:{rid}").get("done") and db.setting(f"offsite_state:{rid}")["waiting"] > len(one)
    # A person who asks for it now gets it now.
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    assert read_copy(tmp / "far" / repo.id, tmp, "p1") == one
    assert not db.setting(f"offsite_state:{rid}")["waiting"]
    monkeypatch.setattr(offsite, "allowed", lambda cfg, now: True)

    # The hours end while a file is on its way: it stops at once, and a NAS that is not there yet is tried again soon.
    add("p2")
    open_until = [3]
    monkeypatch.setattr(offsite, "allowed", lambda cfg, now: open_until.__setitem__(0, open_until[0] - 1) or open_until[0] > 0)
    r = finish(db, engine, offsite.start(engine, rid, "scheduler"))
    assert "The rest follows" in str(a("GET", f"/api/runs/{r['id']}")) and not (tmp / "far" / repo.id / "points/v/p2.vmbp").exists()
    monkeypatch.setattr(offsite, "allowed", lambda cfg, now: True)
    now = time.time()
    db.set_setting(f"offsite_next:{rid}", now - 1)
    with monkeypatch.context() as m:
        m.setattr(offsite, "start", lambda *_: (_ for _ in ()).throw(OSError("off")))
        offsite.tick(engine, now)
    assert db.setting(f"offsite_next:{rid}") == now + 300
    db.set_setting(f"offsite_next:{rid}", None)

    # The whole copy is checked now and then.
    st = db.setting(f"offsite_state:{rid}")
    assert st["space"][1] > 0
    offsite.tick(engine, time.time())
    assert db.setting(f"offsite_state:{rid}")["checked"] == st["done"]
    offsite.tick(engine, time.time() + 31 * 86400)
    finish(db, engine, db.setting(f"offsite_state:{rid}")["run"])
    assert db.one("SELECT title FROM runs ORDER BY id DESC LIMIT 1")["title"].startswith("Check the copy of r on ")


def test_backups_come_back_from_the_other_side(world, monkeypatch):
    from vmbackup import offsite
    from vmbackup.repository import DiskReader

    db, engine, a, tmp, rid, repo, add = seeded(world)
    data = {p: add(p) for p in ("p1", "p2", "p3")}
    (tmp / "far").mkdir()
    monkeypatch.setattr(offsite, "prepare", lambda e, r, c, real=offsite.prepare: real(e, r, {**c, "allow_local": True}))
    a("PUT", f"/api/repos/{rid}/offsite", {"kind": "folder", "path": str(tmp / "far"), "proof": a.proof(db)})
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
    assert a("GET", f"/api/repos/{rid}/offsite/points") == []
    for p in ("p1", "p2"):
        repo.delete_point("v", p)
    repo.collect_garbage()
    packs = len(list(repo.path.glob("packs/*/*")))
    there = a("GET", f"/api/repos/{rid}/offsite/points")
    assert {p["point"] for p in there} == {"p1", "p2"} and there[0]["vm_name"] == "v" and there[0]["size"]
    a("POST", f"/api/repos/{rid}/offsite/bring", {"points": [{"vm_key": "v", "point": "../x"}]}, 422)
    finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/bring", {"points": [{"vm_key": "v", "point": "p1"}]})["run"])
    r = DiskReader(repo, repo.load_point("v", "p1")["disks"][0])
    assert r.pread(r.size, 0) == data["p1"] and len(list(repo.path.glob("packs/*/*"))) > packs
    p = next(x for x in a("GET", "/api/points") if x["id"] == "p1")
    assert p["kept"] == "Brought back from the offsite copy", "or the next run would remove it again"
    repo.collect_garbage()
    assert repo.verify_point(repo.load_point("v", "p1"))["errors"] == []
    assert [x["point"] for x in a("GET", f"/api/repos/{rid}/offsite/points")] == ["p2"]

    # Data that is on neither side is said plainly, and leaves no restore point behind that does not work.
    for f in (tmp / "far" / repo.id / "packs").rglob("*"):
        if f.is_file() and not (repo.path / f.relative_to(tmp / "far" / repo.id)).exists():
            f.unlink()
    r = finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/bring", {"points": [{"vm_key": "v", "point": "p2"}]})["run"], "failed")
    assert "neither side" in r["error"] and len(a("GET", "/api/points")) == 2


def test_an_old_or_full_offsite_copy_is_reported(world):
    from vmbackup import report

    db, engine, a, tmp, rid, repo, add = seeded(world)
    add("p1")
    db.set_setting(f"offsite:{rid}", {"enabled": True, "kind": "folder", "path": "/x/y"})
    old = time.time() - 9 * 86400
    db.set_setting(f"offsite_state:{rid}", {"done": old, "asof": old, "space": [10, 1000]})
    assert report.remote(engine, time.time())[0]["late"] is False, "the backup is new, so its copy may still be coming"
    title, text = report.summary(engine, 1)
    assert "only 0 GB free" in text and "Offsite copies:" in text
    then = time.time() + 4 * 86400
    later = report.remote(engine, then)
    assert later[0]["late"]
    assert "13 days old" in " ".join(report.problems({"vcenter": "", "repos": [], "vms": [], "remote": later}, then))
