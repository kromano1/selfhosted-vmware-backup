"""Instant recovery, boot tests and replicas against the simulator, with a real NFS client."""

import secrets
import shutil
import subprocess
import time

import pytest
from pyVmomi import vim

from test_engine import MB, fill, job, latest
from vmbackup import instant
from vmbackup.engine import EngineError
from vmbackup.nfs import NFSServer
from vmbackup.repository import RepositoryBusy
from vmbackup.vsphere import VCenter


@pytest.fixture
def nfs(env, monkeypatch):
    env.engine.nfs_factory = lambda: NFSServer("127.0.0.1", 0, portmap=False)
    env.engine.poll = 0.1
    env.db.set_setting("nfs_address", "127.0.0.1")
    monkeypatch.setattr(VCenter, "host_addresses", staticmethod(lambda h: {"127.0.0.1"}))
    # The simulator uses the local path as the datastore's folder, so point it at the real one.
    real = VCenter.mount_nfs

    def mount(self, host, address, path, name):
        try:
            return real(self, host, address, path, str(env.engine.state / "instant" / name))
        except KeyError:  # some simulator versions leave the type out of the reply
            return vim.Datastore(next(d["id"] for d in self.list_targets()["datastores"] if d["name"] == name), self.si._stub)

    monkeypatch.setattr(VCenter, "mount_nfs", mount)

    env.unmounted = []

    def unmount(self, host, datastore):  # the simulator cannot remove datastores, so record the request
        env.unmounted.append(datastore._moId)

    monkeypatch.setattr(VCenter, "unmount", unmount)
    yield env
    for n in list(instant.live):
        instant.end(env.engine, n)


def host(e):
    return e.vc.vm(e.vm.moref).runtime.host._moId


def test_run_from_backup_and_discard(nfs):
    e = nfs
    want = fill(e, 0, 3 * MB)
    e.wait(e.engine.run_job(job(e), "t"))
    p = latest(e)
    name = "instant-" + secrets.token_hex(2)
    out = []
    t = {"name": name, "host": host(e), "power_on": True}
    e.wait(e.engine.start("restore", "x", "t",
           lambda r: out.append(instant.begin(e.engine, r, 1, e.vm.instance_uuid, p["id"], e.vid, t))))  # fmt: skip
    s = instant.live[out[0]]
    assert e.vc.vm(s["vm"]).runtime.powerState == "poweredOn"
    disks = VCenter.disks(e.vc.vm(s["vm"]).config)[0]
    assert len(disks) == 2 and all(d.file.startswith(f"[{out[0]}]") for d in disks)
    if shutil.which("nfs-cp"):
        port = instant._server.port
        dst = e.storage.root / "copied"
        url = f"nfs://127.0.0.1/{out[0]}/disk1-flat.vmdk?nfsport={port}&mountport={port}"
        subprocess.run(["nfs-cp", url, str(dst)], check=True, capture_output=True)
        assert dst.read_bytes()[: 3 * MB] == want
    # Cleanup and new backups must carry on while it runs.
    began = time.monotonic()
    with pytest.raises(RepositoryBusy):
        e.engine.repo(1).collect_garbage(wait=0.1)
    e.wait(e.engine.run_job(job(e), "t"))
    assert time.monotonic() - began < 20
    store = s["ds"]
    instant.end(e.engine, out[0])
    assert not any(v.name == name for v in e.vc.list_vms())
    assert store in e.unmounted
    assert instant._server is None and not (e.engine.state / "instant" / out[0]).exists()


def test_boot_test_reports_both_ways(nfs, monkeypatch):
    e = nfs
    fill(e, 0, MB)
    j = job(e, boot_test={"host": host(e), "minutes": 0})
    r = e.wait(e.engine.run_job(j, "t"), ("failed",))
    assert "boot test failed" in r["stats"]
    assert not any(v.name.startswith("boot-test") for v in e.vc.list_vms())


def test_replica_follows_the_source(nfs):
    e = nfs
    ds = next(d for d in e.vc.list_targets()["datastores"] if d["name"] == "LocalDS_0")["id"]
    fill(e, 0, 2 * MB)
    suffix = "_r" + secrets.token_hex(2)
    j = job(e, replica={"host": host(e), "datastore": ds, "suffix": suffix})
    e.wait(e.engine.run_job(j, "t"))
    rep = instant.replicas(e.engine)[0]
    info = next(v for v in e.vc.list_vms() if v.instance_uuid == rep["uuid"])
    vm = e.vc.vm(info.moref)
    big = VCenter.disks(vm.config)[0][-1]
    src = e.storage.path(e.disk.file)
    assert e.storage.path(big.file).read_bytes() == src.read_bytes()
    fill(e, MB, 100)
    e.storage.write(big.file, 9 * MB, b"someone booted the replica")
    e.wait(e.engine.run_job(j, "t"))
    assert e.storage.path(big.file).read_bytes() == src.read_bytes(), "drift is repaired"
    e.wait(e.engine.start("restore", "f", "t", lambda r: instant.failover(e.engine, r, rep["key"], True)))
    assert vm.runtime.powerState == "poweredOn"
    nic = next(d for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard)) if any(
        isinstance(d, vim.vm.device.VirtualEthernetCard) for d in vm.config.hardware.device) else None  # fmt: skip
    assert nic is None or nic.connectable.startConnected
    r = e.wait(e.engine.run_job(j, "t"), ("failed",))
    assert "powered on, so it was not updated" in r["stats"], "a live failover is never overwritten"
    assert rep["uuid"] not in {v.instance_uuid for v in e.engine.select_vms({"vcenter": e.vid, "select": "all"})}
    e.vc.destroy(vm)


def test_single_disk_restore(nfs):
    e = nfs
    fill(e, 0, MB)
    e.wait(e.engine.run_job(job(e), "t"))
    p = latest(e)
    vm = e.vc.vm(e.vm.moref)
    n = len(VCenter.disks(vm.config)[0])
    r = e.wait(e.engine.restore_disk(1, e.vm.instance_uuid, p["id"], len(p["disks"]) - 1, e.vid, e.vm.moref, "t"), ("failed",))
    assert "Power that VM off" in r["error"] and len(VCenter.disks(vm.config)[0]) == n
    e.vc.power_off(vm, 0)
    e.wait(e.engine.restore_disk(1, e.vm.instance_uuid, p["id"], len(p["disks"]) - 1, e.vid, e.vm.moref, "t"))
    new = VCenter.disks(vm.config)[0][-1]
    assert e.storage.path(new.file).read_bytes() == e.storage.path(e.disk.file).read_bytes()
    key = new.key
    dev = next(d for d in vm.config.hardware.device if d.key == key)
    s = vim.vm.device.VirtualDeviceSpec(operation="remove", device=dev)
    e.vc.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[s])))


def test_discard_never_deletes_a_moved_vm(nfs, monkeypatch):
    e = nfs
    fill(e, 0, MB)
    e.wait(e.engine.run_job(job(e), "t"))
    t = {"name": "i-" + secrets.token_hex(2), "host": host(e), "power_on": False}
    out = []
    e.wait(e.engine.start("restore", "x", "t", lambda r: out.append(
        instant.begin(e.engine, r, 1, e.vm.instance_uuid, latest(e)["id"], e.vid, t))))  # fmt: skip
    s = instant.live[out[0]]
    ds, s["ds"] = s["ds"], "datastore-other"
    with pytest.raises((instant.InstantError, EngineError), match="other datastores"):
        instant.end(e.engine, out[0])
    assert e.vc.vm(s["vm"])
    s["ds"] = ds
