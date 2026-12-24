"""End-to-end fixtures: a real pyVmomi client against the govmomi vCenter simulator.

Set VCSIM to a vcsim binary to run them. The simulator has no guest OS, no block-level data and
no changed block tracking, so those three seams are replaced with files that behave like disks.
"""

import os
import re
import secrets
import socket
import subprocess
import time
from pathlib import Path

import pytest
from pyVmomi import vim

from vmbackup.db import Database
from vmbackup.engine import Engine
from vmbackup.repository import BLOCK_SIZE, Repository
from vmbackup.vsphere import VCenter, fetch_fingerprint

MB = BLOCK_SIZE


class FakeStorage:
    """Backs each VMDK with a sparse file, and tracks writes the way ESXi does."""

    def __init__(self, root: Path):
        self.root = root
        self.epoch: dict[str, int] = {}
        self.writes: dict[str, list[tuple[int, int, int]]] = {}
        self.log: list[str] = []
        self.fail_attach = False

    def path(self, vmdk: str) -> Path:
        return self.root / re.sub(r"\W", "_", vmdk)

    def ensure(self, vmdk: str, size: int) -> Path:
        p = self.path(vmdk)
        if not p.exists():
            with open(p, "wb") as f:
                f.truncate(size)
        return p

    def write(self, vmdk: str, off: int, data: bytes) -> None:
        with open(self.path(vmdk), "r+b") as f:
            f.seek(off)
            f.write(data)
        self.writes.setdefault(vmdk, []).append((self.epoch.get(vmdk, 0), off, len(data)))

    def forget(self) -> None:
        """What a datastore does when a VM is deleted."""
        for f in self.root.iterdir():
            f.unlink()
        self.writes.clear()

    # LinuxDevices interface
    def snapshot(self):
        return set()

    def find(self, att, before, timeout=60):
        if self.fail_attach:
            raise RuntimeError("device did not appear")
        return str(self.ensure(att.file, att.capacity))


def allocated(path: Path) -> list[tuple[int, int]]:
    """The 1 MB blocks that hold data, found without reading the holes of a large sparse file."""
    out, pos, size = [], 0, path.stat().st_size
    with open(path, "rb") as f:
        while pos < size:
            try:
                start = os.lseek(f.fileno(), pos, os.SEEK_DATA)
            except OSError:
                break
            end = os.lseek(f.fileno(), start, os.SEEK_HOLE)
            for i in range(start // MB, (end + MB - 1) // MB):
                f.seek(i * MB)
                if f.read(MB).strip(b"\0"):
                    out.append((i * MB, MB))
            pos = max(end, (end + MB - 1) // MB * MB)
    return sorted(set(out))


def sim_vcenter(storage: FakeStorage):
    class SimVCenter(VCenter):
        quiesce_works = True

        def find_vm_by_uuid(self, uuid):
            return next((v for v, p in self._collect(vim.VirtualMachine, ["config.uuid"]) if p["config.uuid"] == uuid), None)

        def enable_cbt(self, vm):
            return False

        def snapshot(self, vm, name, quiesce, description="", timeout=1200):
            storage.log.append(f"snapshot quiesce={quiesce is not None}")
            if quiesce is not None and not self.quiesce_works:
                raise vim.fault.ApplicationQuiesceFault(msg="VSS writer failed")
            return super().snapshot(vm, name, None, description, timeout)

        def remove_snapshot(self, snap, timeout=0):
            storage.log.append("remove snapshot")
            try:
                super().remove_snapshot(snap)
            except TypeError:
                time.sleep(0.2)  # the simulator labels the task with a type pyVmomi rejects

        def attach(self, proxy, file, writable):
            storage.log.append(f"attach {'rw' if writable else 'ro'}")
            a = super().attach(proxy, file, writable)
            a.capacity = storage.path(file).stat().st_size  # the simulator does not look this up
            return a

        def detach(self, proxy, att):
            super().detach(proxy, att)
            storage.log.append("detach")

        @staticmethod
        def disks(config):
            good, skipped = VCenter.disks(config)
            for d in good:
                storage.ensure(d.file, d.capacity)
                storage.epoch[d.file] = storage.epoch.get(d.file, 0) + 1
                d.change_id = f"52 aa/{storage.epoch[d.file]}"
            return good, skipped

        def changed_areas(self, vm, snap, disk, change_id):
            storage.log.append(f"cbt {change_id}")
            if change_id == "*":
                return allocated(storage.path(disk.file))
            since = int(change_id.split("/")[1])
            return [(o, n) for e, o, n in storage.writes.get(disk.file, []) if e >= since]

    return SimVCenter


@pytest.fixture(scope="session")
def vcsim():
    exe = os.environ.get("VCSIM")
    if not exe:
        pytest.skip("set VCSIM to run the vCenter simulator tests")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    args = [f"127.0.0.1:{port}"] if os.environ.get("VCSIM_POSITIONAL") else ["-l", f"127.0.0.1:{port}", "-vm", "3"]
    p = subprocess.Popen([exe, *args], stdout=subprocess.DEVNULL, stderr=open("/tmp/vcsim.err", "w"))
    for _ in range(100):
        try:
            fetch_fingerprint("127.0.0.1", port)
            break
        except OSError:
            time.sleep(0.1)
    yield port
    p.terminate()


class Env:
    pass


@pytest.fixture
def env(vcsim, tmp_path):
    e = Env()
    e.db = Database(tmp_path / "state" / "vmbackup.db", secrets.token_bytes(32))
    e.storage = FakeStorage(tmp_path / "vmdk")
    e.storage.root.mkdir()
    fp = fetch_fingerprint("127.0.0.1", vcsim)
    e.engine = Engine(e.db, tmp_path / "state", devices=e.storage, vcenter_factory=sim_vcenter(e.storage))
    vid = e.db.x(
        "INSERT INTO vcenters(name,host,port,user,password,fingerprint,proxy_uuid) VALUES('vc','127.0.0.1',?,?,?,?,'')",
        vcsim, "user", e.db.seal("pass", "vcenter:127.0.0.1"), fp,
    )  # fmt: skip
    e.vc = e.engine.vcenter(vid)
    vms = e.vc.list_vms()
    # The simulator reuses VMs between tests, so leave each one without snapshots.
    for v in vms:
        for s in e.vc.own_snapshots(e.vc.vm(v.moref)):
            e.vc.remove_snapshot(s)
    e.proxy, e.vm = vms[0], vms[1]
    e.db.x("UPDATE vcenters SET proxy_uuid=?", e.proxy.uuid)
    have_pv = any(
        isinstance(d, vim.vm.device.ParaVirtualSCSIController)
        for d in e.vc.vm(e.proxy.moref).config.hardware.device
    )
    if not have_pv:
        c = vim.vm.device.ParaVirtualSCSIController(key=-1, busNumber=1, sharedBus="noSharing")
        s = vim.vm.device.VirtualDeviceSpec(operation="add", device=c)
        e.vc.wait(e.vc.vm(e.proxy.moref).ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[s])))
    for n in ("main", "second"):
        Repository.create(tmp_path / n, "a long repository passphrase", tmp_path / "state" / "cache").close()
        e.db.x("INSERT INTO repos(name,path,passphrase) VALUES(?,?,?)", n, str(tmp_path / n),
               e.db.seal("a long repository passphrase", f"repo:{tmp_path / n}"))  # fmt: skip
    e.vid = vid
    # Simulator disks are tiny and have no UUID, so give the test VM a realistic second disk.
    vm = e.vc.vm(e.vm.moref)
    e.vc.power_off(vm, 0)
    dev = vm.config.hardware.device
    if sum(isinstance(d, vim.vm.device.VirtualDisk) for d in dev) == 1:
        ctl = next(d for d in dev if isinstance(d, vim.vm.device.VirtualSCSIController))
        d = vim.vm.device.VirtualDisk(key=-1, controllerKey=ctl.key, unitNumber=3, capacityInKB=24 * 1024,
            capacityInBytes=24 * MB, backing=vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
                fileName="[LocalDS_0]", diskMode="persistent", thinProvisioned=True))  # fmt: skip
        s = vim.vm.device.VirtualDeviceSpec(operation="add", fileOperation="create", device=d)
        e.vc.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[s])))
    e.vc.power_on(vm)
    e.disk = VCenter.disks(vm.config)[0][-1]
    e.storage.ensure(e.disk.file, e.disk.capacity)

    def wait(rid, ok=("success",)):
        for _ in range(1200):
            r = e.db.one("SELECT * FROM runs WHERE id=?", rid)
            if r["status"] not in ("queued", "running") and rid not in e.engine.active:
                log = [x["msg"] for x in e.db.q("SELECT msg FROM runlog WHERE run=?", rid)]
                assert r["status"] in ok, (r["status"], r["error"], r["stats"], log)
                return r
            time.sleep(0.05)
        raise AssertionError("run did not finish")

    e.wait = wait
    yield e
    e.engine.stop.set()
    e.engine.pool.shutdown()
    for r in (1, 2):
        e.engine.close_repo(r)
