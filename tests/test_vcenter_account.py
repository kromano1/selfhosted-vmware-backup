"""Making the backup account in vCenter with an administrator's sign-in, and keeping its password fresh."""

import re
import time

import pytest
from fake_sso import Sso
from test_vcenter_check import client, steps  # noqa: F401

from vmbackup import alerts, cli, vcenter_account, vcenter_role
from vmbackup.vcenter_account import DAY, Directory, make_password
from vmbackup.vsphere import VCenter, fetch_fingerprint

ADMIN = {"admin": "administrator@vsphere.local", "admin_password": "Admin&<1>"}


@pytest.fixture
def sso(vcsim, tmp_path, env):
    cli.make_certificate(tmp_path / "server.crt", tmp_path / "server.key")
    s = Sso(vcsim, tmp_path / "server.crt", tmp_path / "server.key")
    s.fp = fetch_fingerprint("127.0.0.1", s.port)
    s.form = {"name": "vc2", "host": "127.0.0.1", "port": s.port, "fingerprint": s.fp, "proxy_uuid": env.proxy.uuid, **ADMIN}
    yield s
    s.server.shutdown()
    am = env.vc.si.content.authorizationManager
    for r in [r for r in am.roleList if r.name == "VM Backup"]:
        am.RemoveAuthorizationRole(r.roleId, False)


def saved(env, name="vc2"):
    v = env.db.one("SELECT * FROM vcenters WHERE name=?", name)
    return v and {**v, "pw": env.db.unseal(v["password"], f"vcenter:{v['host']}")}


def test_from_nothing_to_a_connected_vcenter(client, env, sso):  # noqa: F811
    r = client("POST", "/api/vcenters/setup", sso.form)
    v = saved(env)
    assert r["user"] == v["user"] == "svc-vmbackup@vsphere.local" and r["days"] == 90
    assert sso.users["svc-vmbackup"] == v["pw"] and len(v["pw"]) == 20
    assert steps(r["test"])["Sign in"][0]
    assert v["pw"] not in str(r) and not env.db.one("SELECT 1 FROM audit WHERE detail LIKE ? OR detail LIKE '%Admin&%'", f"%{v['pw']}%")
    am, root = env.vc.si.content.authorizationManager, env.vc.si.content.rootFolder
    role = next(x for x in am.roleList if x.name == "VM Backup")
    assert {p for _, _, g in vcenter_role.ROLE for p in g} & {p.privId for p in am.privilegeList} <= set(role.privilege)
    p = next(p for p in am.RetrieveEntityPermissions(root, False) if p.roleId == role.roleId)
    assert p.principal == "VSPHERE.LOCAL\\svc-vmbackup" and p.propagate and not p.group
    a = next(x for x in client("GET", "/api/vcenters") if x["name"] == "vc2")["account"]
    assert 44 < (a["next"] - time.time()) / DAY < 46 and 89 < (a["ends"] - time.time()) / DAY < 91


def test_an_account_that_exists_is_not_touched_without_asking(client, env, sso):  # noqa: F811
    sso.users["svc-vmbackup"] = "theirs"
    assert client("POST", "/api/vcenters/setup", sso.form) == {"exists": True, "user": "svc-vmbackup@vsphere.local"}
    assert sso.users["svc-vmbackup"] == "theirs" and not saved(env)
    client("POST", "/api/vcenters/setup", {**sso.form, "reset": True})
    assert sso.users["svc-vmbackup"] == saved(env)["pw"] != "theirs"


def test_what_goes_wrong_is_said_and_changes_nothing(client, env, sso):  # noqa: F811
    def no(want, **kw):
        r = client("POST", "/api/vcenters/setup", {**sso.form, **kw}, 502)
        assert want in str(r), r

    no("rejected the password of administrator", admin_password="wrong")
    no("no VM with that UUID", proxy_uuid="0" * 32)
    no("Choose another name", account="Administrator")
    no("own domain, vsphere.local", account="svc-vmbackup@corp.example")
    no("certificate changed", fingerprint="ab" * 32)
    sso.users["joe"] = "joe"
    no("not allowed to make users", admin="joe@vsphere.local", admin_password="joe")
    client("POST", "/api/vcenters/setup", {**sso.form, "account": "a<b"}, 422)
    client("POST", "/api/vcenters/setup", {k: v for k, v in sso.form.items() if k != "host"}, 400)
    assert set(sso.users) == {"administrator", "joe"} and not saved(env)


def test_vcenters_clock_counts(env, sso, monkeypatch):
    sso.skew = -7200
    paths = "/sts/STSService/vsphere.local", "/sso-adminserver/sdk/vsphere.local"
    with pytest.raises(vcenter_account.AccountError, match="no token"), Directory("127.0.0.1", sso.port, sso.fp, *paths, *ADMIN.values()):
        pass
    real = vcenter_account.Directory
    behind = vcenter_account.timedelta(seconds=-7200)
    monkeypatch.setattr(vcenter_account, "Directory", lambda *a: real(*a[:-1], a[-1] + behind))
    vc = VCenter("127.0.0.1", *ADMIN.values(), sso.fp, sso.port)
    with vcenter_account.directory(vc, ADMIN["admin_password"]) as d:
        assert d.has("administrator") and not d.has("nobody")


def test_repair_and_new_password_for_a_connected_one(client, env, sso):  # noqa: F811
    vid = client("POST", "/api/vcenters/setup", sso.form)["id"]
    before = saved(env)["pw"]
    am, root = env.vc.si.content.authorizationManager, env.vc.si.content.rootFolder
    am.RemoveEntityPermission(root, "VSPHERE.LOCAL\\svc-vmbackup", False)
    role = next(x for x in am.roleList if x.name == "VM Backup")
    am.UpdateAuthorizationRole(role.roleId, "VM Backup", ["Network.Assign", "Global.Diagnostics"])
    assert steps(client("POST", f"/api/vcenters/{vid}/setup", ADMIN)["test"])["Sign in"][0]
    assert saved(env)["pw"] == before
    now = next(x for x in am.roleList if x.name == "VM Backup")
    assert {"Global.Diagnostics", "VirtualMachine.State.CreateSnapshot"} <= set(now.privilege)  # what was added by hand stays
    assert any(p.principal == "VSPHERE.LOCAL\\svc-vmbackup" for p in am.RetrieveEntityPermissions(root, False))
    env.engine.vcenter(vid).about()
    client("POST", f"/api/vcenters/{vid}/setup", {**ADMIN, "reset": True})
    assert sso.users["svc-vmbackup"] == saved(env)["pw"] != before
    vc = env.engine.vcenter(vid)
    vc.close()
    vc.about()  # signs in again with the new one
    # A password typed by a person is that person's to look after.
    form = {k: sso.form[k] for k in ("name", "host", "port", "fingerprint", "proxy_uuid")}
    client("PUT", f"/api/vcenters/{vid}", {**form, "user": "svc-vmbackup@vsphere.local", "password": saved(env)["pw"]})
    assert next(x for x in client("GET", "/api/vcenters") if x["id"] == vid)["account"] is None
    client("POST", "/api/vcenters/999/setup", ADMIN, 404)


def test_a_rejected_sign_in_says_why(client, env, sso):  # noqa: F811
    client("POST", "/api/vcenters/setup", sso.form)
    b = {k: sso.form[k] for k in ("host", "port", "fingerprint", "proxy_uuid")} | {"user": "svc-vmbackup@vsphere.local", "password": "typo"}

    def why(**kw):
        return steps(client("POST", "/api/vcenters/test", {**b, **kw}))["Sign in"][1]

    assert "typing mistake" in why() and "not about its permissions" in why()
    assert "needs its domain" in why(user="svc-vmbackup")
    sso.state["svc-vmbackup"] = "User account locked: {Name: svc-vmbackup, Domain: vsphere.local}"
    assert "has locked svc-vmbackup@vsphere.local" in why()
    sso.state["svc-vmbackup"] = "Password of the user logging on is expired. :: User password expired"
    assert "has expired" in why()


def age(env, vid, days, **more):
    s = env.db.setting(vcenter_account.key(vid))
    env.db.set_setting(vcenter_account.key(vid), {**s, "changed": s["changed"] - days * DAY, "next": 0, **more})


def tick(env):
    vcenter_account.tick(env.engine, time.time())
    with vcenter_account._busy:
        pass
    return env.db.setting(vcenter_account.key(saved(env)["id"]))


def test_a_new_password_comes_in_time(client, env, sso):  # noqa: F811
    vid = client("POST", "/api/vcenters/setup", sso.form)["id"]
    first = saved(env)["pw"]
    env.engine.vcenter(vid).about()
    tick(env)
    assert saved(env)["pw"] == first
    age(env, vid, 46)
    s = tick(env)
    assert sso.users["svc-vmbackup"] == saved(env)["pw"] != first and time.time() - s["changed"] < 60 and "pending" not in s
    env.engine.vcenter(vid).close()
    env.engine.vcenter(vid).about()
    assert env.db.one("SELECT 1 FROM audit WHERE action='vCenter password renewed'")
    sso.days = 0  # a policy without an end
    age(env, vid, 46)
    tick(env)
    now = saved(env)["pw"]
    age(env, vid, 5000)
    tick(env)
    assert saved(env)["pw"] == now


@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_change_that_is_cut_short_does_not_lock_us_out(client, env, sso, moment):  # noqa: F811
    vid = client("POST", "/api/vcenters/setup", sso.form)["id"]
    first = saved(env)["pw"]
    age(env, vid, 46)
    sso.broken = moment
    s = tick(env)
    assert s["pending"] and "did not answer" in s["error"] and s["next"] - time.time() < 700 and saved(env)["pw"] == first
    assert (sso.users["svc-vmbackup"] == first) == (moment == "before")
    sso.broken = ""
    env.db.set_setting(vcenter_account.key(vid), {**s, "next": 0})
    s = tick(env)
    assert sso.users["svc-vmbackup"] == saved(env)["pw"] != first and "pending" not in s and "error" not in s


def test_people_hear_of_it_when_it_keeps_failing(client, env, sso, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(alerts, "send", lambda db, m, before: sent.append(m) or [])
    vid = client("POST", "/api/vcenters/setup", sso.form)["id"]
    sso.broken = "no"
    age(env, vid, 50)
    s = tick(env)
    assert "Too soon" in s["error"] and "pending" not in s and not sent  # there is time
    age(env, vid, 30)
    tick(env)
    age(env, vid, 0)
    tick(env)
    assert len(sent) == 1 and "runs out in about" in str(sent[0])
    age(env, vid, 9)
    tick(env)
    assert len(sent) == 2
    client("POST", f"/api/vcenters/{vid}/setup", {**ADMIN, "reset": True})
    assert next(x for x in client("GET", "/api/vcenters") if x["id"] == vid)["account"]["error"] == ""


def test_from_the_command_line(client, env, sso, monkeypatch, capsys, tmp_path):  # noqa: F811
    monkeypatch.setattr(cli, "open_db", lambda state: env.db)
    monkeypatch.setattr("vmbackup.vsphere.VCenter", env.engine.vcenter_factory)
    monkeypatch.setattr(vcenter_account, "own_uuid", lambda: env.proxy.uuid)
    monkeypatch.setattr(cli.getpass, "getpass", lambda q: ADMIN["admin_password"])
    asked = []

    def go(*answers, args=()):
        left = list(answers)
        monkeypatch.setattr("builtins.input", lambda q: asked.append(q) or left.pop(0))
        monkeypatch.setattr("sys.argv", ["vmbackup", "add-vcenter", *args])
        code = cli.main()
        assert not left
        return code, capsys.readouterr()

    code, out = go(f"127.0.0.1:{sso.port}", "n")
    assert code == 1 and "Nothing was changed" in out.out and len(sso.users) == 1
    code, out = go(f"127.0.0.1:{sso.port}", "", "", "", args=["--name", "vc2"])
    v = saved(env)
    assert code == 0 and v["user"] == "svc-vmbackup@vsphere.local" and sso.users["svc-vmbackup"] == v["pw"], out
    assert v["pw"] not in out.out and "Admin&" not in out.out and asked[-1] == "Name for the backup account [svc-vmbackup]: "
    vc = env.engine.vcenter(v["id"])
    vc.about()
    args = ["--host", f"127.0.0.1:{sso.port}", "--admin", ADMIN["admin"]]
    assert go("", args=args)[0] == 0 and saved(env)["pw"] == v["pw"]  # only the permissions
    assert go("y", args=args)[0] == 0 and saved(env)["pw"] == sso.users["svc-vmbackup"] != v["pw"]
    vc.close()
    env.engine.vcenter(v["id"]).about()  # a running server notices the new password
    env.db.x("DELETE FROM vcenters WHERE name='vc2'")
    assert go("", "", "n", args=args)[0] == 1 and not saved(env)  # it is there already, and they say no
    monkeypatch.setattr(cli.getpass, "getpass", lambda q: "wrong")
    code, out = go("", "", args=args)
    assert code == 1 and "rejected the password" in out.err


def test_passwords_fit_the_policy():
    p = {"min": 8, "max": 20, "upper": 2, "lower": 2, "digit": 3, "special": 2}
    seen = {make_password(p) for _ in range(200)}
    assert len(seen) == 200 and {len(x) for x in seen} == {20}
    for x in seen:
        assert len(re.findall("[0-9]", x)) >= 3 and len(re.findall("[A-Z]", x)) >= 2 and len(re.findall(r"[^\w]|_", x)) >= 2
        assert not re.search(r"(.)\1", x)
    assert len(make_password({**p, "max": 64})) == 40 and len(make_password({**p, "min": 50, "max": 64})) == 50


def test_the_simulators_own_service(client, env, vcsim):  # noqa: F811
    """VMware's own simulator reads the same messages. It is looser about passwords."""
    v = env.db.one("SELECT * FROM vcenters")
    vc = env.engine.vcenter_factory(v["host"], "user", "pass", v["fingerprint"], v["port"])
    with vcenter_account.directory(vc, "pass") as d:
        name = f"svc-{time.time_ns()}"
        assert not d.has(name)
        d.add(name, "Secret!1")
        assert d.has(name) and d.policy()["days"] is None
    vc.close()
