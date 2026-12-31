"""Everything that talks to vCenter. Uses only the public vSphere API through pyVmomi."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim, vmodl

SNAPSHOT_PREFIX = "vmbackup-"


class VSphereError(Exception):
    pass


class LoginRejected(VSphereError):
    pass


def fetch_fingerprint(host: str, port: int = 443) -> str:
    """SHA-256 of the certificate a server presents. For an administrator to compare, not to trust."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # nothing is sent; the certificate is only read
    with socket.create_connection((host, port), timeout=10) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        return hashlib.sha256(t.getpeercert(binary_form=True)).hexdigest()


class PinnedContext(ssl.SSLContext):
    """A client context that accepts only certificates with a known SHA-256 fingerprint.

    The check runs inside the handshake call, so no request, cookie or password can be sent first.
    pyVmomi's own ``thumbprint`` option is not used: it is consulted only after ordinary validation
    fails, so together with a non-verifying context it accepts any certificate at all.
    """

    def __new__(cls, pins: set[str]):
        self = super().__new__(cls, ssl.PROTOCOL_TLS_CLIENT)
        self.pins = {p for p in pins if len(p) == 64}
        self.minimum_version = ssl.TLSVersion.TLSv1_2
        self.check_hostname = False
        self.verify_mode = ssl.CERT_NONE  # replaced by the pin check below
        return self

    def __init__(self, pins: set[str]):
        pass

    def wrap_socket(self, *a, **kw):
        s = super().wrap_socket(*a, **kw)
        seen = hashlib.sha256(s.getpeercert(binary_form=True) or b"").hexdigest()
        if seen not in self.pins:
            s.close()
            raise PinMismatch(f"The server's certificate changed. Expected a pinned one, got SHA-256 {seen}")
        return s


class PinMismatch(ssl.SSLError):
    def __init__(self, text: str):
        super().__init__(text)
        self.msg = text

    def __str__(self) -> str:
        return self.msg


def mac_type(mac: str) -> str:
    """Who gave out this address. vCenter refuses its own ranges as "manual", so say what it really is."""
    m = mac.lower()
    if m.startswith("00:0c:29"):
        return "generated"
    return "assigned" if m.startswith("00:50:56") and int(m[9:11], 16) >= 0x80 else "manual"


def store_of(file: str) -> str:
    """The datastore's name in a path such as [vault] web-01/web-01.vmdk"""
    return file[1 : file.index("]")] if file.startswith("[") and "]" in file else ""


def msg(e: Exception) -> str:
    """What went wrong. vCenter often puts the real reason in a list next to a general sentence, so that belongs to it."""
    text = getattr(e, "msg", None) or getattr(e, "localizedMessage", None) or str(e) or type(e).__name__
    for x in getattr(e, "faultMessage", None) or []:
        more = (getattr(x, "message", None) or "").strip()
        if more and more not in text:
            text = f"{text.rstrip()} {more}"
    return text


@dataclass
class Disk:
    key: int
    label: str
    capacity: int
    uuid: str
    file: str
    controller_key: int
    unit: int
    thin: bool
    change_id: str = ""
    encrypted: bool = False


@dataclass
class Attached:
    key: int
    unit: int
    uuid: str
    capacity: int
    file: str


@dataclass
class VMInfo:
    moref: str
    name: str
    uuid: str
    instance_uuid: str
    power: str
    guest: str
    tools: str
    template: bool
    path: str
    disks: int = 0
    size: int = 0
    tags: list[str] = field(default_factory=list)


class VCenter:
    def __init__(self, host: str, user: str, password: str, fingerprint: str = "", port: int = 443):
        self.host, self.user, self._password, self.port = host, user, password, port
        self.fingerprint = re.sub(r"[^0-9a-f]", "", fingerprint.lower())
        self._si = None
        self._lock = threading.RLock()
        self._attach_lock = threading.Lock()

    # ------------------------------------------------------------------ connection

    @property
    def si(self):
        with self._lock:
            if self._si is not None:
                try:
                    if self._si.content.sessionManager.currentSession is not None:
                        return self._si
                except (vmodl.MethodFault, OSError, http.client.HTTPException):
                    pass
                self._si = None
            if self.fingerprint:
                if len(self.fingerprint) != 64:
                    raise VSphereError("The vCenter fingerprint must be SHA-256")
                ctx = PinnedContext({self.fingerprint})
            else:
                ctx = ssl.create_default_context()
            try:
                self._si = SmartConnect(
                    host=self.host, port=self.port, user=self.user, pwd=self._password,
                    httpConnectionTimeout=60, sslContext=ctx,
                )  # fmt: skip
            except vim.fault.InvalidLogin as e:
                raise LoginRejected("vCenter rejected the user name or password") from e
            except vim.fault.NoPermission as e:
                raise VSphereError("The password is right, but this account has no permissions in vCenter yet. "
                                   "Give it the backup role at the top of the inventory.") from e  # fmt: skip
            except PinMismatch as e:
                raise VSphereError(str(e)) from e
            except ssl.SSLError as e:
                raise VSphereError(f"vCenter certificate is not trusted: {e}. Pin its fingerprint instead.") from e
            except (OSError, vmodl.MethodFault, http.client.HTTPException) as e:
                raise VSphereError(f"Cannot connect to {self.host}: {msg(e)}") from e
            return self._si

    def use_password(self, password: str) -> None:
        with self._lock:
            self._password = password

    def close(self) -> None:
        with self._lock:
            if self._si:
                try:
                    Disconnect(self._si)
                except Exception:  # noqa: BLE001,S110 - best effort logout
                    pass
                self._si = None

    def about(self) -> dict:
        a = self.si.content.about
        return {"name": a.fullName, "version": a.version, "build": a.build, "api": a.apiType}

    def missing_privileges(self, wanted: list[str]) -> set[str]:
        """Which of these the signed-in account lacks at the top of the inventory. Ones this vCenter does not know are left out."""
        c = self.si.content
        am = c.authorizationManager
        known = {p.privId for p in am.privilegeList or []}
        ask = [p for p in wanted if not known or p in known]
        got = am.HasPrivilegeOnEntities([c.rootFolder], c.sessionManager.currentSession.key, ask)
        granted = {a.privId for e in got or [] for a in e.privAvailability or [] if a.isGranted}
        return set(ask) - granted

    def wait(self, task, timeout: float = 3600, progress: Callable[[int], None] | None = None):
        end = time.monotonic() + timeout
        while True:
            info = task.info
            if info.state == "success":
                return info.result
            if info.state == "error":
                raise info.error
            if progress:
                try:
                    progress(info.progress or 0)
                except BaseException:
                    with contextlib.suppress(Exception):
                        task.CancelTask()
                    progress = None  # wait for it to stop, and say so if it was finished before it could
                    try:
                        self.wait(task, 600)
                    except Exception:  # noqa: BLE001,S110 - it was cancelled, as asked
                        pass
                    raise
            if time.monotonic() > end:
                raise VSphereError(f"vCenter task {info.descriptionId} timed out")
            time.sleep(0.5)

    # ------------------------------------------------------------------ inventory

    def _collect(self, kind, props: list[str]) -> Iterator[tuple]:
        c = self.si.content
        view = c.viewManager.CreateContainerView(c.rootFolder, [kind], True)
        try:
            pc = vmodl.query.PropertyCollector
            spec = pc.FilterSpec(
                objectSet=[
                    pc.ObjectSpec(
                        obj=view,
                        skip=True,
                        selectSet=[pc.TraversalSpec(name="v", path="view", skip=False, type=vim.view.ContainerView)],
                    )
                ],
                propSet=[pc.PropertySpec(type=kind, pathSet=props)],
            )
            res = c.propertyCollector.RetrievePropertiesEx([spec], pc.RetrieveOptions())
            while res:
                for o in res.objects:
                    yield o.obj, {p.name: p.val for p in o.propSet}
                res = c.propertyCollector.ContinueRetrievePropertiesEx(res.token) if res.token else None
        finally:
            view.Destroy()

    def _path(self, obj) -> str:
        parts = []
        p = obj.parent
        while p is not None and not isinstance(p, vim.Datacenter):
            if p.name != "vm":
                parts.append(p.name)
            p = p.parent
        return "/".join(reversed(parts))

    def list_vms(self) -> list[VMInfo]:
        out = []
        props = [
            "name", "config.uuid", "config.instanceUuid", "config.template", "config.guestFullName", "runtime.powerState",
            "guest.toolsRunningStatus", "parent", "summary.config.numVirtualDisks", "summary.storage.committed",
        ]  # fmt: skip
        paths: dict[str, str] = {}
        for vm, p in self._collect(vim.VirtualMachine, props):
            parent = p.get("parent")
            if parent is not None and parent._moId not in paths:
                paths[parent._moId] = self._path(vm)
            out.append(
                VMInfo(
                    moref=vm._moId,
                    name=p.get("name", "?"),
                    uuid=p.get("config.uuid", ""),
                    instance_uuid=p.get("config.instanceUuid", "") or "",
                    power=str(p.get("runtime.powerState", "")),
                    guest=p.get("config.guestFullName", "") or "",
                    tools="running" if p.get("guest.toolsRunningStatus") == "guestToolsRunning" else "not running",
                    template=bool(p.get("config.template")),
                    path=paths.get(parent._moId, "") if parent is not None else "",
                    disks=p.get("summary.config.numVirtualDisks", 0) or 0,
                    size=p.get("summary.storage.committed", 0) or 0,
                )
            )
        return sorted(out, key=lambda v: v.name.lower())

    def list_targets(self) -> dict:
        def named(kind, extra=()):
            return [(o, p) for o, p in self._collect(kind, ["name", *extra])]

        return {
            "hosts": [
                {"id": o._moId, "name": p["name"], "datastores": [d._moId for d in p.get("datastore") or []]}
                for o, p in named(vim.HostSystem, ["runtime.connectionState", "runtime.inMaintenanceMode", "datastore"])
                if p.get("runtime.connectionState") == "connected" and not p.get("runtime.inMaintenanceMode")
            ],
            "datastores": [
                {"id": o._moId, "name": p["name"], "free": p.get("summary.freeSpace", 0)}
                for o, p in named(vim.Datastore, ["summary.freeSpace", "summary.accessible"])
                if p.get("summary.accessible", True)
            ],
            "networks": [{"id": o._moId, "name": p["name"]} for o, p in named(vim.Network)],
            "folders": self._folders(),
        }

    def _folders(self) -> list[dict]:
        """VM folders with their full path, because two may have the same name."""
        found = {o._moId: p for o, p in self._collect(vim.Folder, ["name", "childType", "parent"])}

        def path(k: str) -> str:
            up = found[k].get("parent")
            top = up is None or up._moId not in found  # directly under a datacenter
            return "" if top else "/".join(x for x in (path(up._moId), found[k]["name"]) if x)

        out = [{"id": k, "name": path(k) or p["name"], "path": path(k)} for k, p in found.items()
               if "VirtualMachine" in (p.get("childType") or [])]  # fmt: skip
        return sorted(out, key=lambda x: x["path"].lower())

    def place(self, vm, disks: list[Disk]) -> dict:
        """Where a VM is, so that it can be put back there after it was deleted."""
        host, pool = vm.runtime.host, vm.resourcePool
        plain_pool = pool is not None and not isinstance(pool, vim.VirtualApp)
        return {
            "host": {"id": host._moId, "name": host.name} if host else None,
            "pool": {"id": pool._moId, "name": pool.name} if plain_pool else None,
            "folder": self._path(vm),
            "folder_id": vm.parent._moId if vm.parent else "",
            "home": store_of(vm.config.files.vmPathName),
            "datastores": [store_of(d.file) for d in disks],
        }

    def obj(self, kind, moref: str):
        o = kind(moref, self.si._stub)
        try:
            _ = o.name
        except vmodl.fault.ManagedObjectNotFound as e:
            raise VSphereError(f"{moref} no longer exists in vCenter") from e
        return o

    def network(self, moref: str):
        """A network as what it really is. A distributed port group is attached in another way than a standard one."""
        for o, _ in self._collect(vim.Network, ["name"]):
            if o._moId == moref:
                return o
        raise VSphereError(f"Network {moref} no longer exists in vCenter")

    def vm(self, moref: str):
        return self.obj(vim.VirtualMachine, moref)

    def find_vm_by_uuid(self, uuid: str):
        """Find a VM by SMBIOS UUID. Linux may show the first three groups byte-swapped."""
        h = uuid.replace("-", "").lower()
        if not re.fullmatch(r"[0-9a-f]{32}", h):
            raise VSphereError("Invalid proxy VM UUID")
        swapped = h[6:8] + h[4:6] + h[2:4] + h[:2] + h[10:12] + h[8:10] + h[14:16] + h[12:14] + h[16:]
        for c in (h, swapped):
            u = f"{c[:8]}-{c[8:12]}-{c[12:16]}-{c[16:20]}-{c[20:]}"
            vm = self.si.content.searchIndex.FindByUuid(None, u, True, False)
            if vm:
                return vm
        return None

    # ------------------------------------------------------------------ disks and CBT

    @staticmethod
    def disks(config) -> tuple[list[Disk], list[str]]:
        """Disks that a snapshot can capture, plus reasons for each one that it cannot."""
        good, skipped = [], []
        ctrls = {d.key: d for d in config.hardware.device if isinstance(d, vim.vm.device.VirtualController)}
        for d in config.hardware.device:
            if not isinstance(d, vim.vm.device.VirtualDisk):
                continue
            label, b = d.deviceInfo.label if d.deviceInfo else f"disk {d.key}", d.backing
            VD = vim.vm.device.VirtualDisk
            if not isinstance(b, (VD.FlatVer2BackingInfo, VD.SeSparseBackingInfo, VD.SparseVer2BackingInfo)):
                skipped.append(f"{label}: raw device mappings cannot be backed up")
                continue
            if "independent" in (b.diskMode or ""):
                skipped.append(f"{label}: independent disks are excluded from snapshots")
                continue
            if getattr(b, "sharing", None) == "sharingMultiWriter":
                skipped.append(f"{label}: multi-writer disks are not supported")
                continue
            bus = getattr(ctrls.get(d.controllerKey), "sharedBus", "noSharing")
            if bus and bus != "noSharing":
                skipped.append(f"{label}: disks on a shared SCSI bus are not supported")
                continue
            good.append(
                Disk(
                    key=d.key,
                    label=label,
                    capacity=getattr(d, "capacityInBytes", None) or d.capacityInKB * 1024,
                    uuid=(b.uuid or "").lower(),
                    file=b.fileName,
                    controller_key=d.controllerKey,
                    unit=d.unitNumber,
                    thin=bool(getattr(b, "thinProvisioned", False)),
                    change_id=getattr(b, "changeId", None) or "",
                    encrypted=getattr(b, "keyId", None) is not None,
                )
            )
        return good, skipped

    def enable_cbt(self, vm) -> bool:
        """Turn changed block tracking on. Returns True when it was off before."""
        if vm.config.changeTrackingEnabled:
            return False
        if not vm.capability.changeTrackingSupported:
            raise VSphereError("this VM's hardware version does not support changed block tracking")
        if vm.snapshot:
            raise VSphereError("changed block tracking can only be enabled while the VM has no snapshots")
        self.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(changeTrackingEnabled=True)))
        # Tracking starts at the next stun, so cycle one snapshot before relying on it.
        self.remove_snapshot(self.snapshot(vm, SNAPSHOT_PREFIX + "enable-cbt", quiesce=None))
        return True

    def changed_areas(self, vm, snap, disk: Disk, change_id: str) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        pos = 0
        while pos < disk.capacity:
            r = vm.QueryChangedDiskAreas(snap, disk.key, pos, change_id)
            out += [(a.start, a.length) for a in r.changedArea or []]
            nxt = r.startOffset + r.length
            if nxt <= pos:
                raise VSphereError("vCenter returned an invalid changed-block range")
            pos = nxt
        return out

    # ------------------------------------------------------------------ snapshots

    def snapshot(self, vm, name: str, quiesce: dict | None, description: str = "", timeout: float = 1200):
        """Create a snapshot. ``quiesce`` is None for crash-consistent, or options for VMware Tools.

        On Windows, Tools runs a VSS snapshot, so SQL Server, Exchange, Active Directory and other
        VSS writers flush to disk. On Linux it freezes filesystems around the pre-freeze and
        post-thaw scripts.
        """
        if quiesce is None:
            t = vm.CreateSnapshot_Task(name, description, False, False)
        else:
            minutes = int(quiesce.get("timeout_min", 15))
            if "windows" in (vm.config.guestId or "").lower() or (vm.config.guestId or "").startswith("win"):
                spec = vim.vm.WindowsQuiesceSpec(
                    timeout=minutes,
                    vssBackupType={"full": 1, "copy": 5}[quiesce.get("vss", "copy")],
                    vssBackupContext="ctx_auto",
                    vssBootableSystemState=True,
                    vssPartialFileSupport=False,
                )
            else:
                spec = vim.vm.GuestQuiesceSpec(timeout=minutes)
            t = vm.CreateSnapshotEx_Task(name, description, False, spec)
        return self.wait(t, timeout)

    def remove_snapshot(self, snap, timeout: float = 14400) -> None:
        try:
            self.wait(snap.RemoveSnapshot_Task(removeChildren=False, consolidate=True), timeout)
        except vmodl.fault.ManagedObjectNotFound:
            pass

    @staticmethod
    def own_snapshots(vm) -> list:
        out = []

        def walk(nodes):
            for n in nodes:
                if n.name.startswith(SNAPSHOT_PREFIX):
                    out.append(n.snapshot)
                walk(n.childSnapshotList)

        if vm.snapshot:
            walk(vm.snapshot.rootSnapshotList)
        return out

    # ------------------------------------------------------------------ HotAdd

    def out_of_reach(self, proxy, file: str, vm=None) -> str:
        """Why the backup server cannot connect this disk, as far as that can be seen from outside. Empty if nothing is wrong."""
        name, host = store_of(file), proxy.runtime.host
        stores = {d.name: d for d in host.datastore}
        if not name or not stores:
            return ""

        def sees(store, h) -> bool:
            return any(m.key == h and m.mountInfo.accessible is not False for m in store.host)

        if name in stores and sees(stores[name], host):
            for d in proxy.config.hardware.device:
                if isinstance(d, vim.vm.device.VirtualDisk) and getattr(d.backing, "fileName", "") == file:
                    return (f"The disk is still connected to the backup server as {d.deviceInfo.label}, from an earlier backup. "
                            "Restart the backup server, which then disconnects it. If it stays, remove it from the backup server's "
                            "VM in vCenter, but do not tick to delete its files.")  # fmt: skip
            return ""
        store = stores.get(name) or next((d for d in (vm.datastore if vm else []) if d.name == name), None)
        others = sorted(m.key.name for m in store.host if m.key != host and m.mountInfo.accessible is not False) if store else []
        move = f"Move the backup server's VM to {' or '.join(others[:3])}, or move" if others else "Move"
        return (f"The backup server runs on the host {host.name}, which cannot reach the datastore {name} with this disk. "
                f"{move} the disk to a datastore that {host.name} can reach.")  # fmt: skip

    def attach(self, proxy, file: str, writable: bool) -> Attached:
        """Hot-add a disk, and try again if vCenter refuses: right after a snapshot its host may not know the files yet."""
        for tries in (2, 1, 0):
            try:
                return self._attach(proxy, file, writable)
            except vim.fault.InvalidDeviceSpec as e:
                if tries:
                    time.sleep(3)
                    continue
                try:
                    why = self.out_of_reach(proxy, file)
                except Exception:  # noqa: BLE001 - what vCenter said is worth more
                    why = ""
                raise VSphereError(f"vCenter could not connect {file} to the backup server. {why or msg(e)}") from e
        raise AssertionError

    def _attach(self, proxy, file: str, writable: bool) -> Attached:
        """Hot-add a disk to the backup server.

        Read attachments are independent non-persistent: ESXi sends any write to a throwaway redo
        log, so the source disk cannot be altered even by a bug on this side.
        """
        with self._attach_lock:
            dev = proxy.config.hardware.device
            slot = None
            for c in dev:
                if isinstance(c, vim.vm.device.ParaVirtualSCSIController):
                    used = {d.unitNumber for d in dev if d.controllerKey == c.key} | {7}
                    free = [u for u in range(16) if u not in used]
                    if free:
                        slot = (c.key, free[-1])  # high units first, away from the system disk
            if slot is None:
                raise VSphereError("The backup server VM has no free slot on a VMware Paravirtual SCSI controller")
            disk = vim.vm.device.VirtualDisk(
                key=-101,
                controllerKey=slot[0],
                unitNumber=slot[1],
                backing=vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
                    fileName=file, diskMode="independent_persistent" if writable else "independent_nonpersistent"
                ),
            )
            spec = vim.vm.device.VirtualDeviceSpec(operation="add", device=disk)
            self.wait(proxy.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[spec])), 600)
            for d in proxy.config.hardware.device:
                if isinstance(d, vim.vm.device.VirtualDisk) and (d.controllerKey, d.unitNumber) == slot:
                    cap = getattr(d, "capacityInBytes", None) or d.capacityInKB * 1024
                    return Attached(d.key, slot[1], (d.backing.uuid or "").lower(), cap, file)
            raise VSphereError("The attached disk did not appear on the backup server")

    def detach(self, proxy, att: Attached) -> None:
        """Remove a hot-added disk. Never sets fileOperation, so the VMDK itself is kept."""
        with self._attach_lock:
            for d in proxy.config.hardware.device:
                if isinstance(d, vim.vm.device.VirtualDisk) and d.key == att.key:
                    if att.uuid and (d.backing.uuid or "").lower() != att.uuid:
                        raise VSphereError("Refusing to detach: the disk in that slot is not the one attached")
                    spec = vim.vm.device.VirtualDeviceSpec(operation="remove", device=d)
                    self.wait(proxy.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[spec])), 600)
                    return

    # ------------------------------------------------------------------ VM configuration

    @staticmethod
    def describe(config, networks=()) -> dict:
        """The hardware settings needed to rebuild a VM, as plain JSON."""
        D = vim.vm.device
        ctrls, nics = [], []
        groups = {n.key: n.name for n in networks if isinstance(n, vim.dvs.DistributedVirtualPortgroup)}
        for d in config.hardware.device:
            if isinstance(d, (D.VirtualSCSIController, D.VirtualSATAController, D.VirtualNVMEController)):
                ctrls.append({"type": type(d).__name__.rsplit(".", 1)[-1], "key": d.key, "bus": d.busNumber})
            elif isinstance(d, D.VirtualEthernetCard):
                b = d.backing
                nics.append(
                    {
                        "type": type(d).__name__.rsplit(".", 1)[-1],
                        "mac": d.macAddress,
                        "address_type": d.addressType or "",
                        "connected": bool(d.connectable.startConnected) if d.connectable else True,
                        "network": getattr(b, "deviceName", None)
                        or groups.get(getattr(getattr(b, "port", None), "portgroupKey", None))
                        or (d.deviceInfo.summary if d.deviceInfo else ""),
                    }
                )
        bo = config.bootOptions
        return {
            "name": config.name,
            "guest_id": config.guestId,
            "guest": config.guestFullName,
            "version": config.version,
            "uuid": config.uuid,
            "instance_uuid": config.instanceUuid,
            "cpus": config.hardware.numCPU,
            "cores_per_socket": config.hardware.numCoresPerSocket or 1,
            "memory_mb": config.hardware.memoryMB,
            "firmware": config.firmware or "bios",
            "secure_boot": bool(bo and getattr(bo, "efiSecureBootEnabled", False)),
            "cpu_hot_add": bool(config.cpuHotAddEnabled),
            "mem_hot_add": bool(config.memoryHotAddEnabled),
            "nested_hv": bool(getattr(config, "nestedHVEnabled", False)),
            "annotation": config.annotation or "",
            "tpm": any(isinstance(d, D.VirtualTPM) for d in config.hardware.device),
            "encrypted": getattr(config, "keyId", None) is not None,
            "controllers": ctrls,
            "nics": nics,
        }

    def create_vm(self, cfg: dict, disks: list[dict], t: dict, existing: list[str] | None = None):
        """Create a powered-off VM with empty disks to fill, or around VMDKs that already exist.

        With "as_before", disks and network adapters come back the way the backup describes them.
        """
        as_before = bool(t.get("as_before"))
        D = vim.vm.device
        host = self.obj(vim.HostSystem, t["host"])
        ds = self.obj(vim.Datastore, t["datastore"])
        if t.get("folder"):
            folder = self.obj(vim.Folder, t["folder"])
        else:
            p = host.parent
            while not isinstance(p, vim.Datacenter):
                p = p.parent
            folder = p.vmFolder
        allowed = {
            c.__name__.rsplit(".", 1)[-1]: c
            for c in (
                D.ParaVirtualSCSIController, D.VirtualLsiLogicController, D.VirtualLsiLogicSASController,
                D.VirtualBusLogicController, D.VirtualAHCIController, D.VirtualNVMEController,
                D.VirtualVmxnet3, D.VirtualVmxnet2, D.VirtualE1000, D.VirtualE1000e, D.VirtualSriovEthernetCard,
            )
        }  # fmt: skip
        changes = []

        def add(dev, create=False):
            s = D.VirtualDeviceSpec(operation="add", device=dev)
            if create:
                s.fileOperation = "create"
            changes.append(s)

        need = {d["controller_key"] for d in disks}
        keys = {}
        for n, c in enumerate(x for x in cfg["controllers"] if x["key"] in need):
            cls = allowed.get(c["type"], D.ParaVirtualSCSIController)
            keys[c["key"]] = -200 - n
            dev = cls(key=-200 - n, busNumber=c["bus"])
            if issubclass(cls, D.VirtualSCSIController):
                dev.sharedBus = "noSharing"
            add(dev)
        for k in need - keys.keys():
            if k in (200, 201):
                keys[k] = k  # built-in IDE controllers always exist
            else:
                raise VSphereError(f"Backup has a disk on an unknown controller ({k})")
        homes = [self.obj(vim.Datastore, x).name if x else ds.name for x in t.get("disk_datastores") or [None] * len(disks)]
        for n, d in enumerate(disks):
            if existing:
                add(
                    D.VirtualDisk(
                        key=-300 - n,
                        controllerKey=keys[d["controller_key"]],
                        unitNumber=d["unit"],
                        backing=D.VirtualDisk.FlatVer2BackingInfo(fileName=existing[n], diskMode="persistent"),
                    )
                )
                continue
            add(
                D.VirtualDisk(
                    key=-300 - n,
                    controllerKey=keys[d["controller_key"]],
                    unitNumber=d["unit"],
                    capacityInKB=d["capacity"] // 1024,
                    capacityInBytes=d["capacity"],
                    backing=D.VirtualDisk.FlatVer2BackingInfo(
                        fileName=f"[{homes[n]}]", diskMode="persistent",
                        thinProvisioned=d.get("thin", True) if as_before else t.get("thin", True),
                    ),
                ),
                create=True,
            )
        chosen = t.get("networks") or {}
        for n, nic in enumerate(cfg["nics"]):
            net_id = chosen[str(n)] if str(n) in chosen else t.get("network")
            if not net_id:
                continue
            net = self.network(net_id)
            if isinstance(net, vim.dvs.DistributedVirtualPortgroup):
                backing = D.VirtualEthernetCard.DistributedVirtualPortBackingInfo(
                    port=vim.dvs.PortConnection(
                        portgroupKey=net.key, switchUuid=net.config.distributedVirtualSwitch.uuid
                    )
                )
            else:
                backing = D.VirtualEthernetCard.NetworkBackingInfo(deviceName=net.name, network=net)
            dev = allowed.get(nic["type"], D.VirtualVmxnet3)(key=-400 - n, backing=backing)
            on = nic.get("connected", True) and not t.get("unplugged") if as_before else bool(t.get("connect_nics"))
            dev.connectable = D.VirtualDevice.ConnectInfo(startConnected=on, allowGuestControl=True, connected=False)
            if t.get("keep_mac") and nic.get("mac"):
                dev.addressType, dev.macAddress = nic.get("address_type") or mac_type(nic["mac"]), nic["mac"]
            add(dev)
        cpus, cores = t.get("cpus") or cfg["cpus"], cfg["cores_per_socket"]
        if cpus % cores:
            cores = cpus  # one socket, because desktop Windows uses two at most
        spec = vim.vm.ConfigSpec(
            name=t["name"],
            guestId=cfg["guest_id"],
            version=cfg["version"],
            numCPUs=cpus,
            numCoresPerSocket=cores,
            memoryMB=t.get("memory_mb") or cfg["memory_mb"],
            firmware=cfg["firmware"],
            cpuHotAddEnabled=cfg["cpu_hot_add"],
            memoryHotAddEnabled=cfg["mem_hot_add"],
            nestedHVEnabled=cfg["nested_hv"],
            annotation=cfg["annotation"],
            files=vim.vm.FileInfo(vmPathName=f"[{ds.name}]"),
            deviceChange=changes,
        )
        if cfg["firmware"] == "efi":
            spec.bootOptions = vim.vm.BootOptions(efiSecureBootEnabled=cfg["secure_boot"])
        if t.get("keep_uuid"):
            spec.uuid, spec.instanceUuid = cfg["uuid"], cfg["instance_uuid"]
        pool = self.obj(vim.ResourcePool, t["pool"]) if t.get("pool") else host.parent.resourcePool
        return self.wait(folder.CreateVM_Task(config=spec, pool=pool, host=host))

    def add_tpm(self, vm) -> None:
        """Give a restored VM a fresh virtual TPM. Needs a key provider configured in vCenter."""
        dev = vim.vm.device.VirtualDeviceSpec(operation="add", device=vim.vm.device.VirtualTPM(key=-500))
        self.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[dev])), 600)

    def add_disk(self, vm, capacity: int, thin: bool = True) -> Disk:
        """Add one empty disk to an existing VM and return it."""
        D = vim.vm.device
        dev = vm.config.hardware.device
        before = {d.key for d in dev if isinstance(d, D.VirtualDisk)}
        for c in dev:
            if isinstance(c, D.VirtualSCSIController):
                free = [u for u in range(16) if u != 7 and u not in {d.unitNumber for d in dev if d.controllerKey == c.key}]
                if free:
                    break
        else:
            raise VSphereError("That VM has no free SCSI slot")
        disk = D.VirtualDisk(
            key=-1, controllerKey=c.key, unitNumber=free[0], capacityInKB=capacity // 1024, capacityInBytes=capacity,
            backing=D.VirtualDisk.FlatVer2BackingInfo(fileName="", diskMode="persistent", thinProvisioned=thin),
        )  # fmt: skip
        spec = D.VirtualDeviceSpec(operation="add", fileOperation="create", device=disk)
        self.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[spec])), 600)
        return next(d for d in self.disks(vm.config)[0] if d.key not in before)

    # ------------------------------------------------------------------ NFS datastores and migration

    @staticmethod
    def host_addresses(host) -> set[str]:
        """The addresses an ESXi host could use to reach an NFS server."""
        out = set()
        net = host.config.network if host.config else None
        for v in (net.vnic or []) if net else []:
            if v.spec and v.spec.ip and v.spec.ip.ipAddress:
                out.add(v.spec.ip.ipAddress)
        with contextlib.suppress(OSError):
            out.add(socket.gethostbyname(host.name))
        return out

    def mount_nfs(self, host, address: str, path: str, name: str):
        spec = vim.host.NasVolume.Specification(
            remoteHost=address, remotePath=path, localPath=name, accessMode="readWrite", type="NFS"
        )
        return host.configManager.datastoreSystem.CreateNasDatastore(spec)

    def unmount(self, host, datastore) -> None:
        host.configManager.datastoreSystem.RemoveDatastore(datastore)

    def migrate(self, vm, datastore: str, progress=None, thin: bool = True) -> None:
        """Move a VM's files with Storage vMotion, or carry on waiting if vCenter is already doing that."""
        for t in vm.recentTask or []:
            with contextlib.suppress(vmodl.fault.ManagedObjectNotFound):
                if t.info.descriptionId == "VirtualMachine.relocate" and t.info.state in ("queued", "running"):
                    self.wait(t, 7 * 86400, progress)
                    return
        spec = vim.vm.RelocateSpec(datastore=self.obj(vim.Datastore, datastore), transform="sparse" if thin else "flat")
        self.wait(vm.RelocateVM_Task(spec, "defaultPriority"), 7 * 86400, progress)

    def destroy(self, vm) -> None:
        if vm.runtime.powerState != "poweredOff":
            self.wait(vm.PowerOffVM_Task(), 600)
        self.wait(vm.Destroy_Task(), 600)

    # ------------------------------------------------------------------ reports

    def old_snapshots(self, days: float = 3) -> list[dict]:
        """Forgotten snapshots grow until they fill a datastore."""
        out, now = [], time.time()

        def walk(vm_name, nodes):
            for n in nodes:
                age = (now - n.createTime.timestamp()) / 86400
                if age >= days:
                    out.append({"vm": vm_name, "name": n.name, "days": round(age, 1)})
                walk(vm_name, n.childSnapshotList)

        for _, p in self._collect(vim.VirtualMachine, ["name", "snapshot"]):
            if p.get("snapshot"):
                walk(p["name"], p["snapshot"].rootSnapshotList)
        return sorted(out, key=lambda s: -s["days"])

    def tagged(self) -> dict[str, list[str]]:
        """vSphere tags as {"category/tag": [vm moref, ...]}, through the vCenter REST API."""
        ctx = PinnedContext({self.fingerprint}) if self.fingerprint else ssl.create_default_context()
        c = http.client.HTTPSConnection(self.host, self.port, context=ctx, timeout=60)

        def call(method, path, body=None, headers=None):
            c.request(method, path, json.dumps(body) if body is not None else None,
                      {"Content-Type": "application/json", **(headers or {})})  # fmt: skip
            r = c.getresponse()
            data = r.read()
            if r.status >= 400:
                raise VSphereError(f"vCenter tag service answered HTTP {r.status}")
            return json.loads(data) if data else None

        token = None
        try:
            basic = base64.b64encode(f"{self.user}:{self._password}".encode()).decode()
            token = {"vmware-api-session-id": call("POST", "/api/session", None, {"Authorization": f"Basic {basic}"})}
            cats: dict[str, str] = {}
            out: dict[str, list[str]] = {}
            for tid in call("GET", "/api/cis/tagging/tag", None, token):
                t = call("GET", f"/api/cis/tagging/tag/{quote(tid)}", None, token)
                cid = t["category_id"]
                if cid not in cats:
                    cats[cid] = call("GET", f"/api/cis/tagging/category/{quote(cid)}", None, token)["name"]
                objs = call("POST", f"/api/cis/tagging/tag-association/{quote(tid)}?action=list-attached-objects",
                            {}, token)  # fmt: skip
                out[f"{cats[cid]}/{t['name']}"] = [o["id"] for o in objs if o["type"] == "VirtualMachine"]
            return out
        except (OSError, http.client.HTTPException, ValueError, KeyError) as e:
            raise VSphereError(f"Could not read vSphere tags: {msg(e)}") from e
        finally:
            if token:
                with contextlib.suppress(Exception):
                    call("DELETE", "/api/session", None, token)
            c.close()

    def connect_nics(self, vm, on: bool) -> int:
        """Whether a powered-off VM's network adapters are connected when it starts. Returns how many had to change."""
        change = []
        for d in vm.config.hardware.device:
            if isinstance(d, vim.vm.device.VirtualEthernetCard) and d.connectable and bool(d.connectable.startConnected) != on:
                d.connectable.startConnected = on
                change.append(vim.vm.device.VirtualDeviceSpec(operation="edit", device=d))
        if change:
            self.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=change)))
        return len(change)

    def power_on(self, vm) -> None:
        self.wait(vm.PowerOnVM_Task(), 600)

    def power_off(self, vm, graceful: float = 180) -> None:
        if vm.runtime.powerState == "poweredOff":
            return
        try:
            vm.ShutdownGuest()
            end = time.monotonic() + graceful
            while time.monotonic() < end:
                if vm.runtime.powerState == "poweredOff":
                    return
                time.sleep(2)
        except vmodl.MethodFault:
            pass
        if vm.runtime.powerState != "poweredOff":
            self.wait(vm.PowerOffVM_Task(), 600)

    # ------------------------------------------------------------------ guest operations

    def guest_run(self, vm, creds: tuple[str, str], program: str, args: str, timeout: float = 300) -> int:
        """Run a program inside the guest through VMware Tools and return its exit code."""
        auth = self._auth(creds)
        pm = self.si.content.guestOperationsManager.processManager
        pid = pm.StartProgramInGuest(
            vm, auth, vim.vm.guest.ProcessManager.ProgramSpec(programPath=program, arguments=args)
        )
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            info = pm.ListProcessesInGuest(vm, auth, [pid])
            if info and info[0].endTime is not None:
                return info[0].exitCode
            time.sleep(1)
        pm.TerminateProcessInGuest(vm, auth, pid)
        raise VSphereError(f"{program} did not finish within {int(timeout)} seconds")

    def guest_script(self, vm, creds: tuple[str, str], script: str, timeout: float) -> int:
        """Run a script that already exists in the guest. The path is never passed to a shell."""
        if any(c in script for c in "\"'`$;&|<>\r\n%"):
            raise VSphereError("Script path contains characters that are not allowed")
        if (vm.config.guestId or "").lower().startswith("win"):
            ps = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            return self.guest_run(vm, creds, ps, f'-NoProfile -NonInteractive -File "{script}"', timeout)
        return self.guest_run(vm, creds, script, "", timeout)

    def _transfer(self, vm, url: str, method: str, body=None, size: int = 0, limit: int = 0) -> bytes:
        """Exchange a file with the ESXi host. The host's certificate must be the one vCenter knows."""
        u = urlsplit(url.replace("https://*", f"https://{self.host}"))
        host = vm.runtime.host
        pins = {self.fingerprint}
        cert = host.config.certificate if host.config else None
        if cert:
            pem = bytes(b & 0xFF for b in cert).decode()
            pins.add(hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest())
        conn = http.client.HTTPSConnection(u.hostname, u.port or 443, context=PinnedContext(pins), timeout=300)
        try:
            conn.request(method, f"{u.path}?{u.query}", body=body, headers={"Content-Length": str(size)} if body else {})
            r = conn.getresponse()
            data = r.read(limit + 1) if limit else r.read()
            if r.status not in (200, 201):
                raise VSphereError(f"File transfer with the guest failed with HTTP {r.status}")
            return data[:limit] if limit else data
        finally:
            conn.close()

    @staticmethod
    def _auth(creds: tuple[str, str]):
        return vim.vm.guest.NamePasswordAuthentication(username=creds[0], password=creds[1], interactiveSession=False)

    def guest_upload(self, vm, creds: tuple[str, str], local: Path, remote: str, overwrite: bool) -> None:
        fm = self.si.content.guestOperationsManager.fileManager
        size = local.stat().st_size
        attrs = vim.vm.guest.FileManager.FileAttributes()
        url = fm.InitiateFileTransferToGuest(vm, self._auth(creds), remote, attrs, size, overwrite)
        with open(local, "rb") as f:
            self._transfer(vm, url, "PUT", f, size)

    def guest_download(self, vm, creds: tuple[str, str], remote: str, limit: int) -> bytes:
        fm = self.si.content.guestOperationsManager.fileManager
        return self._transfer(vm, fm.InitiateFileTransferFromGuest(vm, self._auth(creds), remote).url, "GET", limit=limit)

    def guest_rmdir(self, vm, creds: tuple[str, str], path: str) -> None:
        self.si.content.guestOperationsManager.fileManager.DeleteDirectoryInGuest(vm, self._auth(creds), path, True)

    def guest_mkdir(self, vm, creds: tuple[str, str], path: str) -> None:
        try:
            self.si.content.guestOperationsManager.fileManager.MakeDirectoryInGuest(vm, self._auth(creds), path, True)
        except vim.fault.FileAlreadyExists:
            pass
