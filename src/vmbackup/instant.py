"""Run VMs straight from backups, prove that backups boot, and keep standby replicas."""

from __future__ import annotations

import contextlib
import json
import secrets
import shutil
import socket
import threading
import time
from collections import deque

from pyVmomi import vim, vmodl

from .nfs import Export, NFSServer
from .repository import BLOCK_SIZE, HOLE, DiskReader
from .vsphere import msg

_server: NFSServer | None = None
_lock = threading.RLock()
live: dict[str, dict] = {}


class InstantError(Exception):
    pass


def _nfs(engine) -> NFSServer:
    global _server
    with _lock:
        if _server is None:
            try:
                _server = engine.nfs_factory() if hasattr(engine, "nfs_factory") else NFSServer()
            except OSError as e:
                raise InstantError(f"Could not start the NFS server on port 2049: {e}") from e
        return _server


def _release() -> None:
    global _server
    with _lock:
        if _server and not _server.exports:
            _server.close()
            _server = None


def descriptor(capacity: int, flat: str) -> str:
    sectors = capacity // 512
    return (
        "# Disk DescriptorFile\nversion=1\nencoding=\"UTF-8\"\nCID=fffffffe\nparentCID=ffffffff\n"
        f'createType="vmfs"\n\n# Extent description\nRW {sectors} VMFS "{flat}"\n\n'
        "# The Disk Data Base\n#DDB\n\nddb.adapterType = \"lsilogic\"\n"
        f'ddb.geometry.cylinders = "{max(1, min(65535, sectors // (255 * 63)))}"\n'
        'ddb.geometry.heads = "255"\nddb.geometry.sectors = "63"\nddb.virtualHWVersion = "13"\n'
    )


def _publish(engine, name: str, repo, point: dict, allowed: set[str]) -> tuple[Export, object]:
    root = engine.state / "instant" / name
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    hold = repo.lock.shared()  # cleanup must not remove chunks a running VM is reading
    hold.__enter__()
    try:
        e = Export(name, root, allowed)
        for i, d in enumerate(point["disks"]):
            e.add_disk(f"disk{i}-flat.vmdk", DiskReader(repo, d, cache_blocks=256, ahead=32))
            f = root / f"disk{i}.vmdk"
            if not f.exists():
                f.write_text(descriptor(d["capacity"], f"disk{i}-flat.vmdk"))
        _nfs(engine).exports[name] = e
        return e, hold
    except BaseException:
        hold.__exit__(None, None, None)
        raise


def _address(engine, target: str) -> str:
    fixed = engine.db.setting("nfs_address")
    if fixed:
        return fixed
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((target, 2049))  # sends nothing; only asks which local address would be used
        return s.getsockname()[0]


def begin(engine, run, rid: int, vm_key: str, pid: str, vid: int, t: dict, purpose: str = "instant") -> str:
    """Publish a restore point, mount it on a host and create the VM on top. Returns the session name."""
    vc = engine.vcenter(vid)
    repo = engine.repo(rid)
    point = repo.load_point(vm_key, pid)
    if point["kind"] != "image":
        raise InstantError("Only image backups can be started this way")
    host = vc.obj(vim.HostSystem, t["host"])
    cluster = [host]
    if isinstance(host.parent, vim.ClusterComputeResource) and purpose == "instant":
        cluster = list(host.parent.host)  # so vMotion and HA keep working while it runs from backup
    allowed = set().union(*(vc.host_addresses(h) for h in cluster))
    if not allowed:
        raise InstantError("Could not find the ESXi host's addresses")
    name = f"vmbackup-{secrets.token_hex(4)}"
    s = {"name": name, "vm_name": t["name"], "source": point["vm_name"], "point": pid, "vm_key": vm_key, "repo": rid,
         "vcenter": vid, "hosts": [h._moId for h in cluster], "started": time.time(), "purpose": purpose,
         "allowed": sorted(allowed), "state": "starting", "vm": None, "ds": None}  # fmt: skip
    export, hold = _publish(engine, name, repo, point, allowed)
    s["_export"], s["_hold"] = export, hold
    s["need"] = sum(1 for d in export.disks.values() for i in range(d.source.map.blocks) if d.source.map[i] != HOLE) * BLOCK_SIZE
    s["size"] = sum(d.size for d in export.disks.values())
    live[name] = s
    _save(engine)
    try:
        if t.get("move_to"):  # say so now, not after the VM has started
            _room(vc, host, t["move_to"], s["need"])
        addr = _address(engine, sorted(allowed)[0])
        run.now("Mounting the backup on ESXi")
        ds = None
        for h in cluster:
            try:
                ds = vc.mount_nfs(h, addr, f"/{name}", name)
            except vmodl.MethodFault as e:
                if h is host or h._moId == host._moId:
                    raise InstantError(f"ESXi could not mount the backup from {addr}: {msg(e)}") from e
                run.log(f"{h.name} could not mount it: {msg(e)}", "warning")
        s["ds"] = ds._moId
        run.log(f"Mounted on ESXi as {name}")
        run.now("Creating and starting the VM")
        vm = vc.create_vm(point["config"], point["disks"], {**t, "datastore": ds._moId},
                          [f"[{ds.name}] disk{i}.vmdk" for i in range(len(point["disks"]))])  # fmt: skip
        s["vm"] = vm._moId
        _save(engine)
        if t.get("power_on", True):
            vc.power_on(vm)
        s["state"] = "running"
        _save(engine)
        run.log(f"{t['name']} is running from the backup")
        if t.get("move_to"):
            s["thin"] = t.get("thin", True)
            try:
                run.stats["next"] = move(engine, name, t["move_to"], t.get("user", "scheduler"))
                run.log("It is now being moved to storage in the background. You can use the VM meanwhile.")
            except Exception as e:  # noqa: BLE001 - the VM runs, and that is what matters most
                run.log(f"The move to storage did not start: {msg(e)} Start it under Recovery.", "warning")
        return name
    except BaseException:
        with contextlib.suppress(Exception):
            end(engine, name)
        raise


def end(engine, name: str, keep_vm: bool = False) -> None:
    """Remove the temporary VM and datastore, and forget everything it wrote."""
    s = live[name]
    vc = engine.vcenter(s["vcenter"])
    if s["vm"] and not keep_vm:
        with contextlib.suppress(vmodl.fault.ManagedObjectNotFound):
            vm = vc.vm(s["vm"])
            # Only ever delete a VM that still lives entirely on this session's datastore.
            if {d._moId for d in vm.datastore} - {s["ds"]}:
                raise InstantError("This VM has files on other datastores, so it was left alone")
            vc.destroy(vm)
    s["vm"] = None
    if s["ds"]:
        ds = vim.Datastore(s["ds"], vc.si._stub)
        for h in s["hosts"]:
            with contextlib.suppress(vmodl.fault.ManagedObjectNotFound, vim.fault.NotFound):
                vc.unmount(vim.HostSystem(h, vc.si._stub), ds)
        s["ds"] = None
    with _lock:
        if _server:
            _server.exports.pop(name, None)
    s["_export"].close()
    s["_hold"].__exit__(None, None, None)
    live.pop(name, None)
    _save(engine)
    shutil.rmtree(engine.state / "instant" / name, ignore_errors=True)
    _release()


def _room(vc, host, datastore: str, need: int) -> None:
    ds = vc.obj(vim.Datastore, datastore)
    if ds._moId not in {d._moId for d in host.datastore}:
        raise InstantError(f"{host.name} cannot reach the datastore {ds.name}. Choose another one.")
    if ds.summary.freeSpace < need * 1.05:
        raise InstantError(f"{ds.name} has {ds.summary.freeSpace / 1e9:.0f} GB free, and this VM needs about {need / 1e9:.0f} GB")


def move(engine, name: str, datastore: str, user: str) -> int:
    """Start moving a running VM to real storage, as a run of its own."""
    s = live[name]
    with _lock:
        if s["state"] != "running":
            raise InstantError("That VM is already being moved")
        s.update(state="moving", move_to=datastore)
    try:
        s["run"] = engine.start("move", f"Move {s['vm_name']} to permanent storage", user, lambda r: finalize(engine, r, name, datastore))
    except BaseException:
        s["state"] = "running"
        raise
    _save(engine)
    return s["run"]


def carry_on(engine) -> None:
    """After a restart: a move that was going on is not finished until its temporary datastore is gone."""
    for name, s in list(live.items()):
        if s.get("move_to"):
            s["state"] = "running"
            try:
                move(engine, name, s["move_to"], "scheduler")
            except Exception as e:  # noqa: BLE001 - it can still be moved by hand
                print(f"Could not go on moving {s['vm_name']}: {msg(e)}", flush=True)


def finalize(engine, run, name: str, datastore: str) -> None:
    """Move the running VM to real storage with Storage vMotion, then drop the temporary datastore."""
    s = live[name]
    vc = engine.vcenter(s["vcenter"])
    vm = vc.vm(s["vm"])
    s["state"] = "moving"
    size, export = s.get("size") or sum(d.size for d in s["_export"].disks.values()), s["_export"]
    marks: deque[tuple[float, int]] = deque()

    def tick(percent: int) -> None:
        run.check()
        now = time.monotonic()
        marks.append((now, export.served))
        while len(marks) > 2 and now - marks[1][0] > 10:
            marks.popleft()
        gone = now - marks[0][0]
        # vCenter tells only the percentage. How fast the disks are really read is measured here.
        run.at(size * min(100, percent) // 100, (export.served - marks[0][1]) / gone if gone >= 3 else None)

    try:
        store = vc.obj(vim.Datastore, datastore).name
        run.phase(f"Copying the disks to {store} while the VM runs", size)
        if any(d._moId == s["ds"] for d in vm.datastore):
            run.log(f"Copying {s['vm_name']} to {store}. It keeps running.")
            _room(vc, vm.runtime.host, datastore, s.get("need", 0))
            vc.migrate(vm, datastore, tick, s.get("thin", True))
        run.at(size)
        if any(d._moId == s["ds"] for d in vm.datastore):
            raise InstantError("Some files are still on the temporary datastore; it was left in place")
    except BaseException:
        s.update(state="running", move_to=None)
        _save(engine)
        run.log(f"{s['vm_name']} still runs from the backup. You can move it again under Recovery.", "warning")
        raise
    run.now("Removing the temporary datastore")
    end(engine, name, keep_vm=True)
    run.log(f"{s['vm_name']} now runs from permanent storage")


def _save(engine) -> None:
    engine.db.set_setting("instant", [{k: v for k, v in s.items() if k[0] != "_"} for s in live.values()])


def resume(engine) -> None:
    """After a restart, publish active sessions again so their VMs regain their disks."""
    for s in engine.db.setting("instant", []):
        try:
            repo = engine.repo(s["repo"])
            s["_export"], s["_hold"] = _publish(engine, s["name"], repo, repo.load_point(s["vm_key"], s["point"]),
                                                set(s["allowed"]))  # fmt: skip
            live[s["name"]] = s
            if s["purpose"] == "boot test":
                end(engine, s["name"])
        except Exception as e:  # noqa: BLE001
            print(f"Could not resume instant recovery {s['name']}: {msg(e)}", flush=True)


def boot_test(engine, run, rid: int, vm_key: str, pid: str, vid: int, cfg: dict) -> str:
    """Boot a backup with no network and wait for VMware Tools. Returns an error, or an empty string."""
    vc = engine.vcenter(vid)
    point = engine.repo(rid).load_point(vm_key, pid)
    name = None
    try:
        t = {"name": f"boot-test {point['vm_name']} {secrets.token_hex(2)}"[:80], "host": cfg["host"], "power_on": True}
        name = begin(engine, run, rid, vm_key, pid, vid, t, "boot test")  # no network id, so no NICs at all
        vm = vc.vm(live[name]["vm"])
        end_at = time.monotonic() + 60 * int(cfg.get("minutes", 10))
        while time.monotonic() < end_at:
            run.check()
            if vm.guest.toolsRunningStatus == "guestToolsRunning":
                run.log(f"{point['vm_name']}: booted, and VMware Tools answered")
                return ""
            time.sleep(engine.poll if hasattr(engine, "poll") else 5)
        return "VMware Tools did not start in time"
    except (InstantError, vmodl.MethodFault, OSError) as e:
        return msg(e)
    finally:
        if name in live:
            try:
                end(engine, name)
            except Exception as e:  # noqa: BLE001 - the test itself is done; leftovers show under Instant recovery
                run.log(f"Could not clean up the boot test: {msg(e)}", "error")


# ---------------------------------------------------------------------- replicas


def sync_replica(engine, run, vid: int, repo, point: dict, cfg: dict) -> None:
    """Bring a powered-off standby VM up to date with the newest restore point.

    Every block on the standby is hashed, so it ends up right even if someone booted it meanwhile.
    """
    from .engine import EngineError, order_like, write_blocks

    dst = int(cfg.get("vcenter") or vid)
    vc = engine.vcenter(dst)
    proxy = engine.proxy(dst)
    key = f"replica:{dst}:{point['vm_key']}"
    name = f"{point['vm_name']}{cfg.get('suffix') or '_replica'}"[:80]
    rec = engine.db.setting(key)
    vm = None
    if rec:
        vm = next((v for v in vc.list_vms() if v.instance_uuid == rec["uuid"]), None)
    fresh = vm is None
    if fresh:
        if any(v.name == name for v in vc.list_vms()):
            raise EngineError(f"{name} already exists and is not a replica made by this server")
        obj = vc.create_vm(point["config"], point["disks"], {**cfg, "name": name, "connect_nics": False})
        engine.db.set_setting(key, {"uuid": obj.config.instanceUuid, "name": name})
        run.log(f"Created standby {name}")
    else:
        obj = vc.vm(vm.moref)
        if obj.runtime.powerState != "poweredOff":
            raise EngineError(f"{name} is powered on, so it was not updated. Power it off to continue replication.")
        if obj.snapshot:
            raise EngineError(f"{name} has snapshots, so it was not updated")
    made, _ = vc.disks(obj.config)
    for src, d in zip(point["disks"], order_like(point, made, obj.config), strict=True):
        r = DiskReader(repo, src)
        run.bump(total=src["capacity"])
        run.now(f"Updating the replica's {src['label']}")
        with engine.attached(dst, proxy, d.file, d.uuid, d.capacity, True) as dev:
            write_blocks(run, r, dev, range(r.map.blocks), compare=True)
    engine.db.set_setting(key, {"uuid": obj.config.instanceUuid, "name": name, "point": point["id"],
                                "synced": time.time(), "source": point["vm_name"], "vcenter": dst})  # fmt: skip
    run.log(f"{name} matches {point['id']}")


def replicas(engine) -> list[dict]:
    return [json.loads(r["v"]) | {"key": r["k"]} for r in engine.db.q("SELECT k,v FROM settings WHERE k LIKE 'replica:%'")]


def failover(engine, run, key: str, connect: bool) -> None:
    rec = engine.db.setting(key)
    if not rec or not rec.get("synced"):
        raise InstantError("That replica has not finished its first copy")
    vc = engine.vcenter(rec["vcenter"])
    info = next((v for v in vc.list_vms() if v.instance_uuid == rec["uuid"]), None)
    if not info:
        raise InstantError("The replica VM no longer exists")
    vm = vc.vm(info.moref)
    if connect:
        ch = []
        for d in vm.config.hardware.device:
            if isinstance(d, vim.vm.device.VirtualEthernetCard):
                d.connectable.startConnected = True
                ch.append(vim.vm.device.VirtualDeviceSpec(operation="edit", device=d))
        if ch:
            vc.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=ch)))
    vc.power_on(vm)
    run.log(f"{rec['name']} is running, as of {rec['point']}")
