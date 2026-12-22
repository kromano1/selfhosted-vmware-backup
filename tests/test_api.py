import json
import secrets
import subprocess
import threading
import time

import pyotp
import pytest
from fastapi.testclient import TestClient

from vmbackup.api import create_app
from vmbackup.db import Database
from vmbackup.engine import Engine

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


def test_mfa_is_required_and_codes_work_once(world):
    app, db, _, a, _ = world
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
        if path in open_routes or path.startswith("/static"):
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
    a("POST", "/api/creds", {"name": "c", "user": "svc", "password": "hunter2hunter2"})
    raw = b"".join(p.read_bytes() for p in (tmp / "s").glob("db*"))
    assert phrase.encode() not in raw and b"hunter2" not in raw and PW.encode() not in raw
    assert "hunter2" not in json.dumps(a("GET", "/api/creds"))
    a("POST", f"/api/repos/{rid}/delete", {"proof": {"password": "wrong", "code": ""}}, 403)
    a("POST", f"/api/repos/{rid}/delete", {"proof": a.proof(db)})
    assert (tmp / "r" / "vmbackup-repo.json").exists(), "removing a repository never deletes its data"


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


def test_offsite_copy_is_a_working_repository(world):
    boto3 = pytest.importorskip("boto3")
    moto = pytest.importorskip("moto.server")
    from vmbackup import offsite
    from vmbackup.engine import Run
    from vmbackup.repository import BLOCK_SIZE, BlockMap, DiskReader, Repository, Session

    _, db, engine, a, tmp = world
    a.enrol()
    phrase = "a very secret passphrase"
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": phrase})["id"]
    repo = engine.repo(rid)
    data = secrets.token_bytes(BLOCK_SIZE)
    with Session(repo) as s:
        m = BlockMap(BLOCK_SIZE)
        m[0] = s.add(data)
        d = {"label": "Hard disk 1", "capacity": BLOCK_SIZE, "segments": m.save(s)}
        s.flush()
        repo.save_point({"id": "p", "vm_key": "v", "vm_name": "v", "created": time.time(), "disks": [d], "kind": "image"})
    srv = moto.ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    srv.start()
    try:
        url = "http://127.0.0.1:%d" % srv.get_host_and_port()[1]
        s3 = boto3.client("s3", endpoint_url=url, aws_access_key_id="k", aws_secret_access_key="s", region_name="us-east-1")
        s3.create_bucket(Bucket="backups", ObjectLockEnabledForBucket=True)
        body = {"endpoint": url, "bucket": "backups", "key": "k", "secret": "s", "lock_days": 7}
        a("PUT", f"/api/repos/{rid}/offsite", {**body, "allow_http": True, "proof": a.proof(db)})
        assert "secret" not in a("GET", "/api/repos")[0]["offsite"]
        run = Run(db, 1)
        offsite.mirror(engine, run, repo, db.setting(f"offsite:{rid}"))
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket="backups")["Contents"]]
        assert s3.head_object(Bucket="backups", Key=keys[0])["ObjectLockMode"] == "COMPLIANCE"
        for k in keys:
            f = tmp / "back" / k.split("/", 1)[1]
            f.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file("backups", k, str(f))
        back = Repository.open(tmp / "back", phrase, tmp / "bc", read_only=True)
        assert DiskReader(back, back.load_point("v", "p")["disks"][0]).pread(BLOCK_SIZE, 0) == data
        repo.delete_point("v", "p")
        repo.collect_garbage()
        offsite.mirror(engine, run, repo, db.setting(f"offsite:{rid}"))
        left = [o["Key"] for o in s3.list_objects_v2(Bucket="backups").get("Contents", [])]
        assert not any("/packs/" in k or "/points/" in k for k in left)
        assert s3.list_object_versions(Bucket="backups")["Versions"], "locked copies outlive the delete"
        with pytest.raises(offsite.OffsiteError):
            offsite.client(engine, {**db.setting(f"offsite:{rid}"), "allow_http": False})
    finally:
        srv.stop()
