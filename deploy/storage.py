#!/usr/bin/python3 -I
"""Connects NAS shares for Selfhosted VMware Backup. Runs as root, apart from the web console.

The console has no root rights, so it cannot mount anything. It asks for one of a few fixed things over a local socket.
Shares are only ever mounted under /mnt/vmbackup, never with programs, devices or setuid files allowed on them, and their
details are in /etc/vmbackup/shares, which only root can read. A timer connects them after a restart and when a NAS returns.

Only the Python standard library is used.
"""

import contextlib
import errno
import fcntl
import json
import os
import pwd
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ETC = Path("/etc/vmbackup/shares")
BASE = Path("/mnt/vmbackup")
CONNECTIONS = 4
RUN = Path("/run/vmbackup-storage")
LOCK = Path("/run/vmbackup-storage.lock")
USER = "vmbackup"
REPO = "vmbackup-repo.json"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


class StorageError(Exception):
    """A problem worth showing to the administrator as it is."""


# ---------------------------------------------------------------------- checking what was asked


def text(v, limit: int = 256) -> str:
    if not isinstance(v, str) or len(v) > limit or any(ord(c) < 32 or ord(c) == 127 for c in v):
        raise StorageError("That contains characters that cannot be used")
    return v


def host_of(req: dict) -> str:
    h = text(req.get("host", "")).strip()
    if not HOST.fullmatch(h) or ".." in h:
        raise StorageError("Enter the NAS's name or IP address, without a path")
    return h


def share_of(req: dict) -> dict:
    """The parts of a share that may be used, and nothing else."""
    kind, host, share = req.get("kind"), host_of(req), text(req.get("share", ""), 512).strip()
    if kind == "nfs":
        share = "/" + share.strip("/")
        if "," in share or "\\" in share or ".." in share.split("/") or share == "/":
            raise StorageError("Enter the shared folder's full path on the NAS, such as /mnt/tank/backup-store")
        return {"kind": kind, "host": host, "share": share}
    if kind == "smb":
        parts = share.replace("\\", "/").strip("/").split("/")
        if any(not p or p in (".", "..") or re.search(r'[,:*?"<>|]', p) for p in parts):
            raise StorageError("Enter the share's name, such as backup-store")
        user, password = text(req.get("user", "")).strip(), text(req.get("password", ""), 512)
        if not user:
            raise StorageError("Enter a user that may write to the share")
        return {"kind": kind, "host": host, "share": "/".join(parts), "user": user, "password": password}
    raise StorageError("Unknown kind of share")


def name_of(req: dict) -> str:
    n = req.get("name")
    if not isinstance(n, str) or not NAME.fullmatch(n):
        raise StorageError("Bad share name")
    return n


def folder_of(req: dict) -> str:
    f = text(req.get("folder", "")).strip()
    if not FOLDER.fullmatch(f):
        raise StorageError("Use letters, digits, dots, dashes and underscores for the folder on the share")
    return f


# ---------------------------------------------------------------------- saved shares


def load(name: str) -> dict | None:
    try:
        return json.loads((ETC / f"{name}.json").read_text())
    except FileNotFoundError:
        return None


def save(name: str, s: dict) -> None:
    fd = os.open(ETC / f"{name}.new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "w") as f:
        json.dump(s, f)
    (ETC / f"{name}.new").replace(ETC / f"{name}.json")


def mounted(where: Path) -> bool:
    """Read from the kernel's list, because touching a share whose NAS is off can hang."""
    want = str(where)
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        if line.split(" ")[4].encode().decode("unicode_escape") == want:
            return True
    return False


# ---------------------------------------------------------------------- mounting


def own_address(host: str) -> str:
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((host, 9))
        return f"the address {s.getsockname()[0]}"
    return "this server"


def run(*argv: str, timeout: int = 60, **kw) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent"}
    try:
        return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                              timeout=timeout, **kw)  # fmt: skip
    except subprocess.TimeoutExpired:
        raise StorageError("The NAS took too long to answer") from None


@contextlib.contextmanager
def login_file(s: dict):
    """The sign-in for one command, in a file only root can read, so that it never shows in the list of processes."""
    user, _, domain = s["user"].rpartition("\\")[::-1]
    fd, path = tempfile.mkstemp(dir=RUN)
    try:
        with open(fd, "w") as f:
            f.write(f"username={user}\npassword={s['password']}\n" + (f"domain={domain}\n" if domain else ""))
        yield path
    finally:
        os.unlink(path)


def explain(s: dict, said: str) -> str:
    low = said.lower()
    if "unknown filesystem type" in low or "no such device" in low:
        return f"This server's Linux cannot open {s['kind'].upper()} shares. Install the package linux-generic and restart it."
    if s["kind"] == "smb" and ("(13)" in low or "permission denied" in low or "logon_failure" in low or "access_denied" in low):
        return "The NAS refused the user name or password, or this user may not open that share."
    if "access denied" in low or "not permitted" in low or "permission denied" in low:
        return (f"The NAS does not let this server open {s['share']}. On the NAS, allow {own_address(s['host'])} "
                "for that share, and check the path. If it worked before the NAS restarted: see that the dataset is unlocked, "
                "and that the user the share is mapped to (Mapall User) still exists under that name.")  # fmt: skip
    if "no such file" in low or "(2)" in low or "bad_network_name" in low:
        return f"{s['host']} has no share called {s['share']}."
    if any(x in low for x in ("could not resolve", "resolve address", "name or service", "not known", "not_found")):
        return f"The name {s['host']} was not found. Try the NAS's IP address."
    if re.search(r"refused|timed out|io_timeout|no route|unreachable|host is down|\((110|111|112|113|115)\)", low):
        return f"{s['host']} does not answer. Check the address, and that {'NFS' if s['kind'] == 'nfs' else 'SMB'} is turned on there."
    return (said.strip().splitlines() or ["The share could not be opened"])[0][:300]


def single(where: Path) -> bool:
    """Whether an NFS share was connected by an older version, with one connection."""
    with open("/proc/mounts") as f:
        mine = [ln.split() for ln in f if ln.split()[1] == str(where)]
    return any(m[2].startswith("nfs") and "nconnect=" not in m[3] for m in mine)


def mount(s: dict, where: Path) -> None:
    where.mkdir(mode=0o755, parents=True, exist_ok=True)
    safe = "nosuid,nodev,noexec,noatime,hard"
    if s["kind"] == "nfs":
        # Several connections: on a long line one alone slows to a crawl when a packet is lost now and then. Measured at
        # 1 Gbit/s, 20 ms and 2 lost in 10000: 21 MB/s with one, 99 MB/s with four.
        for more in (f",nconnect={CONNECTIONS}", ""):
            r = run("mount", "-t", "nfs", "-o", f"{safe},retry=0{more}", f"{s['host']}:{s['share']}", str(where))
            if not r.returncode or not re.search(r"mount option|invalid argument", r.stderr + r.stdout, re.I):
                break  # an old Linux does not know that option
    else:
        u = pwd.getpwnam(USER)
        with login_file(s) as f:
            opts = f"{safe},vers=3,credentials={f},uid={u.pw_uid},gid={u.pw_gid},forceuid,forcegid,file_mode=0600,dir_mode=0700"
            r = run("mount", "-t", "cifs", "-o", opts, f"//{s['host']}/{s['share']}", str(where))
    if r.returncode:
        raise StorageError(explain(s, r.stderr or r.stdout))


def unmount(where: Path) -> None:
    if mounted(where):
        with contextlib.suppress(StorageError):
            run("umount", str(where), timeout=30)
        if mounted(where):
            run("umount", "-l", str(where), timeout=30)
    if not mounted(where):
        with contextlib.suppress(OSError):
            where.rmdir()


# ---------------------------------------------------------------------- trying a share out


def child(what: str, where: Path, folder: str, user: str | None, timeout: int = 60) -> dict:
    """Touch the share in another process, so a NAS that stops answering cannot take this one with it."""
    kw = {}
    if user:
        u = pwd.getpwnam(user)
        kw = {"user": u.pw_uid, "group": u.pw_gid, "extra_groups": []}
    r = run(sys.executable, "-I", os.path.abspath(__file__), "child", what, str(where), folder, timeout=timeout, cwd="/", **kw)
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise StorageError(f"The share could not be used: {(r.stderr.strip().splitlines() or ['no reason given'])[-1][:200]}") from None


def try_folder(where: Path, folder: str) -> dict:
    """What the backup service itself can do in that folder."""
    d = where / folder
    made = False
    try:
        try:
            d.mkdir(mode=0o700)
            made = True
        except FileExistsError:
            pass
        names = [p.name for p in d.iterdir() if p.name not in ("lost+found", ".vmbackup-test", ".vmbackup-test2")]
        a, b = d / ".vmbackup-test", d / ".vmbackup-test2"
        with open(a, "wb") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            f.write(b"x" * 65536)
            f.flush()
            os.fsync(f.fileno())
        a.replace(b)
        ok = b.stat().st_size == 65536
        b.unlink()
        v = os.statvfs(d)
        found = "repository" if REPO in names else "other" if names else "empty"
        rid, protected = "", True
        if found == "repository":
            with contextlib.suppress(ValueError, AttributeError):
                about = json.loads((d / REPO).read_text()[:65536])
                rid, protected = str(about.get("id", ""))[:64], about.get("format") != 2
        return {"ok": ok, "made": made, "found": found, "id": rid, "protected": protected,
                "free": v.f_bavail * v.f_frsize, "total": v.f_blocks * v.f_frsize}  # fmt: skip
    except PermissionError:
        return {"denied": True, "made": made}
    except OSError as e:
        return {"error": f"The share does not work as it should: {e.strerror}", "made": made}


def look(where: Path, folder: str) -> dict:
    """Whether the folder is there. A NAS that is off does not answer at all, which the caller notices by the time."""
    try:
        os.stat(where / folder)
        return {"ok": True}
    except OSError as e:
        return {"gone": e.errno in (errno.ENOENT, errno.ESTALE), "why": e.strerror}


def give_folder(where: Path, folder: str) -> dict:
    """If the NAS trusts root, make the folder and hand it to the backup service. Never touches one that is already there."""
    u = pwd.getpwnam(USER)
    try:
        os.mkdir(where / folder, 0o700)
        fd = os.open(where / folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchown(fd, u.pw_uid, u.pw_gid)
        finally:
            os.close(fd)
        return {"ok": True}
    except OSError:
        return {"ok": False}


def probe(s: dict, where: Path, folder: str) -> dict:
    r = child("try", where, folder, USER)
    if r.get("denied") and not r["made"] and s["kind"] == "nfs" and child("give", where, folder, None)["ok"]:
        r = {**child("try", where, folder, USER), "made": True}
    if r.get("denied"):
        uid = pwd.getpwnam(USER).pw_uid
        how = "On the NAS, let this user write to the share."
        if s["kind"] == "nfs":
            how = ("On the NAS, map all users of the share to an account that may write to it (TrueNAS calls this Mapall User), "
                   f"or let the numeric user ID {uid} write to it.")  # fmt: skip
        raise StorageError(f"The share opens, but this server may not write to it. {how}")
    if r.get("error") or not r.get("ok"):
        raise StorageError(r.get("error") or "The share did not keep what was written to it")
    return r


def clean(where: Path, folder: str, r: dict) -> None:
    """Take back a folder that only a test made."""
    if r.get("made"):
        with contextlib.suppress(StorageError):
            child("drop", where, folder, USER)
            child("drop", where, folder, None)


@contextlib.contextmanager
def tried_out(s: dict, folder: str):
    where = Path(tempfile.mkdtemp(dir=RUN, prefix="test-"))
    try:
        mount(s, where)
        yield where, probe(s, where, folder)
    finally:
        unmount(where)


# ---------------------------------------------------------------------- what the console can ask for


def saved_password(req: dict, s: dict) -> dict:
    """An empty password means the saved one, if it would go to the same NAS and user as before."""
    if s["kind"] == "smb" and not s["password"]:
        old = load(name_of(req)) if req.get("name") else None
        if not old or (old["kind"], old["host"], old.get("user")) != ("smb", s["host"], s["user"]):
            raise StorageError("Enter the password for the share")
        s["password"] = old["password"]
    return s


def op_find(req: dict) -> dict:
    host = host_of(req)
    if req.get("kind") == "nfs":
        s = {"kind": "nfs", "host": host, "share": ""}
        r = run("showmount", "--no-headers", "-e", host, timeout=25)
        if r.returncode:
            why = explain(s, r.stderr)
            raise StorageError(why if "answer" in why or "found" in why else f"{host} does not list its shares. Type the path instead.")
        found = [line.rsplit(None, 1)[0] for line in r.stdout.splitlines() if line.startswith("/")]
    else:
        s = saved_password(req, share_of({**req, "kind": "smb", "share": "x"}))
        with login_file(s) as f:
            r = run("smbclient", "-g", "-m", "SMB3", "-t", "10", "-A", f, "-L", f"//{host}", timeout=40)
        if r.returncode:
            raise StorageError(explain({**s, "share": "that name"}, r.stderr + r.stdout))
        rows = [line.split("|") for line in r.stdout.splitlines()]
        found = [p[1] for p in rows if p[0] == "Disk" and len(p) > 1 and not p[1].endswith("$")]
    return {"shares": sorted(set(found))[:200]}


def op_test(req: dict) -> dict:
    s, folder = saved_password(req, share_of(req)), folder_of(req)
    with tried_out(s, folder) as (where, r):
        clean(where, folder, r)
        return {k: r[k] for k in ("found", "free", "total", "protected")}


def op_connect(req: dict) -> dict:
    """Save a share under a name and mount it. Replaces what had that name, once the new details have been tried."""
    name, s, folder = name_of(req), saved_password(req, share_of(req)), folder_of(req)
    old, where = load(name), BASE / name
    with tried_out(s, folder) as (tmp, r):
        if req.get("found") and r["found"] != req["found"]:
            clean(tmp, folder, r)
            raise StorageError({"repository": f"There is no repository in the folder {folder} on that share.",
                                "empty": f"The folder {folder} on that share is not empty. Choose another name for it."}
                               .get(req["found"], "The folder is not what was expected"))  # fmt: skip
        if req.get("id") and r["id"] != req["id"]:
            raise StorageError(f"The folder {folder} on that share holds a different repository.")
    unmount(where)
    try:
        mount(s, where)
        save(name, s)
    except StorageError:
        if old:
            with contextlib.suppress(StorageError):
                mount(old, where)
        raise
    return {"path": str(where / folder), "found": r["found"], "id": r["id"], "free": r["free"], "total": r["total"]}


def op_again(req: dict) -> dict:
    name = name_of(req)
    s = load(name)
    if not s:
        raise StorageError("This server no longer has the details of that share. Enter them again.")
    where, folder = BASE / name, folder_of(req) if req.get("folder") else ""
    if req.get("fast") is True and mounted(where) and s["kind"] == "nfs" and single(where):
        run("umount", str(where), timeout=30)  # does nothing if somebody uses it
    if not mounted(where):
        mount(s, where)
    elif child("look", where, folder, USER, 20).get("gone"):
        # The NAS restarted, and this connection still leads to what was there before: to nothing, or to the empty
        # folder that a pool is mounted on later. Only a new connection finds the real one.
        unmount(where)
        mount(s, where)
    if folder and child("look", where, folder, USER, 20).get("gone"):
        raise StorageError(f"{s['host']} answers, but the folder {folder} is not on that share now. Is the pool imported and unlocked?")
    return {}


def op_clock(_req: dict) -> dict:
    """Turn on the machine's own service that keeps its clock right. Schedules, locks and sign-in codes depend on the time."""
    r = run("timedatectl", "set-ntp", "true")
    if r.returncode:
        raise StorageError(f"The machine did not turn on its automatic clock: {(r.stderr or r.stdout).strip()[:200]}")
    return {}


def op_remove(req: dict) -> dict:
    name = name_of(req)
    unmount(BASE / name)
    (ETC / f"{name}.json").unlink(missing_ok=True)
    return {}


def op_list(_req: dict) -> dict:
    out = {}
    for f in sorted(ETC.glob("*.json")):
        s = json.loads(f.read_text())
        out[f.stem] = {**{k: s.get(k, "") for k in ("kind", "host", "share", "user")}, "mounted": mounted(BASE / f.stem)}
    return {"shares": out}


OPS = {"find": op_find, "test": op_test, "connect": op_connect, "again": op_again, "remove": op_remove, "list": op_list,
       "clock": op_clock}  # fmt: skip


@contextlib.contextmanager
def one_at_a_time():
    with open(LOCK, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def serve_socket() -> None:
    """One request from the console, handed over by systemd as standard input."""
    s = socket.socket(fileno=os.dup(0))
    s.settimeout(10)
    try:
        data = b""
        while not data.endswith(b"\n") and len(data) < 8192 and (more := s.recv(4096)):
            data += more
        req = json.loads(data)
        op = OPS[req["op"]]
    except (OSError, ValueError, KeyError, TypeError):
        answer = {"error": "Bad request"}
    else:
        try:
            if req["op"] in ("list", "find"):
                answer = {"ok": True, **op(req)}
            else:
                with one_at_a_time():
                    answer = {"ok": True, **op(req)}
        except StorageError as e:
            answer = {"error": str(e)}
        except Exception as e:  # noqa: BLE001 - the console needs an answer, and the journal the details
            print(f"{req['op']} failed: {type(e).__name__}: {e}", flush=True)
            answer = {"error": "Something went wrong. On the server, see: journalctl -u 'vmbackup-storage*'"}
        if "error" in answer:
            print(f"{req['op']}: {answer['error']}", flush=True)
    with contextlib.suppress(OSError):
        s.sendall(json.dumps(answer).encode() + b"\n")


def keep() -> int:
    """Mount whatever should be mounted and is not: after a restart, or when a NAS is back."""
    bad = 0
    for f in sorted(ETC.glob("*.json")):
        if NAME.fullmatch(f.stem):
            was = mounted(BASE / f.stem)
            with one_at_a_time():
                try:
                    op_again({"name": f.stem})
                    if not was:
                        print(f"{f.stem} is connected", flush=True)
                except StorageError as e:
                    bad += 1
                    if not was:  # one that is connected carries on by itself when its NAS is back
                        print(f"{f.stem}: {e}", flush=True)
    return bad


def main(a: list[str]) -> int:
    if len(a) == 4 and a[0] == "child":
        where, folder = Path(a[2]), a[3]
        if a[1] == "try":
            print(json.dumps(try_folder(where, folder)))
        elif a[1] == "look":
            print(json.dumps(look(where, folder)))
        elif a[1] == "give":
            print(json.dumps(give_folder(where, folder)))
        elif a[1] == "drop":
            with contextlib.suppress(OSError):
                (where / folder).rmdir()  # works only on an empty folder
            print("{}")
        return 0
    if os.geteuid():
        print("Run this as root", file=sys.stderr)
        return 1
    os.umask(0o022)
    ETC.mkdir(mode=0o700, parents=True, exist_ok=True)
    RUN.mkdir(mode=0o711, exist_ok=True)  # the backup service must reach a share that is being tried out
    BASE.mkdir(mode=0o755, parents=True, exist_ok=True)
    if a == ["socket"]:
        serve_socket()
    elif a == ["keep"]:
        for d in RUN.glob("test-*"):  # left by a test that was cut short
            if mounted(d) or time.time() - d.stat().st_mtime > 900:
                with one_at_a_time():
                    unmount(d)
        keep()
    else:
        print("Usage: storage.py socket | keep")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
