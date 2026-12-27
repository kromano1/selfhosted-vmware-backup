"""Connecting NAS shares: what the root service accepts, what it runs, and how the console uses it.

tests/check_shares.py does the same with real NFS and SMB servers on the build machines.
"""

import getpass
import importlib.util
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_api import PW, Client

from vmbackup import storage, watch
from vmbackup.api import create_app
from vmbackup.db import Database
from vmbackup.engine import Engine, RepositoryAway

spec = importlib.util.spec_from_file_location("storage_root", Path(__file__).parent.parent / "deploy/storage.py")
root = importlib.util.module_from_spec(spec)
spec.loader.exec_module(root)

NFS = {"kind": "nfs", "host": "nas.example.lan", "share": "/mnt/tank/backup-store", "folder": "vmbackup"}
SMB = {"kind": "smb", "host": "10.0.0.9", "share": "backup store", "folder": "vmbackup", "user": "HOME\\svc", "password": "p w,o=1"}


class Nas:
    """Stands in for mount and umount: a share is a folder that a mount point is swapped for."""

    def __init__(self, tmp):
        self.tmp, self.up, self.ran, self.logins, self.fail = tmp, {}, [], [], ""
        self.shares = {"nas.example.lan:/mnt/tank/backup-store": tmp / "nfs", "//10.0.0.9/backup store": tmp / "smb"}
        for p in self.shares.values():
            p.mkdir()

    def run(self, *argv, timeout=60, **kw):
        if argv[0] == "mount":
            self.ran.append(argv)
            opts, src, where = argv[4], argv[5], Path(argv[6])
            if "credentials=" in opts:
                f = Path(opts.split("credentials=")[1].split(",")[0])
                self.logins.append((f.read_text(), f.stat().st_mode & 0o777))
            if self.fail or src not in self.shares:
                return subprocess.CompletedProcess(argv, 32, "", self.fail or "mount.nfs: No such file or directory")
            where.rmdir()
            where.symlink_to(self.shares[src])
            self.up[str(where)] = src
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == "umount":
            Path(argv[-1]).unlink()
            Path(argv[-1]).mkdir()
            del self.up[argv[-1]]
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real_run(*argv, timeout=timeout, **{k: v for k, v in kw.items() if k == "cwd"})


real_run = root.run


@pytest.fixture
def nas(tmp_path, monkeypatch):
    n = Nas(tmp_path)
    for k in ("ETC", "BASE", "RUN"):
        (tmp_path / k).mkdir()
        monkeypatch.setattr(root, k, tmp_path / k)
    monkeypatch.setattr(root, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(root, "USER", getpass.getuser())
    monkeypatch.setattr(root, "run", n.run)
    monkeypatch.setattr(root, "mounted", lambda w: str(w) in n.up)
    return n


@pytest.mark.parametrize("bad", [
    {"kind": "ext4"}, {"host": ""}, {"host": "-o"}, {"host": "a b"}, {"host": "nas:/x"}, {"host": "nas\n"}, {"host": "a..b"}, {"host": 5},
    {"share": "/"}, {"share": "/a,exec"}, {"share": "/a/../etc"}, {"share": "/a\nb"}, {"share": "/a\\040b"}, {"share": None},
    {"folder": ".."}, {"folder": "a/b"}, {"folder": ""}, {"folder": "-x"}, {"folder": "a\x00"},
])  # fmt: skip
def test_odd_requests_are_refused_before_anything_runs(nas, bad):
    with pytest.raises(root.StorageError):
        root.op_test({**NFS, **bad})
    assert not nas.ran


@pytest.mark.parametrize("bad", [
    {"share": "a,uid=0"}, {"share": "../x"}, {"share": "a//b"}, {"share": ""}, {"user": ""}, {"user": "a\npassword=b"},
    {"password": "a\ndomain=b"}, {"password": ""},
])  # fmt: skip
def test_odd_smb_requests(nas, bad):
    with pytest.raises(root.StorageError):
        root.op_test({**SMB, **bad})
    assert not nas.ran


@pytest.mark.parametrize("name", ["", "../x", "A", "a/b", "x" * 60, None, "a\n"])
def test_odd_names(nas, name):
    for op in (root.op_connect, root.op_again, root.op_remove):
        with pytest.raises(root.StorageError):
            op({**NFS, "name": name})


def test_trying_a_share_leaves_nothing_behind(nas):
    r = root.op_test(dict(NFS))
    assert r["found"] == "empty" and r["free"] > 0
    assert not nas.up and not list((nas.tmp / "nfs").iterdir()) and not list(root.RUN.iterdir()) and not list(root.ETC.iterdir())
    argv = nas.ran[0]
    assert argv[:4] == ("mount", "-t", "nfs", "-o") and {"nosuid", "nodev", "noexec"} <= set(argv[4].split(","))
    (nas.tmp / "nfs/vmbackup").mkdir()
    (nas.tmp / "nfs/vmbackup/photo.jpg").write_text("x")
    assert root.op_test(dict(NFS))["found"] == "other"
    assert (nas.tmp / "nfs/vmbackup/photo.jpg").exists()


def test_smb_passwords_stay_out_of_sight(nas):
    root.op_connect({**SMB, "name": "main-1"})
    text, mode = nas.logins[0]
    assert text == "username=svc\npassword=p w,o=1\ndomain=HOME\n" and mode == 0o600
    assert not any("p w,o=1" in part for argv in nas.ran for part in argv)
    f = root.ETC / "main-1.json"
    assert f.stat().st_mode & 0o777 == 0o600 and "p w" not in json.dumps(root.op_list({}))
    # An empty password means the saved one, but only for the same NAS and user.
    root.op_test({**SMB, "password": "", "name": "main-1"})
    for other in ({"host": "10.0.0.10"}, {"user": "someone"}):
        with pytest.raises(root.StorageError, match="Enter the password"):
            root.op_test({**SMB, "password": "", "name": "main-1", **other})


def test_connect_keep_and_remove(nas):
    r = root.op_connect({**NFS, "name": "main-1", "found": "empty"})
    assert r["path"] == str(root.BASE / "main-1/vmbackup") and Path(r["path"]).is_dir()
    nas.run("umount", str(root.BASE / "main-1"))
    assert root.op_list({})["shares"]["main-1"]["mounted"] is False
    nas.fail = "mount.nfs: Connection timed out"
    assert root.keep() == 1
    nas.fail = ""
    assert root.keep() == 0 and root.op_list({})["shares"]["main-1"]["mounted"]
    with pytest.raises(root.StorageError, match="There is no repository"):
        root.op_connect({**SMB, "name": "main-1", "found": "repository"})
    assert nas.up[str(root.BASE / "main-1")].startswith("nas"), "a failed change must leave the old share connected"
    root.op_remove({"name": "main-1"})
    assert not nas.up and not list(root.ETC.iterdir()) and not (root.BASE / "main-1").exists()
    assert (nas.tmp / "nfs/vmbackup").is_dir(), "removing a share never touches what is on it"


@pytest.mark.parametrize(("said", "clear"), [
    ("mount.nfs: access denied by server while mounting", "On the NAS, allow"),
    ("mount.nfs: Connection refused", "does not answer"),
    ("mount.nfs: Failed to resolve server x: Name or service not known", "was not found"),
    ("mount: unknown filesystem type 'nfs'.", "linux-generic"),
])  # fmt: skip
def test_problems_are_explained(nas, said, clear):
    nas.fail = said
    with pytest.raises(root.StorageError, match=clear):
        root.op_test(dict(NFS))


@pytest.fixture
def console(nas, tmp_path, monkeypatch):
    """The real API talking to the real service code over a real socket."""
    monkeypatch.setattr(storage, "SOCKET", tmp_path / "s.sock")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(storage.SOCKET))
    srv.listen()

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                req = json.loads(c.recv(65536))
                try:
                    a = {"ok": True, **root.OPS[req["op"]](req)}
                except root.StorageError as e:
                    a = {"error": str(e)}
                c.sendall(json.dumps(a).encode() + b"\n")

    threading.Thread(target=loop, daemon=True).start()
    db = Database(tmp_path / "state/db", b"k" * 32)
    engine = Engine(db, tmp_path / "state")
    code = tmp_path / "code"
    code.write_text("setupsetup")
    c = Client(create_app(db, engine, code, "ab" * 32))
    c("POST", "/api/setup", {"token": "setupsetup", "name": "alex", "password": PW})
    c("POST", "/api/login", {"name": "alex", "password": PW})
    c.engine = engine
    yield c
    srv.close()


def test_a_repository_from_start_to_finish(console, nas):
    phrase = "a long repository passphrase"
    b = {"name": "Main NAS", "share": NFS, "passphrase": phrase, "create": True}
    console("POST", "/api/repos", {**b, "passphrase": "short"}, 409)
    assert not nas.ran, "a bad passphrase is refused before the share is touched"
    console("POST", "/api/repos", {**b, "path": "/mnt/x"}, 400)
    console("POST", "/api/repos", {**b, "create": False}, 409)
    assert not nas.up and console("GET", "/api/repos") == []
    rid = console("POST", "/api/repos", b)["id"]
    console("POST", "/api/repos", {**b, "name": "Again"}, 409)
    r = console("GET", "/api/repos")[0]
    assert r["share"]["connected"] and r["points"] == 0 and "password" not in r["share"]
    assert (nas.tmp / "nfs/vmbackup/vmbackup-repo.json").exists()

    where = str(root.BASE / r["share"]["name"])  # the NAS goes away, and comes back
    nas.run("umount", where)
    assert "tries again every minute" in console("GET", "/api/repos")[0]["error"]
    console("POST", f"/api/repos/{rid}/reconnect")
    assert "error" not in console("GET", "/api/repos")[0]

    assert console("POST", "/api/shares/test", {**NFS, "repo": rid})["found"] == "repository"
    (nas.tmp / "smb/vmbackup").mkdir()
    (nas.tmp / "smb/vmbackup/vmbackup-repo.json").write_text('{"id": "0000000000000000"}')
    assert "different repository" in console("POST", f"/api/repos/{rid}/share", SMB, 409)["error"]
    assert "error" not in console("GET", "/api/repos")[0]
    nas.shares["moved.example.lan:/mnt/tank/backup-store"] = nas.tmp / "nfs"
    console("POST", f"/api/repos/{rid}/share", {**NFS, "host": "moved.example.lan"})
    assert console("GET", "/api/repos")[0]["share"]["host"] == "moved.example.lan"

    console("POST", f"/api/repos/{rid}/delete", {"proof": {"password": PW}})
    assert not nas.up and not list(root.ETC.iterdir())
    console("POST", "/api/repos", {**b, "create": False, "passphrase": "not the right one"}, 409)
    assert not nas.up and not list(root.ETC.iterdir())
    console("POST", "/api/repos", {**b, "create": False})
    assert console("GET", "/api/repos")[0]["points"] == 0


def test_a_share_that_leads_nowhere_is_connected_afresh(console, nas):
    """A NAS that shares its folders before its pool is there hands out the empty folder below it."""
    b = {"name": "Main NAS", "share": NFS, "passphrase": "a long repository passphrase", "create": True}
    rid = console("POST", "/api/repos", b)["id"]
    share = console("GET", "/api/repos")[0]["share"]
    where, empty = root.BASE / share["name"], nas.tmp / "below"
    empty.mkdir()
    db, path = console.engine.db, f"{where}/{NFS['folder']}"  # the stand-in is a link, which was followed when it was added
    db.x("UPDATE repos SET path=?, passphrase=?", path, db.seal(b["passphrase"], f"repo:{path}"))
    console.engine.close_repo(rid)
    where.unlink()
    where.symlink_to(empty)
    time.sleep(2.1)  # a good answer counts for two seconds
    r = console("GET", "/api/repos")[0]
    assert "The NAS may still be starting" in r["error"] and r["share"]["connected"] is False
    until(lambda: "error" not in console("GET", "/api/repos")[0])
    assert len(nas.ran) == 3, "tried out, connected, and once more"

    nas.shares["nas.example.lan:/mnt/tank/backup-store"] = empty  # the pool is still away
    where.unlink()
    where.symlink_to(empty)
    assert "Is the pool imported" in console("POST", f"/api/repos/{rid}/reconnect", status=409)["error"]
    assert root.keep() == 0, "without the folder's name, a share that opens is good enough"
    nas.shares["nas.example.lan:/mnt/tank/backup-store"] = nas.tmp / "nfs"
    console("POST", f"/api/repos/{rid}/reconnect")
    assert "error" not in console("GET", "/api/repos")[0]


def test_a_nas_that_is_off_does_not_hold_up_the_console(console, nas, monkeypatch):
    b = {"name": "Main NAS", "share": NFS, "passphrase": "a long repository passphrase", "create": True}
    rid = console("POST", "/api/repos", b)["id"]
    on, real = threading.Event(), os.statvfs

    def hang(path):
        on.wait(20)
        return real(path)

    monkeypatch.setattr("vmbackup.engine.LOOK", 0.3)
    monkeypatch.setattr("vmbackup.engine.os.statvfs", hang)
    console("GET", "/api/repos")
    began = time.monotonic()
    for _ in range(20):
        assert "does not answer" in console("GET", "/api/repos")[0]["error"]
    with console.engine._m:  # nobody waits for the NAS while holding what everything needs
        pass
    assert time.monotonic() - began < 4
    assert sum(t.name == "look" for t in threading.enumerate()) == 1, "one thread waits, not one for each question"
    on.set()
    until(lambda: "error" not in console("GET", "/api/repos")[0])
    assert console.engine.repo(rid)


def test_a_nas_that_goes_off_in_the_middle_of_a_question(console, nas, monkeypatch):
    """Linux goes on answering from memory for a while, so what comes next can hang although the NAS seemed to be there."""
    b = {"name": "Main NAS", "share": NFS, "passphrase": "a long repository passphrase", "create": True}
    rid = console("POST", "/api/repos", b)["id"]
    off, on, real = threading.Event(), threading.Event(), os.statvfs

    def silent(*a):
        if off.is_set():
            on.wait(20)
        return real(*a) if a else []

    monkeypatch.setattr("vmbackup.engine.LOOK", 0.3)
    monkeypatch.setattr("vmbackup.engine.os.statvfs", silent)
    repo = console.engine.repo(rid)  # a good answer, which counts for two seconds
    monkeypatch.setattr(type(repo.path), "glob", lambda *a, **kw: silent())
    off.set()
    began = time.monotonic()
    with pytest.raises(RepositoryAway, match="does not answer"):
        console.engine.points(rid)
    assert console.engine._m.acquire(timeout=0.5), "nothing that others need is held meanwhile"
    console.engine._m.release()
    assert time.monotonic() - began < 3
    on.set()
    until(lambda: console.engine.points(rid) == [])


def until(true, seconds=15):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "that never happened"
        time.sleep(0.05)


def test_a_repository_without_a_passphrase(console, nas):
    good = console("POST", "/api/repos", {"name": "Safe", "share": NFS, "passphrase": "a long repository passphrase"})["id"]
    console("POST", "/api/repos", {"name": "Open", "share": SMB, "passphrase": "short"}, 409)
    rid = console("POST", "/api/repos", {"name": "Open", "share": SMB})["id"]
    assert {r["name"]: r["protected"] for r in console("GET", "/api/repos")} == {"Safe": True, "Open": False}
    for r in (good, rid):
        watch.save_settings(console.engine, r)
    assert list((nas.tmp / "nfs/vmbackup/settings").iterdir())
    assert not (nas.tmp / "smb/vmbackup/settings").exists(), "stored passwords must not lie there unprotected"
    assert console("POST", "/api/shares/test", {**SMB, "repo": rid}) | {"free": 0, "total": 0} == {
        "found": "repository", "free": 0, "total": 0, "protected": False}  # fmt: skip
    console("POST", f"/api/repos/{rid}/delete", {"proof": {"password": PW}})
    console("POST", "/api/repos", {"name": "Open", "share": SMB, "create": False, "passphrase": "a guess that is long"}, 409)
    console("POST", "/api/repos", {"name": "Open", "share": SMB, "create": False})
