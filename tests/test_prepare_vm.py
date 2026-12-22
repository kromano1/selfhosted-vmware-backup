"""The installer's vCenter step, against the simulator."""

import importlib.util
from pathlib import Path

import pytest
from pyVmomi import vim, vmodl

from vmbackup.vsphere import VCenter, VSphereError, fetch_fingerprint

spec = importlib.util.spec_from_file_location("prepare_vm", Path(__file__).parent.parent / "deploy/prepare-vm.py")
pre = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pre)


@pytest.fixture
def vm(vcsim, monkeypatch):
    vc = VCenter("127.0.0.1", "u", "p", fetch_fingerprint("127.0.0.1", vcsim), vcsim)
    v = vc.vm(vc.list_vms()[2].moref)
    vc.wait(v.ReconfigVM_Task(vim.vm.ConfigSpec(extraConfig=[vim.option.OptionValue(key=k, value="") for k in (pre.SETTING, pre.CYCLE)])))
    h = v.config.uuid.replace("-", "")  # as Linux shows it on newer VMs, with the first groups byte-swapped
    monkeypatch.setattr(pre, "own_uuid", lambda: h[6:8] + h[4:6] + h[2:4] + h[:2] + h[10:12] + h[8:10] + h[14:16] + h[12:14] + h[16:])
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
    talk(monkeypatch, "")
    assert pre.main() == 1
    asked = talk(monkeypatch, where, "n")
    with pytest.raises(VSphereError, match="before your password"):
        pre.main()
    assert not any("Password" in a for a in asked)
    talk(monkeypatch, where, "y", "u", "p", "")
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
