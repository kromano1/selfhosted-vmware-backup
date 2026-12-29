"""The console's Test button, against the simulator."""

import pytest
from pyVmomi import vim
from test_api import PW, Client

from vmbackup import vcenter_role
from vmbackup.api import create_app
from vmbackup.vsphere import LoginRejected, VCenter


@pytest.fixture
def client(env, tmp_path):
    code = tmp_path / "code"
    code.write_text("setupsetup")
    c = Client(create_app(env.db, env.engine, code, "ab" * 32))
    c("POST", "/api/setup", {"token": "setupsetup", "name": "alex", "password": PW})
    c("POST", "/api/login", {"name": "alex", "password": PW})
    return c


def steps(r):
    return {s["name"]: (s["ok"], s["detail"]) for s in r["steps"]}


def saved(env):
    return env.db.one("SELECT * FROM vcenters")


def test_a_good_account(client, env):
    vm = env.vc.vm(env.proxy.moref)
    on = [vim.option.OptionValue(key="disk.enableUUID", value="TRUE")]
    env.vc.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(extraConfig=on)))
    r = client("POST", f"/api/vcenters/{saved(env)['id']}/test")
    s = steps(r)
    assert r["ok"], r
    assert s["Sign in"][0] and s["Find this backup server"] == (True, env.proxy.name) and s["Unique disk IDs"][0]
    assert {u for u, _, _ in vcenter_role.ROLE} < set(s)
    assert env.db.one("SELECT 1 FROM audit WHERE action='vCenter tested'")


def test_missing_permissions_are_named(client, env, monkeypatch):
    lack = {"VirtualMachine.State.CreateSnapshot", "Host.Config.Storage"}
    monkeypatch.setattr(VCenter, "missing_privileges", lambda self, wanted: lack & set(wanted))
    r = client("POST", f"/api/vcenters/{saved(env)['id']}/test")
    s = steps(r)
    assert not r["ok"]
    assert s["Back up VMs"] == (False, "Virtual machine > Snapshot management > Create snapshot")
    assert s["Run a VM from a backup"] == (False, "Host > Configuration > Storage partition configuration")
    lack.remove("VirtualMachine.State.CreateSnapshot")
    s = client("POST", f"/api/vcenters/{saved(env)['id']}/test")["steps"]
    assert [x["name"] for x in s if not x["ok"] and x["optional"]] == ["Run a VM from a backup"]


def test_the_form_before_saving(client, env, monkeypatch):
    v = saved(env)
    b = {"host": v["host"], "port": v["port"], "user": v["user"], "fingerprint": v["fingerprint"], "proxy_uuid": env.proxy.uuid}
    client("POST", "/api/vcenters/test", b, 400)  # no password typed, and nothing saved to use
    assert steps(client("POST", "/api/vcenters/test", {**b, "password": "x"}))["Sign in"][0]
    assert steps(client("POST", "/api/vcenters/test", {**b, "id": v["id"]}))["Sign in"][0]
    for other in ({"host": "elsewhere.example"}, {"port": 444}, {"user": "someone"}):
        client("POST", "/api/vcenters/test", {**b, "id": v["id"], **other}, 400)  # a saved password never goes anywhere new
    r = client("POST", "/api/vcenters/test", {**b, "password": "x", "proxy_uuid": "0" * 32})
    assert not r["ok"] and not steps(r)["Find this backup server"][0]
    r = client("POST", "/api/vcenters/test", {**b, "password": "x", "fingerprint": "ab" * 32})
    assert not r["ok"] and list(steps(r)) == ["Sign in"]

    def reject(self):
        raise LoginRejected("vCenter rejected the user name or password")

    monkeypatch.setattr(VCenter, "about", reject)
    r = client("POST", "/api/vcenters/test", {**b, "password": "x"})
    assert not r["ok"] and steps(r)["Sign in"][1].startswith("vCenter rejected the user name or password. ")
    assert len(env.db.q("SELECT 1 FROM vcenters")) == 1
