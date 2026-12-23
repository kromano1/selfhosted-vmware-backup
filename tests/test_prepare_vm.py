"""The installer's vCenter step, against the simulator."""

import importlib.util
from pathlib import Path

import pytest
from pyVmomi import vim, vmodl

from vmbackup.vsphere import LoginRejected, VCenter, VSphereError, fetch_fingerprint

spec = importlib.util.spec_from_file_location("prepare_vm", Path(__file__).parent.parent / "deploy/prepare-vm.py")
pre = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pre)


def no_dns(real):
    def look(host, *a, **kw):
        if host in ("vcenter", "vcsa"):
            raise OSError("unknown name")
        return real(host, *a, **kw)

    return look


@pytest.fixture
def vm(vcsim, monkeypatch, tmp_path):
    vc = VCenter("127.0.0.1", "u", "p", fetch_fingerprint("127.0.0.1", vcsim), vcsim)
    v = vc.vm(vc.list_vms()[2].moref)
    vc.wait(v.ReconfigVM_Task(vim.vm.ConfigSpec(extraConfig=[vim.option.OptionValue(key=k, value="") for k in (pre.SETTING, pre.CYCLE)])))
    h = v.config.uuid.replace("-", "")  # as Linux shows it on newer VMs, with the first groups byte-swapped
    monkeypatch.setattr(pre, "own_uuid", lambda: h[6:8] + h[4:6] + h[2:4] + h[:2] + h[10:12] + h[8:10] + h[14:16] + h[12:14] + h[16:])
    monkeypatch.setattr(pre, "LAST", tmp_path / "etc/last-vcenter")
    monkeypatch.setattr(pre.socket, "getaddrinfo", no_dns(pre.socket.getaddrinfo))
    yield v
    vc.close()


def talk(monkeypatch, *answers):
    left, asked = list(answers), []

    def reply(question=""):
        asked.append(question)
        return left.pop(0)

    monkeypatch.setattr("builtins.input", reply)
    monkeypatch.setattr(pre.getpass, "getpass", reply)
    return asked


def test_turns_it_on_once(vm, vcsim, monkeypatch, capsys):
    where = f"https://127.0.0.1:{vcsim}/"
    talk(monkeypatch, where, "y", "u", "secret-pw", "y", "y")
    assert pre.main() == 0
    s = pre.settings(vm)
    assert s["disk.enableuuid"] == "true" and s["vmx.reboot.powercycle"] == "true"
    talk(monkeypatch, where, "y", "u", "secret-pw")
    assert pre.main() == 1  # already on: explains, and changes nothing
    out = capsys.readouterr().out
    assert "plain restart is not enough" in out and "secret-pw" not in out and fetch_fingerprint("127.0.0.1", vcsim).upper() in out


def test_every_no_leaves_the_vm_alone(vm, vcsim, monkeypatch):
    where = f"127.0.0.1:{vcsim}"
    talk(monkeypatch, "", "s")  # with nothing to suggest, Enter asks again
    assert pre.main() == 1
    asked = talk(monkeypatch, where, "n")
    with pytest.raises(VSphereError, match="before your password"):
        pre.main()
    assert not any("Password" in a for a in asked)
    talk(monkeypatch, where, "y", "u", "p", "what?", "n")
    assert pre.main() == 1
    assert pre.settings(vm).get("disk.enableuuid") != "true"


def test_wrong_vcenter_and_refusals_are_explained(vm, vcsim, monkeypatch):
    monkeypatch.setattr(pre, "own_uuid", lambda: "0" * 32)
    talk(monkeypatch, f"127.0.0.1:{vcsim}", "y", "u", "p")
    with pytest.raises(VSphereError, match="not in that vCenter"):
        pre.main()

    class VC:
        def wait(self, task, timeout):
            raise task

    class VM:
        def __init__(self, e):
            self.ReconfigVM_Task = lambda spec: e

    for e, text in ((vim.fault.NoPermission(), "may not change"), (vim.fault.InvalidPowerState(), "only while the VM is off"),
                    (vmodl.fault.InvalidArgument(), "refused")):  # fmt: skip
        with pytest.raises(VSphereError, match=text):
            pre.turn_on(VC(), VM(e))


def test_a_wrong_password_or_address_can_be_corrected(vm, vcsim, monkeypatch, capsys):
    users = []

    class Strict(VCenter):
        def about(self):
            users.append(self.user)
            if self._password != "right":
                raise LoginRejected("vCenter rejected the user name or password")
            return super().about()

    monkeypatch.setattr(pre, "VCenter", Strict)
    where = f"127.0.0.1:{vcsim}"
    talk(monkeypatch, "not an address!", "127.0.0.1:1", where, "y", "me@vsphere.local", "wrong", "", "right", "y", "n")
    assert pre.main() == 3
    assert users == ["me@vsphere.local"] * 2 and pre.settings(vm)["disk.enableuuid"] == "true"
    out = capsys.readouterr().out
    assert "That is not an address" in out and "No answer from 127.0.0.1 on port 1" in out and "not your Ubuntu one" in out
    talk(monkeypatch, where, "y", "me", "a", "", "b", "", "c")
    with pytest.raises(LoginRejected, match="after 3 tries"):
        pre.main()
    assert len(users) == 5


def test_enter_accepts_every_default(vm, vcsim, monkeypatch):
    pre.LAST.parent.mkdir()
    pre.LAST.write_text(f"127.0.0.1:{vcsim}\n")
    asked = talk(monkeypatch, "", "", "", "pw", "", "")
    assert pre.main() == 0
    assert pre.settings(vm)["disk.enableuuid"] == "true"
    assert f"[127.0.0.1:{vcsim}]" in asked[0] and "[administrator@vsphere.local]" in asked[2] and "[Y/n]" in asked[4]


def test_the_address_is_remembered_or_found(vm, vcsim, monkeypatch):
    talk(monkeypatch, f"127.0.0.1:{vcsim}", "n")
    with pytest.raises(VSphereError):
        pre.main()
    assert pre.likely_server() == f"127.0.0.1:{vcsim}"
    pre.LAST.unlink()
    assert pre.likely_server() == ""
    monkeypatch.setattr(pre.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "vcenter.example.lan.", ("10.0.0.5", 443))])
    assert pre.likely_server() == "vcenter.example.lan"
