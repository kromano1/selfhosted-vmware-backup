import json
import os
import secrets
import time
import zipfile

import pytest
from pyVmomi import vim

from vmbackup.engine import EngineError
from vmbackup.guestfs import GuestFSError
from vmbackup.repository import BLOCK_SIZE as MB
from vmbackup.repository import DiskReader
from vmbackup.vsphere import VCenter, VSphereError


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
