import json
import os
import secrets
import time
import zipfile
from types import SimpleNamespace

import pytest
from pyVmomi import vim, vmodl

from vmbackup import report, watch
from vmbackup.engine import EngineError
from vmbackup.guestfs import GuestFSError
from vmbackup.repository import BLOCK_SIZE as MB
from vmbackup.repository import DiskReader
from vmbackup.vsphere import VCenter, VSphereError, mac_type, msg


def job(e, **kw):
    spec = {"vcenter": e.vid, "repo": 1, "type": "image", "vms": [e.vm.instance_uuid],
            "guest": {"mode": "off"}, "retention": {"last": 10}, **kw}  # fmt: skip
    return e.db.x("INSERT INTO jobs(name,enabled,spec) VALUES(?,1,?)", secrets.token_hex(4), json.dumps(spec))


def content(e, p, i=-1):
    r = DiskReader(e.engine.repo(1), p["disks"][i])
    return r.pread(r.size, 0)


def latest(e, repo=1):
    return e.engine.repo(repo).list_points(e.vm.instance_uuid)[-1]


def attached_count(e):
    return len(VCenter.disks(e.vc.vm(e.proxy.moref).config)[0])


def snaps(e):
    return e.vc.own_snapshots(e.vc.vm(e.vm.moref))


def fill(e, off, n):
    data = secrets.token_bytes(n)
    e.storage.write(e.disk.file, off, data)
    return data


def test_full_then_incremental_then_restore(env):
    e = env
    fill(e, 0, 3 * MB)
    fill(e, 10 * MB, 2 * MB)
    base = attached_count(e)
    j = job(e)
    r1 = json.loads(e.wait(e.engine.run_job(j, "t"))["stats"])
    p1 = latest(e)
    before = e.storage.path(e.disk.file).read_bytes()
    assert content(e, p1) == before and not p1["incremental"]
    assert r1["read"] == 5 * MB, "only allocated blocks are read"

    fill(e, 11 * MB + 5, 100)
    r2 = json.loads(e.wait(e.engine.run_job(j, "t"))["stats"])
    p2 = latest(e)
    after = e.storage.path(e.disk.file).read_bytes()
    assert p2["incremental"] and r2["read"] == MB, "one changed block is read"
    assert content(e, p2) == after and content(e, p1) == before

    assert attached_count(e) == base and not snaps(e)
    assert not e.db.q("SELECT * FROM inflight")
    log = e.storage.log
    assert log.index("detach") < log.index("remove snapshot"), "disks are detached before snapshot removal"
    assert "attach rw" not in log, "a backup never attaches a disk writable"

    t = e.vc.list_targets()
    target = {"name": "restored-" + secrets.token_hex(3), "host": t["hosts"][0]["id"],
              "datastore": t["datastores"][0]["id"], "network": t["networks"][0]["id"]}  # fmt: skip
    e.wait(e.engine.restore_vm(1, e.vm.instance_uuid, p1["id"], e.vid, target, "t"))
    new = next(v for v in e.vc.list_vms() if v.name == target["name"])
    vm = e.vc.vm(new.moref)
    disks = VCenter.disks(vm.config)[0]
    assert new.power == "poweredOff" and len(disks) == 2
    big = next(d for d in disks if d.capacity == e.disk.capacity)
    assert e.storage.path(big.file).read_bytes() == before
    nic = next(d for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard))
    assert not nic.connectable.startConnected
    assert attached_count(e) == base
    with pytest.raises(EngineError, match="already exists"):
        e.engine.restore_vm(1, e.vm.instance_uuid, p1["id"], e.vid, target, "t")


def test_roll_back_in_place(env):
    e = env
    fill(e, 4 * MB, 3 * MB)
    j = job(e)
    e.wait(e.engine.run_job(j, "t"))
    p = latest(e)
    good = e.storage.path(e.disk.file).read_bytes()
    fill(e, 5 * MB, MB)
    r = e.wait(e.engine.restore_in_place(1, e.vm.instance_uuid, p["id"], e.vid, True, "t"))
    assert e.storage.path(e.disk.file).read_bytes() == good
    assert json.loads(r["stats"])["written"] == MB, "only the differing block is written"
    assert e.vc.vm(e.vm.moref).runtime.powerState == "poweredOn"
    # The write bypassed change tracking, so the next backup must not trust it.
    e.wait(e.engine.run_job(j, "t"))
    assert not latest(e)["incremental"] and content(e, latest(e)) == good
    e.wait(e.engine.run_job(j, "t"))
    assert latest(e)["incremental"]


def nics(vm):
    return [d for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard)]


def network(vm):
    return VCenter.describe(vm.config, vm.network)["nics"][0]["network"]


def test_in_place_brings_back_a_deleted_vm_as_it_was(env):
    e = env
    fill(e, 2 * MB, 3 * MB)
    j = job(e)
    e.wait(e.engine.run_job(j, "t"))
    p1, first = latest(e), e.storage.path(e.disk.file).read_bytes()
    fill(e, 9 * MB, MB)
    e.wait(e.engine.run_job(j, "t"))
    p2, second = latest(e), e.storage.path(e.disk.file).read_bytes()
    key, old = e.vm.instance_uuid, e.vc.vm(e.vm.moref)
    was = {"name": old.name, "uuid": old.config.uuid, "mac": nics(old)[0].macAddress, "host": old.runtime.host._moId,
           "folder": old.parent._moId, "pool": old.resourcePool._moId, "cpus": old.config.hardware.numCPU, "net": network(old)}  # fmt: skip
    o = e.engine.origin(1, key, p2["id"])
    assert o["exists"] and not o["blocked"] and o["name"] == was["name"] and o["host"] == was["host"]
    assert o["cpus"] == was["cpus"] and o["nics"][0]["id"] and o["datastore_name"]

    e.vc.destroy(old)
    e.storage.forget()
    o = e.engine.origin(1, key, p2["id"])
    assert not o["exists"] and not o["need"] and not o["lost"] and o["host"] == was["host"], o
    e.wait(e.engine.restore_in_place(1, key, p2["id"], e.vid, True, "t"))
    info = next(v for v in e.vc.list_vms() if v.instance_uuid == key)
    vm = e.vc.vm(info.moref)
    assert info.name == was["name"] and vm.config.uuid == was["uuid"] and info.power == "poweredOn"
    assert vm.runtime.host._moId == was["host"] and vm.parent._moId == was["folder"] and vm.resourcePool._moId == was["pool"]
    assert nics(vm)[0].macAddress == was["mac"] and network(vm) == was["net"] != ""
    assert nics(vm)[0].connectable.startConnected
    big = next(d for d in VCenter.disks(vm.config)[0] if d.capacity == e.disk.capacity)
    assert e.storage.path(big.file).read_bytes() == second

    # It is the same VM: an older point can still be put back in place, and the next backup reads everything.
    e.vm.moref, e.disk = info.moref, big
    e.wait(e.engine.run_job(j, "t"))
    assert not latest(e)["incremental"] and latest(e)["vm_key"] == key
    e.wait(e.engine.restore_in_place(1, key, p1["id"], e.vid, False, "t"))
    assert e.storage.path(big.file).read_bytes() == first
    assert nics(e.vc.vm(info.moref))[0].connectable.startConnected, "in place changes no settings"
    e.wait(e.engine.restore_in_place(1, key, p1["id"], e.vid, True, "t", unplugged=True))
    vm = e.vc.vm(info.moref)
    assert not nics(vm)[0].connectable.startConnected and vm.runtime.powerState == "poweredOn" and network(vm) == was["net"]
    e.vc.destroy(vm)
    e.wait(e.engine.restore_in_place(1, key, p2["id"], e.vid, False, "t", unplugged=True))
    vm = e.vc.vm(next(v for v in e.vc.list_vms() if v.instance_uuid == key).moref)
    assert not nics(vm)[0].connectable.startConnected and network(vm) == was["net"], "the card is there, but not connected"
    assert sum(v.instance_uuid == key for v in e.vc.list_vms()) == 1


def test_a_disk_keeps_its_history_when_a_vm_is_rebuilt(env):
    e = env
    disk = type("D", (), {"uuid": "ccc", "capacity": 5})()
    src = {"uuid": "aaa", "capacity": 5}
    assert not e.engine._same_disk(src, [disk])
    e.db.set_setting("rebuilt_disks", {"bbb": "aaa", "ccc": "bbb"})
    assert e.engine._same_disk(src, [disk]) is disk and e.engine._same_disk({"uuid": "bbb", "capacity": 5}, [disk]) is disk
    assert not e.engine._same_disk({**src, "capacity": 6}, [disk]) and not e.engine._same_disk({"uuid": "x", "capacity": 5}, [disk])


def test_in_place_asks_for_what_an_old_backup_does_not_say(env, monkeypatch):
    e = env
    fill(e, 0, MB)
    e.wait(e.engine.run_job(job(e), "t"))
    key, pid = e.vm.instance_uuid, latest(e)["id"]
    repo = e.engine.repo(1)
    load = repo.load_point
    monkeypatch.setattr(repo, "load_point", lambda *a: {k: v for k, v in load(*a).items() if k != "place"})
    e.vc.destroy(e.vc.vm(e.vm.moref))
    e.storage.forget()
    assert e.engine.origin(1, key, pid)["need"] == ["host", "datastore"]
    with pytest.raises(EngineError, match="Choose a host and a datastore"):
        e.engine.restore_in_place(1, key, pid, e.vid, False, "t")
    t = e.vc.list_targets()
    e.wait(e.engine.restore_in_place(1, key, pid, e.vid, False, "t", t["hosts"][0]["id"], t["datastores"][0]["id"]))
    back = next(v for v in e.vc.list_vms() if v.instance_uuid == key)
    e.vm.moref = back.moref
    assert e.engine.origin(1, key, pid)["exists"]


def test_in_place_says_why_it_cannot(env):
    e = env
    fill(e, 0, MB)
    e.wait(e.engine.run_job(job(e), "t"))
    key, pid = e.vm.instance_uuid, latest(e)["id"]
    vm = e.vc.vm(e.vm.moref)
    snap = e.vc.snapshot(vm, "by hand", None)
    assert "snapshot" in e.engine.origin(1, key, pid)["blocked"]
    with pytest.raises(EngineError, match="somewhere else"):
        e.engine.restore_in_place(1, key, pid, e.vid, True, "t")
    e.vc.remove_snapshot(snap)
    e.disk.capacity += MB
    assert not e.engine.origin(1, key, pid)["blocked"]


def test_somewhere_else_with_other_settings(env):
    e = env
    fill(e, 0, MB)
    e.wait(e.engine.run_job(job(e), "t"))
    key, pid = e.vm.instance_uuid, latest(e)["id"]
    t = e.vc.list_targets()
    assert all(h["datastores"] for h in t["hosts"]) and any(f["path"] == "" for f in t["folders"])
    name = "restored-changed-" + secrets.token_hex(3)
    target = {"name": name, "host": t["hosts"][0]["id"], "datastore": t["datastores"][0]["id"], "networks": {"0": None},
              "network": t["networks"][0]["id"], "cpus": 6, "memory_mb": 3072}  # fmt: skip
    with pytest.raises(EngineError, match="needs its own identity"):
        e.engine.restore_vm(1, key, pid, e.vid, {**target, "keep_uuid": True}, "t")
    e.wait(e.engine.restore_vm(1, key, pid, e.vid, target, "t"))
    new = next(v for v in e.vc.list_vms() if v.name == name)
    vm = e.vc.vm(new.moref)
    assert (vm.config.hardware.numCPU, vm.config.hardware.memoryMB) == (6, 3072) and 6 % vm.config.hardware.numCoresPerSocket == 0
    assert not nics(vm) and new.instance_uuid != key
    assert next(v for v in e.vc.list_vms() if v.instance_uuid == key).name == e.vm.name, "the original is left alone"


@pytest.mark.parametrize(("mac", "kind"), [("00:50:56:9a:00:01", "assigned"), ("00:50:56:01:00:01", "manual"),
                                           ("00:0c:29:aa:00:01", "generated"), ("02:aa:bb:00:00:01", "manual")])  # fmt: skip
def test_who_gave_out_a_mac_address(mac, kind):
    assert mac_type(mac) == kind


def test_damaged_point_never_touches_the_vm(env):
    e = env
    fill(e, 0, 2 * MB)
    e.wait(e.engine.run_job(job(e), "t"))
    for f in (e.engine.repo(1).path / "packs").glob("*/*"):
        b = bytearray(f.read_bytes())
        b[4000] ^= 255
        f.write_bytes(b)
    now = e.storage.path(e.disk.file).read_bytes()
    r = e.wait(e.engine.restore_in_place(1, e.vm.instance_uuid, latest(e)["id"], e.vid, True, "t"), ("failed",))
    assert "nothing was changed" in r["error"]
    assert e.storage.path(e.disk.file).read_bytes() == now
    assert e.vc.vm(e.vm.moref).runtime.powerState == "poweredOn"
    e.wait(e.engine.verify(1, None, None, "t"), ("failed",))


def test_checks_and_cleanups_show_how_far_they_are(env):
    e = env
    fill(e, 0, 4 * MB)
    j = job(e)
    r = json.loads(e.wait(e.engine.run_job(j, "t"))["stats"])
    item = r["items"][0]
    assert item["read"] == 4 * MB and item["stored"] and not {"now", "done", "total"} & set(item), "a finished one keeps only results"
    s = json.loads(e.wait(e.engine.verify(1, None, None, "t"))["stats"])
    assert s["done"] == s["total"] > 4 * MB and "every block" in s["now"]
    s = json.loads(e.wait(e.engine.maintain(1, "t"))["stats"])
    assert s["done"] == s["total"] > 0 and (s["step"], s["of"]) == (2, 2)
    s = json.loads(e.wait(e.engine.restore_in_place(1, e.vm.instance_uuid, latest(e)["id"], e.vid, True, "t"))["stats"])
    assert s["done"] == s["total"] == sum(d["capacity"] for d in latest(e)["disks"]) and s["work"] > 4 * MB


def test_guest_processing_modes(env, monkeypatch):
    e = env
    fill(e, 0, MB)
    monkeypatch.setattr(type(e.vc), "quiesce_works", False)
    r = e.wait(e.engine.run_job(job(e, guest={"mode": "require"}), "t"), ("failed",))
    assert "Application-aware snapshot failed" in r["stats"]
    assert not e.engine.repo(1).list_points() and not snaps(e)
    e.wait(e.engine.run_job(job(e, guest={"mode": "prefer"}), "t"), ("warning",))
    assert latest(e)["consistency"] == "crash"


def test_failure_cleans_up(env):
    e = env
    fill(e, 0, MB)
    base = attached_count(e)
    e.storage.fail_attach = True
    e.wait(e.engine.run_job(job(e), "t"), ("failed",))
    assert attached_count(e) == base and not snaps(e)
    assert not e.engine.repo(1).list_points()


def refusal(text="Provided backing file is not accessible from host."):
    """What vCenter sends: a general sentence, and the reason in a list next to it."""
    f = vim.fault.InvalidDeviceSpec(msg="Invalid configuration for device '0'.")
    f.faultMessage = [vmodl.LocalizableMessage(key="x", message=x) for x in ("Device: VirtualDisk.", text)]
    return f


def test_the_whole_reason_of_vcenter_is_kept():
    assert msg(refusal()) == "Invalid configuration for device '0'. Device: VirtualDisk. Provided backing file is not accessible from host."
    assert msg(vim.fault.InvalidDeviceSpec(msg="Plain")) == "Plain"


def test_a_refused_disk_is_tried_again_and_then_explained(env, monkeypatch):
    e, real, left = env, VCenter._attach, [2]
    monkeypatch.setattr("vmbackup.vsphere.time.sleep", lambda s, r=time.sleep: r(min(s, 0.1)))

    def flaky(self, *a):
        if left[0]:
            left[0] -= 1
            raise refusal("The file is not known yet.")
        return real(self, *a)

    monkeypatch.setattr(VCenter, "_attach", flaky)
    j = job(e)
    fill(e, 0, MB)
    e.wait(e.engine.run_job(j, "t"))
    assert len(e.engine.repo(1).list_points(e.vm.instance_uuid)) == 1 and left[0] == 0

    left[0] = 99
    fill(e, 0, MB)
    r = e.wait(e.engine.run_job(j, "t"), "failed")
    why = json.loads(r["stats"])["items"][0]["error"]
    assert "could not connect [" in why and "The file is not known yet." in why
    assert not snaps(e) and left[0] == 96, "tried three times, and nothing stays behind"


def test_a_datastore_out_of_reach_is_said_before_anything_is_connected(env, monkeypatch):
    e = env
    e.storage.log.clear()
    real = VCenter.out_of_reach

    class Host:
        """The host of the backup server, with none of the datastores that count."""

        _moId, name, datastore = "host-b", "esx-b", [SimpleNamespace(name="only-here", host=[])]

    def elsewhere(self, proxy, file, vm=None):
        assert real(self, proxy, file, vm) == "", "in the simulator everything is in reach"
        return real(self, SimpleNamespace(runtime=SimpleNamespace(host=Host())), file, vm)

    monkeypatch.setattr(VCenter, "out_of_reach", elsewhere)
    r = e.wait(e.engine.run_job(job(e), "t"), "failed")
    why = json.loads(r["stats"])["items"][0]["error"]
    assert "runs on the host esx-b, which cannot reach the datastore" in why and "Move the backup server's VM to DC0_" in why
    assert not any(x.startswith("attach") for x in e.storage.log) and not snaps(e)


def test_a_disk_that_was_left_behind_is_named(env):
    e, proxy = env, env.vc.vm(env.proxy.moref)
    own = next(d for d in proxy.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk))
    why = e.vc.out_of_reach(proxy, own.backing.fileName)
    assert "still connected to the backup server as" in why and "do not tick to delete its files" in why


def test_crash_recovery(env):
    """Leave a snapshot and an attached disk behind, as a power cut would."""
    e = env
    base = attached_count(e)
    vm, proxy = e.vc.vm(e.vm.moref), e.vc.vm(e.proxy.moref)
    e.vc.snapshot(vm, "vmbackup-crashed", None)
    att = e.vc.attach(proxy, e.disk.file, False)
    e.db.x("INSERT INTO inflight(kind,vcenter,vm,data) VALUES('snapshot',?,?,'{}')", e.vid, vm._moId)
    e.db.x("INSERT INTO inflight(kind,vcenter,vm,data) VALUES('disk',?,?,?)", e.vid, proxy._moId,
           json.dumps({"key": att.key, "unit": att.unit, "uuid": att.uuid, "capacity": att.capacity}))  # fmt: skip
    assert attached_count(e) == base + len([0]) or attached_count(e) == base  # independent disks are not listed
    e.engine.recover()
    assert not snaps(e) and not e.db.q("SELECT * FROM inflight")
    n = sum(isinstance(d, vim.vm.device.VirtualDisk) for d in e.vc.vm(e.proxy.moref).config.hardware.device)
    assert n == 1


def test_retention_and_second_copy(env):
    e = env
    j = job(e, retention={"last": 2}, copy_repo=2)
    for i in range(4):
        fill(e, i * MB, MB)
        e.wait(e.engine.run_job(j, "t"))
    a, b = (e.engine.repo(r).list_points(e.vm.instance_uuid) for r in (1, 2))
    assert len(a) == 2 and [p["id"] for p in a] == [p["id"] for p in b]
    e.wait(e.engine.maintain(1, "t"))
    want = e.storage.path(e.disk.file).read_bytes()
    assert content(e, latest(e)) == want
    r = DiskReader(e.engine.repo(2), latest(e, 2)["disks"][-1])
    assert r.pread(r.size, 0) == want


def test_browse_and_download(env):
    """Put a real ext4 filesystem on the disk, back it up, and pull a file out."""
    import shutil
    import subprocess

    if not shutil.which("guestfish") or not shutil.which("mkfs.ext4"):
        pytest.skip("libguestfs is not installed")
    e = env
    src = e.storage.root / "tree"
    (src / "docs").mkdir(parents=True)
    body = secrets.token_bytes(2 * MB + 77)
    (src / "docs" / "report.bin").write_bytes(body)
    (src / "docs" / "note.txt").write_text("hello")
    log = "".join(f"line {i}\n" for i in range(300_000))
    (src / "logs").mkdir()
    (src / "logs" / "big.log").write_text(log)
    (src / "logs" / "link").symlink_to("big.log")
    (src / "logs" / "empty").touch()
    os.mkfifo(src / "logs" / "pipe")
    img = e.storage.path(e.disk.file)
    subprocess.run(["mkfs.ext4", "-q", "-F", "-d", str(src), str(img)], check=True)
    e.storage.writes.setdefault(e.disk.file, []).append((e.storage.epoch.get(e.disk.file, 0), 0, e.disk.capacity))
    e.wait(e.engine.run_job(job(e), "t"))

    def pull(p, folder):
        sid = e.engine.browse(1, e.vm.instance_uuid, p["id"], "t")
        with pytest.raises(EngineError):
            e.engine.browser(sid, "someone-else")
        b = e.engine.browser(sid, "t")
        for _ in range(1200):
            if b["state"] != "opening":
                break
            time.sleep(0.1)
        assert b["state"] == "ready", b["error"]
        vol = b["fs"].volumes[0]["id"]
        rid = e.engine.archive(sid, vol, [folder], "t")
        e.wait(rid)
        with zipfile.ZipFile(e.engine.spool / f"{rid}.zip") as z:
            assert z.read("docs/report.bin") == body and z.read("docs/note.txt") == b"hello"
        e.engine.close_browser(sid)

    def look(p):
        """Read parts of files, as the viewer does."""
        sid = e.engine.browse(1, e.vm.instance_uuid, p["id"], "t")
        b = e.engine.browser(sid, "t")
        while b["state"] == "opening":
            time.sleep(0.1)
        fs, out = b["fs"], e.engine.spool / "part"
        vol, part = fs.volumes[0]["id"], lambda *a: (fs.part(fs.volumes[0]["id"], *a), out.read_bytes())
        assert part("/logs/big.log", out, 1000) == (len(log), log[:1000].encode())
        assert part("/logs/big.log", out, 1_500_000, True) == (len(log), log[-1_500_000:].encode())
        assert part("/docs/note.txt", out, 1000, True) == (5, b"hello")
        assert part("/logs/empty", out, 1000) == (0, b"")
        for bad in ("/logs/pipe", "/logs", "/logs/none"):
            with pytest.raises(GuestFSError):
                fs.part(vol, bad, out, 10)
        e.engine.leave_browser(sid)
        assert e.engine.browse(1, e.vm.instance_uuid, p["id"], "t") == sid, "opened again at once"
        assert e.engine.browse(1, e.vm.instance_uuid, p["id"], "someone-else") != sid
        e.engine.leave_browser(sid)
        b["left"] -= 601
        e.engine._reap_browsers()
        assert sid not in e.engine.browsers

    pull(latest(e), "/docs")
    look(latest(e))

    # The same data as a file-level backup job, reading only one folder.
    j = job(e, type="files", paths=["/docs"])
    e.wait(e.engine.run_job(j, "t"))
    p = latest(e)
    assert p["kind"] == "files" and p["files"] == 2
    pull(p, "/docs")
    r = json.loads(e.wait(e.engine.run_job(j, "t"))["stats"])
    assert r["read"] == 0, "unchanged files are not read again"
    e.wait(e.engine.run_job(job(e, type="files", paths=["/docs", "/logs"]), "t"))
    look(latest(e))


def test_certificate_pin_is_enforced(env):
    port = e_port = env.vc.port
    with pytest.raises(VSphereError, match="certificate changed"):
        _ = VCenter("127.0.0.1", "u", "p", "00" * 32, port).si
    with pytest.raises(VSphereError, match="not trusted"):
        _ = VCenter("127.0.0.1", "u", "p", "", e_port).si


def test_a_failed_vm_is_tried_again(env, monkeypatch):
    e, tries = env, []
    real = e.engine._backup_vm

    def flaky(*a, **k):
        tries.append(1)
        if len(tries) < 3:
            raise EngineError("the host was busy")
        return real(*a, **k)

    monkeypatch.setattr(e.engine, "_backup_vm", flaky)
    r = e.wait(e.engine.run_job(job(e, retries=1, retry_minutes=0), "t"), ok=("failed",))
    items = json.loads(r["stats"])["items"]
    assert len(tries) == 2 and [i["status"] for i in items] == ["failed"], "one entry for the VM, whatever the number of tries"
    r = e.wait(e.engine.run_job(job(e, retries=3, retry_minutes=0), "t"))
    assert len(tries) == 3 and [i["status"] for i in json.loads(r["stats"])["items"]] == ["success"]


def test_one_vm_of_a_job(env):
    e = env
    everyone = job(e, select="all", vms=[])
    r = e.wait(e.engine.run_job(everyone, "t", e.vm.instance_uuid))
    items = json.loads(r["stats"])["items"]
    assert [i["name"] for i in items] == [e.vm.name] and e.vm.name in r["title"]
    assert items[0]["read"] == json.loads(r["stats"])["read"]
    assert {"stored", "seconds", "size", "consistency", "incremental"} <= set(items[0])
    with pytest.raises(EngineError, match="does not back up this VM"):
        e.engine.run_job(everyone, "t", "unknown")


def test_kept_points_do_not_expire(env):
    e = env
    j = job(e, retention={"last": 2})
    e.wait(e.engine.run_job(j, "t"))
    first = latest(e)["id"]
    e.db.set_setting("kept", {f"1/{e.vm.instance_uuid}/{first}": "before the upgrade"})
    for i in range(4):
        fill(e, i * MB, MB)
        e.wait(e.engine.run_job(j, "t"))
    left = [p["id"] for p in e.engine.repo(1).list_points(e.vm.instance_uuid)]
    assert first in left and len(left) == 3, "the kept one does not use up a place"
    e.db.set_setting("kept", {})
    e.wait(e.engine.run_job(j, "t"))
    assert first not in [p["id"] for p in e.engine.repo(1).list_points(e.vm.instance_uuid)]


def test_what_is_left_out_is_named_with_the_reason(env):
    e, key = env, env.vm.instance_uuid
    row = lambda: next(v for v in watch.coverage(e.engine) if v["key"] == key)  # noqa: E731
    others = [v.instance_uuid for v in e.vc.list_vms() if v.instance_uuid != key]
    assert (row()["excluded"], row()["skip"]) == (False, "")

    every = job(e, select="all", vms=[key, *others[1:]], schedule={"type": "manual"})
    name = e.db.one("SELECT name FROM jobs WHERE id=?", every)["name"]
    assert row()["skip"] == "job" and row()["why"] == f"Left out in the job {name}"
    spec = json.loads(e.db.one("SELECT spec FROM jobs WHERE id=?", every)["spec"])
    assert e.vm.name in e.engine.left_out(spec)["in this job"]

    chosen = job(e, vms=[key], schedule={"type": "manual"})
    assert not row()["excluded"], "another job backs it up"
    e.db.set_setting("exclusions", [key])
    assert row()["skip"] == "never" and "Settings" in row()["why"]
    spec = json.loads(e.db.one("SELECT spec FROM jobs WHERE id=?", chosen)["spec"])
    assert e.engine.left_out(spec) == {"in the general settings": [e.vm.name]} and not e.engine.select_vms(spec)


def slowed(e, monkeypatch, j):
    """Start a job that reads slowly, and wait until it is reading."""
    monkeypatch.setattr(e.engine.pacer, "wait", lambda n, cancel: cancel.wait(0.1))
    n = e.engine.run_job(j, "t")
    run = e.engine.active[n]
    until(lambda: run.stats["done"] > 3 * MB)
    return n, run


def until(true, seconds=20):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "that never happened"
        time.sleep(0.02)


def test_a_job_can_be_paused_and_goes_on_where_it_was(env, monkeypatch):
    e = env
    want = fill(e, 0, 22 * MB)
    n, run = slowed(e, monkeypatch, job(e, workers=2))
    run.pause("alex")
    time.sleep(0.3)
    at = run.stats["done"]
    time.sleep(1)
    assert run.stats["done"] == at < run.stats["total"] and run.stats["paused"]["by"] == "alex"
    assert run.pace()["speed"] is None and e.engine.busy(), "an update has to wait"
    run.resume("Continued by alex")
    r = e.wait(n)
    assert content(e, latest(e))[: len(want)] == want
    said, stats = str(e.db.q("SELECT msg FROM runlog WHERE run=?", n)), json.loads(r["stats"])
    assert "Paused by alex" in said and "Continued by alex" in said and "paused" not in stats and stats["idle"] >= 1
    assert latest(e)["seconds"] < r["ended"] - r["started"] - 0.9, "waiting is not part of how long a backup takes"


def test_a_pause_ends_by_itself(env, monkeypatch):
    fill(env, 0, 20 * MB)
    n, run = slowed(env, monkeypatch, job(env))
    run.longest = 0.5
    run.pause("alex")
    env.wait(n)
    assert "Continued by itself" in str(env.db.q("SELECT msg FROM runlog WHERE run=?", n))


@pytest.mark.parametrize("paused", [False, True])
def test_a_job_can_be_cancelled(env, monkeypatch, paused):
    e = env
    fill(e, 0, 22 * MB)
    n, run = slowed(e, monkeypatch, job(e))
    if paused:
        run.pause("alex")
    run.stop("alex")
    r = e.wait(n, ("cancelled",))
    assert json.loads(r["stats"])["items"][0]["status"] == "cancelled" and "stopping" not in r["stats"]
    assert not e.vc.own_snapshots(e.vc.vm(e.vm.moref)) and not e.db.q("SELECT 1 FROM inflight"), "nothing is left on the VM"
    assert not e.engine.repo(1).list_points(e.vm.instance_uuid)
    with pytest.raises(EngineError, match="being cancelled"):
        run.pause("alex")


def test_progress_counts_vms_that_have_not_started():
    from vmbackup.engine import Run

    run = Run(None, 1)
    assert run.percent() is None
    run.stats.update(vms=4, items=[{"status": "success"}, {"status": "running", "done": 5, "total": 10}])
    assert run.percent() == 37.5


def test_a_job_waits_for_a_nas_that_is_still_starting(env, monkeypatch):
    e = env
    monkeypatch.setattr("vmbackup.engine.AGAIN", 0.1)
    want = fill(e, 0, 3 * MB)
    place = e.engine.repo(1).path
    away = place.with_name("away")
    j = job(e)
    time.sleep(2.1)
    place.rename(away)
    n = e.engine.run_job(j, "t")
    run = e.engine.active[n]
    until(lambda: run.waiting)
    assert "Waiting for the storage" in run.stats["now"] and not snaps(e), "no snapshot grows meanwhile"
    time.sleep(0.5)
    away.rename(place)
    r = e.wait(n)
    said = str(e.db.q("SELECT msg FROM runlog WHERE run=?", n))
    assert "gives up after 120 min" in said and "back after" in said
    assert content(e, latest(e))[: len(want)] == want and not run.waiting and json.loads(r["stats"])["idle"] >= 0


@pytest.mark.parametrize("how", ["given up", "at once", "cancelled"])
def test_a_job_does_not_wait_for_ever(env, monkeypatch, how):
    e = env
    monkeypatch.setattr("vmbackup.engine.AGAIN", 0.1)
    e.db.set_setting("nas_wait", {"given up": 0.02, "at once": 0, "cancelled": 120}[how])
    monkeypatch.setattr("vmbackup.engine.int", float, raising=False)
    place, j = e.engine.repo(1).path, job(e)
    time.sleep(2.1)
    place.rename(place.with_name("away"))
    n = e.engine.run_job(j, "t")
    if how == "cancelled":
        until(lambda: e.engine.active[n].waiting)
        e.engine.active[n].stop("alex")
        e.wait(n, ("cancelled",))
    else:
        r = e.wait(n, ("failed",))
        assert "is not available" in r["error"] and ("Waited" in r["error"]) == (how == "given up")


def test_vms_can_be_left_out_by_words_in_their_name(env):
    e = env
    name, key = e.vm.name, e.vm.instance_uuid
    row = lambda: next(v for v in watch.coverage(e.engine) if v["key"] == key)  # noqa: E731
    base = {"select": "all", "vms": [], "schedule": {"type": "manual"}}
    picks = lambda words: [v.name for v in e.engine.select_vms({"vcenter": e.vid, **base, "skip_words": words})]  # noqa: E731
    assert name in picks([]) and name in picks(["no such word", " "])
    for words in ([name[2:6].upper()], ["zzz", f"{name[:3]}*"], [f"?{name[1:]}"]):
        assert name not in picks(words), words
    assert name in picks([f"{name[1:4]}*"]), "a word with * has to fit from the start"
    j = job(e, **base, skip_words=[name])
    title = e.db.one("SELECT name FROM jobs WHERE id=?", j)["name"]
    r = row()
    assert (r["skip"], r["skip_job"], r["jobs"]) == ("job", j, []) and r["why"] == f"Left out in the job {title} by a word in its name"
    assert e.engine.left_out({"vcenter": e.vid, **base, "skip_words": [name]}) == {f"by a word in the name ({name})": [name]}
    chosen = job(e, skip_words=[name], schedule={"type": "manual"})
    assert row()["jobs"] == [chosen], "a VM that was chosen one by one is backed up whatever its name"


def test_the_log_says_what_was_done_and_how_long_it_took(env):
    e = env
    fill(e, 0, 5 * MB)
    j = job(e, immutable_days=3)
    said = []
    for _ in range(2):
        n = e.engine.run_job(j, "t")
        r = e.wait(n)
        said.append({lv: [x["msg"] for x in e.db.q("SELECT msg FROM runlog WHERE run=? AND level=?", n, lv)] for lv in ("info", "detail")})
        fill(e, 8 * MB, 2 * MB)
    first, second = ("\n".join(s["detail"]) for s in said)
    assert "because this is its first backup" in first and "changed since" in second
    for part in ("readers for each disk", "VMware Tools", "Attached in", "snapshot removed in", "new blocks were stored", "Locked until",
                 "of this job kept"):  # fmt: skip
        assert part in first, part
    main = "\n".join(said[0]["info"])
    assert "Backing up 1 VM:" in main and "over the whole job" in main and "readers" not in main
    text = report.log_text(e.engine, e.db.one("SELECT * FROM runs WHERE id=?", n))
    assert text.count("\n") > 15 and "Result: success" in text and second.splitlines()[0] in text and f"  {e.vm.name}: success" in text
    assert r["status"] == "success"


def test_new_vms_join_a_job_for_every_vm_and_are_named(env):
    e = env
    base = {"select": "all", "vms": [], "schedule": {"type": "manual"}}
    others = [v.name for v in e.vc.list_vms() if v.instance_uuid != e.vm.instance_uuid]
    j = job(e, **base, skip_words=others)
    logs = lambda n: str(e.db.q("SELECT msg FROM runlog WHERE run=?", n))  # noqa: E731
    n = e.engine.run_job(j, "t")
    e.wait(n)
    assert "New since" not in logs(n), "there is nothing to compare the first run with"
    e.db.set_setting(f"seen:{j}", {"gone-id": "old-vm"})
    n = e.engine.run_job(j, "t")
    e.wait(n)
    assert f"New since the last run, and added by itself: {e.vm.name}" in logs(n) and "Not in this job any more: old-vm" in logs(n)
    n = e.engine.run_job(j, "t")
    e.wait(n)
    assert "New since" not in logs(n)


def test_backups_are_not_forgotten_while_their_nas_is_off(env):
    e = env
    e.wait(e.engine.run_job(job(e, schedule={"type": "manual"}), "t"))
    row = lambda: next(v for v in watch.coverage(e.engine) if v["key"] == e.vm.instance_uuid)  # noqa: E731
    was = row()
    assert was["last"] and not was["away"]
    place = e.engine.repo(1).path
    place.rename(place.with_name("away"))
    time.sleep(2.1)
    now = row()
    assert now["away"] and (now["last"], now["consistency"], now["seconds"]) == (was["last"], was["consistency"], was["seconds"])
    place.with_name("away").rename(place)
    assert not row()["away"]
