"""Instant recovery, boot tests and replicas against the simulator, with a real NFS client."""

import json
import secrets
import shutil
import subprocess
import threading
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
    if nic:
        e.vc.power_off(vm, 0)
        e.wait(e.engine.start("restore", "f", "t", lambda r: instant.failover(e.engine, r, rep["key"], False)))
        nic = next(d for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard))
        assert not nic.connectable.startConnected, "disconnected, also when it was connected the last time"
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


def start(e, name, **t):
    out = []
    t = {"name": name, "host": host(e), "power_on": True, "user": "t", **t}
    r = e.wait(e.engine.start("restore", f"Start {name}", "t",
               lambda r: out.append(instant.begin(e.engine, r, 1, e.vm.instance_uuid, latest(e)["id"], e.vid, t))))  # fmt: skip
    return out[0], json.loads(r["stats"])


@pytest.fixture
def moving(nfs, monkeypatch):
    """A backup to start, and a stand-in for Storage vMotion that a test can hold up."""
    e = nfs
    fill(e, 0, 3 * MB)
    e.wait(e.engine.run_job(job(e), "t"))
    e.go, e.seen, e.asked = threading.Event(), [], []

    def migrate(self, vm, datastore, progress=None, thin=True):
        e.asked.append((datastore, thin))
        s = next(s for s in instant.live.values() if s["vm"] == vm._moId)
        for p in range(0, 100, 10):
            progress(p)
            for d in s["_export"].disks.values():
                d.pread(MB, 0)
            time.sleep(0.02)
        while not e.go.wait(0.02):
            progress(90)
        s["ds"] = "moved-away"

    monkeypatch.setattr(VCenter, "migrate", migrate)
    e.target = next(d for d in e.vc.list_targets()["datastores"] if d["name"] == "LocalDS_0")["id"]
    return e


def test_a_started_vm_moves_to_storage_by_itself(moving):
    e = moving
    name = "z-auto-" + secrets.token_hex(2)
    session, stats = start(e, name, move_to=e.target)
    s = instant.live[session]
    assert s["state"] == "moving" and s["run"] == stats["next"] and e.db.setting("instant")[0]["move_to"] == e.target
    assert s["need"] == 3 * MB and s["size"] == 24 * MB + s["_export"].disks["disk0-flat.vmdk"].size
    run = e.engine.active[s["run"]]
    while run.stats["done"] < s["size"] * 0.9 - 1:
        time.sleep(0.02)
    assert run.stats["total"] == s["size"] and "LocalDS_0" in run.stats["now"]
    with pytest.raises(instant.InstantError, match="already being moved"):
        instant.move(e.engine, session, e.target, "t")
    assert run.id in e.engine.active, "asking twice does not disturb it"
    e.go.set()
    r = e.wait(s["run"])
    assert r["kind"] == "move" and e.asked == [(e.target, True)]
    assert session not in instant.live and any(v.name == name for v in e.vc.list_vms()), "the VM stays, the temporary store goes"
    e.vc.destroy(e.vc.vm(next(v.moref for v in e.vc.list_vms() if v.name == name)))


def test_a_move_can_be_cancelled_and_the_vm_runs_on(moving):
    e = moving
    session, _ = start(e, "z-stop-" + secrets.token_hex(2), move_to=e.target)
    s = instant.live[session]
    run = e.engine.active[s["run"]]
    run.cancel.set()
    e.wait(run.id, ("cancelled",))
    assert s["state"] == "running" and not s["move_to"] and session in instant.live
    assert not e.db.setting("instant")[0]["move_to"], "a restart does not start it again"


def test_a_move_goes_on_after_a_restart(moving):
    e = moving
    session, _ = start(e, "z-again-" + secrets.token_hex(2))
    s = instant.live[session]
    assert s["state"] == "running" and not e.asked
    s["move_to"] = e.target
    instant.carry_on(e.engine)
    assert s["state"] == "moving"
    e.go.set()
    e.wait(s["run"])
    assert session not in instant.live


def test_no_room_is_said_before_the_vm_starts(moving, monkeypatch):
    e = moving
    real = instant._room
    monkeypatch.setattr(instant, "_room", lambda vc, h, ds, need: real(vc, h, ds, 10**15))
    n = "z-full-" + secrets.token_hex(2)
    t = {"name": n, "host": host(e), "power_on": True, "move_to": e.target}
    r = e.wait(e.engine.start("restore", "x", "t", lambda r: instant.begin(
        e.engine, r, 1, e.vm.instance_uuid, latest(e)["id"], e.vid, t)), ("failed",))  # fmt: skip
    assert "GB free, and this VM needs about" in r["error"] and not any(v.name == n for v in e.vc.list_vms()) and not instant.live


def test_cancelling_stops_the_task_in_vcenter(env):
    class Task:
        def __init__(self):
            self.state, self.stopped = "running", 0
            self.info = self
            self.progress, self.error, self.descriptionId = 5, RuntimeError("cancelled"), "x"

        def CancelTask(self):  # noqa: N802
            self.stopped += 1
            self.state = "error"

    def progress(p):
        raise KeyboardInterrupt

    t = Task()
    with pytest.raises(KeyboardInterrupt):
        env.vc.wait(t, 5, progress)
    assert t.stopped == 1
