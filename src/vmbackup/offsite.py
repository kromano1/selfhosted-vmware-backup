"""Keep an automatic copy of a repository on another NAS.

The copy is made with rsync: over a private link to another place, over SSH, or to a mounted share. Files are already encrypted, so
the far side never needs the passphrase. The result is an ordinary repository that any server, or
the ``vmbackup recover`` command, can open.

Data files are sent by several connections at once, because one alone cannot fill a long line. Each carries a small
batch at a time, so that a copy can stop at the end of its hours and go on the next day.

Order matters. New data goes first and restore points last, so an interrupted copy never lists a
restore point it cannot restore. What disappears here stays there for the number of days that backups
are kept on that side, so it holds more history, and whoever empties this repository does not empty that one.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from . import goals, link, naspower, storage
from .policy import next_run
from .repository import RepositoryError

MARKER = ".vmbackup-offsite"
GONE = ".deleted"
TRIAL = ".trial"
LISTED = re.compile(r"^-\S+\s+([\d,.]+) (\d{4}/\d\d/\d\d) \d\d:\d\d:\d\d (.+)$")
PATH = re.compile(r"^/[A-Za-z0-9._/@+-]{1,300}$")
HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$", re.I)
PROGRESS = re.compile(r"^\s*([\d,]+)B?\s+\d+%")  # rsync 3.5 writes a B after the number


class OffsiteError(Exception):
    pass


class LinkDown(OffsiteError):
    """The connection failed, as it now and then does over the internet. Worth trying again."""


class Paused(Exception):
    """The hours in which this copy may run are over. It is no failure: the rest follows when they start again."""


STREAMS = 4
MOST = 8  # files at a time, where a trial showed that it is faster
_fresh: dict[str, tuple[float, dict]] = {}
PACE = 60  # seconds of work in one batch, so that a pause or a new speed limit need not wait long
# Minutes to wait before each new try. It starts over whenever some data got through.
WAITS = (1, 2, 5, 10, 15, 30)


def _tool(name: str) -> str:
    p = shutil.which(name, path="/usr/bin:/bin:/usr/sbin:/sbin")
    if not p:
        raise OffsiteError(f"{name} is not installed on the backup server")
    return p


def _dir(engine) -> Path:
    d = engine.state / "offsite"
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def public_key(engine) -> str:
    """This server's own SSH key for offsite copies, created on first use."""
    key = _dir(engine) / "id_ed25519"
    if not key.exists():
        subprocess.run([_tool("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-C", "vmbackup-offsite", "-f", str(key)], check=True)
    return key.with_suffix(".pub").read_text().strip()


def scan_host_key(host: str, port: int) -> dict:
    """Read a NAS's SSH host key for a person to compare. Nothing is trusted yet."""
    if not HOST.match(host):
        raise OffsiteError("That is not a valid address")
    r = subprocess.run([_tool("ssh-keyscan"), "-T", "10", "-p", str(port), "-t", "ed25519,ecdsa,rsa", host],
                       capture_output=True, text=True, timeout=60)  # fmt: skip
    keys = [ln.split(None, 2) for ln in r.stdout.splitlines() if ln and ln[0] != "#"]
    keys = [k for k in keys if len(k) == 3]
    if not keys:
        raise OffsiteError(f"{host} did not answer on port {port}. Is SSH turned on there?")
    best = min(keys, key=lambda k: ["ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa"].index(k[1]) if k[1] in
               ("ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa") else 9)  # fmt: skip
    digest = hashlib.sha256(base64.b64decode(best[2])).digest()
    return {"host_key": f"{best[1]} {best[2].split()[0]}", "fingerprint": "SHA256:" + base64.b64encode(digest).decode().rstrip("=")}


def check_config(cfg: dict) -> None:
    if cfg["kind"] == "share":
        return  # the storage service checked it
    if not PATH.match(cfg["path"]) or ".." in cfg["path"].split("/") or cfg["path"].count("/") < 2:
        raise OffsiteError("Enter a full folder path, such as /mnt/tank/backup-store-offsite")
    if cfg["kind"] == "ssh":
        if not HOST.match(cfg["host"]) or not USER.match(cfg["user"]):
            raise OffsiteError("Enter the NAS address and an SSH user name")
        if not re.fullmatch(r"[a-z0-9@.-]+ [A-Za-z0-9+/=]+", cfg["host_key"]):
            raise OffsiteError("Read and confirm the NAS's SSH key first")


def _end(p: subprocess.Popen) -> None:
    """Stop rsync with all its helpers. What is half sent is kept there, and only one of them may write to it at a time."""
    for sig, seconds in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            p.poll()
            try:
                os.killpg(p.pid, sig if until - time.monotonic() > seconds - 0.05 else 0)
            except (ProcessLookupError, PermissionError):
                p.wait()
                return
            time.sleep(0.1)


class Target:
    """Runs rsync against one destination, with a fixed argument list and never a shell."""

    def __init__(self, engine, repo_id: str, cfg: dict):
        check_config(cfg)
        self.cfg = cfg
        # No --protect-args: rrsync refuses it, and PATH already limits what a path can contain.
        self.base = [_tool("rsync"), "--timeout=120", "--no-human-readable"]
        self.env = None
        root = cfg["path"].rstrip("/")
        if cfg["kind"] == "link":
            try:
                r = link.ask("show", name=link.name(cfg.get("slot", cfg["repo"])))["receiver"]
            except link.LinkError as e:
                raise OffsiteError(str(e)) from None
            self.base.append("--contimeout=20")
            self.env = {**os.environ, "RSYNC_PASSWORD": r["password"]}
            root = f"rsync://backup@{r['theirs']}/store"
        if cfg["kind"] == "ssh":
            d = _dir(engine)
            public_key(engine)
            known = d / f"known_hosts-{_mark(repo_id, cfg)}"
            name = cfg["host"] if cfg["port"] == 22 else f"[{cfg['host']}]:{cfg['port']}"
            known.write_text(f"{name} {cfg['host_key']}\n")
            conf = d / f"config-{_mark(repo_id, cfg)}"
            conf.write_text(f'ProxyCommand "{sys.executable}" -I "{Path(__file__).with_name("dial.py")}" %h %p\nProxyUseFdpass yes\n')
            # AES-GCM is the quickest cipher on any CPU of the last decade.
            ssh = [_tool("ssh"), "-p", str(cfg["port"]), "-i", str(d / "id_ed25519"), "-o", "BatchMode=yes",
                   "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known}",
                   "-o", "GlobalKnownHostsFile=/dev/null", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
                   "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
                   "-o", "Ciphers=^aes128-gcm@openssh.com,aes256-gcm@openssh.com", "-F", str(conf)]  # fmt: skip
            if any(" " in a for a in ssh if a.startswith("/")):
                raise OffsiteError("The server's state folder cannot contain spaces")
            self.base += ["-e", " ".join(ssh)]
            root = f"{cfg['user']}@{cfg['host']}:{root}"
        if cfg["kind"] in ("link", "ssh") and any(r.id == repo_id and r.plain for r in list(engine._repos.values())):
            self.base.append("--compress")  # the files are stored as they are, and the line is the slow part
        self.hold = None  # the run, if somebody can pause it
        self.pace = None  # tells the speed limit of this moment, in Mbit/s
        self.root = root
        self.dest = f"{root}/{repo_id}"

    def run(self, args: list[str], src: str, dst: str | None, tick=None, check=None, given: str = "", share=None) -> str:
        """With "share", this is one of so many connections that together keep to the speed limit, also when either changes."""
        with tempfile.TemporaryFile("w+") as err, tempfile.TemporaryFile("w+") as names:
            names.write(given)
            names.seek(0)
            while True:
                most = self._mine(share)
                slow = [f"--bwlimit={most}K"] if most else []
                cmd = [*self.base, *args, *slow, src] + ([dst] if dst else [])
                p = subprocess.Popen(cmd, stdin=names, stdout=subprocess.PIPE, stderr=err, env=self.env, start_new_session=True)
                try:
                    out = self._follow(p, tick, check, (lambda most=most: self._mine(share) != most) if share else None)
                except BaseException:
                    _end(p)
                    raise
                if out is not None:
                    break
                # Paused, or another speed limit. A connection that is only held would be dropped, so it starts anew and
                # goes on from what is there.
                _end(p)
                check()  # comes back when the pause is over
                for f in (names, err):
                    f.seek(0)
                err.truncate()
            err.seek(0)
            text = err.read().strip()
        if p.returncode not in (0, 24):  # 24: a file vanished while copying, which clean-up can cause
            dropped = p.returncode in (10, 12, 30, 35, 255) and "Permission denied (" not in text and "key verification failed" not in text
            raise (LinkDown if dropped else OffsiteError)(self.explain(p.returncode, text))
        return "\n".join(out)

    def _mine(self, share) -> int:
        """The part of the speed limit for one connection, in KB a second. 0 is none."""
        most = self.pace() if share and self.pace else 0
        return max(1, most * 1000 // 8 // share()) if most else 0

    def _follow(self, p, tick, check, stale=None) -> list[str] | None:
        """Read what rsync says until it ends. It can be silent for hours, so look every second if it has to stop.

        None: it is paused, or has to go on at another speed."""
        out: list[str] = []
        rest, fd, ear = b"", p.stdout.fileno(), select.poll()
        ear.register(fd, select.POLLIN)
        with p.stdout:
            while True:
                if check and ((self.hold and self.hold.until) or (stale and stale())):
                    return None
                if check:
                    check()
                if not ear.poll(1000):
                    continue
                data = os.read(fd, 1 << 16)
                *lines, rest = re.split(rb"[\r\n]", rest + data)
                for ln in (x.decode(errors="replace") for x in ([*lines, rest] if not data else lines) if x):
                    m = PROGRESS.match(ln) if tick else None
                    if m:
                        tick(int(m[1].replace(",", "")))
                    elif len(out) < 2_000_000:
                        out.append(ln)
                if not data:
                    p.wait()
                    return out

    def explain(self, code: int, text: str) -> str:
        lines = text.splitlines()
        last = next((ln for ln in lines if ln.startswith("rsync: ")), lines[-1] if lines else f"rsync ended with code {code}")
        if "Host key verification failed" in text:
            return "The NAS's SSH key has changed. If you did not change it, someone may be intercepting the connection."
        if "Permission denied (" in text:
            return "The NAS refused this server's SSH key. Add the public key to that user on the NAS."
        if "@ERROR" in text or code == 5:
            return f"The other NAS refused the connection. Paste its text again. ({last[:200]})"
        if code in (10, 12, 30, 35, 255):
            return f"The connection to the NAS failed or dropped. The next run carries on from here. ({last[:200]})"
        if "No space left" in text:
            return "The offsite NAS is full"
        return f"Offsite copy failed: {last[:300]}"


def slot(rid: int, n: int) -> str:
    """The name under which a copy is kept: "3" for the first of repository 3, as before there could be more, and "3x2" for the second."""
    return str(rid) if n == 1 else f"{rid}x{n}"


def slots(db, rid: int) -> list[str]:
    """The copies of a repository, those that are turned off included."""
    have = [r["k"].split(":", 1)[1] for r in db.q("SELECT k FROM settings WHERE k=? OR k LIKE ?", f"offsite:{rid}", f"offsite:{rid}x%")]
    return sorted(have, key=number)


def copies(db) -> list[tuple[dict, str, dict]]:
    """Every copy that is on: its repository, with a name that also says where the copy is if there are several, slot and settings."""
    out = []
    for r in db.q("SELECT id,name FROM repos ORDER BY name"):
        on = [(at, cfg) for at in slots(db, r["id"]) if (cfg := db.setting(f"offsite:{at}") or {}).get("enabled")]
        out += [({**r, "name": f"{r['name']} on {machine(cfg)}" if len(on) > 1 else r["name"]}, at, cfg) for at, cfg in on]
    return out


def number(at: str) -> int:
    return int(at.partition("x")[2] or 1)


def _repo_of(at: str) -> int:
    return int(str(at).split("x")[0])


def _mark(repo_id: str, cfg: dict) -> str:
    """What tells the notes about this copy from those about another copy of the same repository."""
    n = number(str(cfg.get("slot", "")))
    return repo_id if n == 1 else f"{repo_id}-{n}"


def place(cfg: dict) -> str:
    """Where a copy goes, for people to read."""
    if cfg["kind"] == "share":
        s = cfg.get("share") or {}
        host, folder = s.get("host"), f"{s.get('share')}/{s.get('folder')}"
        return f"//{host}/{folder}" if s.get("kind") == "smb" else f"{host}:{folder}"
    if cfg["kind"] == "ssh":
        return f"{cfg['host']}:{cfg['path']}"
    if cfg["kind"] == "link":
        return f"{cfg['path']} on the NAS at {cfg['host']}" if cfg.get("side") == "there" else f"{cfg['path']} on the other NAS"
    return cfg["path"]


def machine(cfg: dict) -> str:
    """The same in one word or two, for the title of a run."""
    host = (cfg.get("share") or {}).get("host") if cfg["kind"] == "share" else cfg.get("host") if cfg["kind"] == "ssh" else ""
    return host or (cfg["path"] if cfg["kind"] == "folder" else "the other NAS")


def narrowed(cfg: dict) -> bool:
    return cfg.get("vms", "all") != "all" or cfg.get("every", "all") != "all"


def picks(cfg: dict, vm_key: str) -> bool:
    """Whether the backups of this VM are to be copied."""
    how = cfg.get("vms", "all")
    return how == "all" or (vm_key in cfg.get("vm_keys", [])) == (how == "only")


def _choose(cfg: dict, here: list[dict], there: dict[str, tuple[date, int]]) -> list[dict]:
    """The restore points that belong on the other side. What is there already stays complete, whatever is chosen now."""

    def of(d: date) -> tuple:
        return {"day": (d,), "week": tuple(d.isocalendar())[:2], "month": (d.year, d.month)}[cfg["every"]]

    every, out = cfg.get("every", "all"), []
    have = set() if every == "all" else {(n.split("/", 1)[0], of(d)) for n, (d, _) in there.items()}
    for p in sorted(here, key=lambda p: p["created"]):
        if _name(p) not in there:
            if not picks(cfg, p["vm_key"]):
                continue
            if every != "all":
                slot = (p["vm_key"], of(date.fromtimestamp(p["created"])))
                if slot in have:
                    continue
                have.add(slot)
        out.append(p)
    return out


def _name(p: dict) -> str:
    return f"{p['vm_key']}/{p['id']}.vmbp"


def _known(engine, cfg: dict) -> dict[str, dict]:
    """The restore points of this repository that can be read, by the names of their files."""
    return {_name(p): p for p in engine.points(cfg["repo"]) if p["kind"] != "damaged"}


def prepare(engine, repo, cfg: dict) -> None:
    """Prove that the destination works, and leave a marker there."""
    if cfg["kind"] in ("folder", "share"):
        p = Path(cfg["path"])
        if not p.is_dir():
            raise OffsiteError(f"{p} does not exist on this server. Mount the offsite share first.")
        if p.stat().st_dev == Path("/").stat().st_dev and not cfg.get("allow_local"):
            raise OffsiteError(f"{p} is on this server's own disk, not on a mounted share")
        if p.resolve().is_relative_to(repo.path.resolve()) or repo.path.resolve().is_relative_to(p.resolve()):
            raise OffsiteError("The offsite folder and the repository must be separate")
    t = Target(engine, repo.id, cfg)
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / repo.id).mkdir()
        (Path(d) / repo.id / MARKER).write_text("This folder is a copy made by Selfhosted VMware Backup.\n")
        t.run(["-r"], f"{d}/", f"{t.root}/")


class Count:
    """Adds up what several connections report, each of which counts its own bytes from nothing."""

    def __init__(self, run):
        self.run, self.total, self.lock = run, 0, threading.Lock()

    def stream(self):
        seen = [0]

        def tick(n: int) -> None:
            if n < seen[0]:
                seen[0] = 0  # started anew after a pause, with what is left
            new = max(0, n - seen[0])
            seen[0] = n
            with self.lock:
                self.total += new
            left = self.run.stats["total"] - self.run.stats["done"]
            self.run.bump(done=min(new, max(0, left)))  # part of a file can be counted twice after a pause

        return tick


def _here(folder: Path) -> dict[str, os.stat_result]:
    return {str(f.relative_to(folder)): f.stat() for f in folder.rglob("*")
            if f.is_file() and not (f.name[0] == "." and f.name.endswith(".tmp"))}  # fmt: skip


def _streams(run, sizes: dict[str, int], sent: Count, send, hours=None, at_once: int = STREAMS,
             busy: list[int] | None = None) -> None:  # fmt: skip
    """Send files over several connections at once, in batches that take about a minute."""
    left, lock, stop = deque(sizes.items()), threading.Lock(), threading.Event()
    busy = [0] if busy is None else busy  # how many connections still have work
    busy[0], rest = min(at_once, len(sizes)), [sum(sizes.values())]

    def batch(rate: float) -> list[str]:
        out: list[str] = []
        with lock:
            # Never more than a fair part of what is left, so that all of them finish at about the same time.
            room = min(max(rate * PACE, 4 * 64e6), max(rest[0] / at_once, 16e6))
            while left and (not out or (room >= left[0][1] and len(out) < 512)):
                name, size = left.popleft()
                room -= size
                rest[0] -= size
                out.append(name)
        return out

    def check() -> None:
        run.check()
        if hours and not hours():  # to the minute, because the NAS may be about to switch off. What is half sent is kept
            raise Paused
        if stop.is_set():
            raise LinkDown("Another connection failed")

    def work() -> None:
        rate = 0.0
        try:
            while not stop.is_set() and (names := batch(rate)):
                if hours and not hours():
                    raise Paused
                t0 = time.monotonic()
                send("\n".join(names), sent.stream(), check)
                rate = sum(sizes[n] for n in names) / max(0.1, time.monotonic() - t0)
        except BaseException:
            stop.set()  # the others stop as well, and what failed first is what gets reported
            raise
        finally:
            with lock:
                busy[0] -= 1

    with ThreadPoolExecutor(at_once, thread_name_prefix="stream") as pool:
        jobs = [pool.submit(work) for _ in range(min(at_once, len(sizes)))]
    failed = [e for j in jobs if (e := j.exception())]
    if failed:
        raise next((e for e in failed if str(e) != "Another connection failed"), failed[0])


def _space(t: Target, cfg: dict) -> list[int] | None:
    """Free and total bytes on the other side, where there is a way to ask."""
    try:
        if cfg["kind"] in ("folder", "share"):
            u = shutil.disk_usage(cfg["path"])
            return [u.free, u.total]
        if cfg["kind"] == "link":
            with tempfile.TemporaryDirectory() as d:
                t.run([], t.root.removesuffix("store") + "about/space", f"{d}/space")
                total, free = (int(x) * 1024 for x in (Path(d) / "space").read_text().split()[:2])
                return [free, total]
    except (OSError, ValueError, OffsiteError):
        pass
    return None


def _settings(engine, cfg: dict) -> dict:
    """The settings of this copy as they are now. Hours and speed can be changed while it runs."""
    key = f"offsite:{cfg.get('slot', cfg['repo'])}"
    until, now = _fresh.get(key, (0.0, cfg))
    if time.monotonic() >= until:
        now = {**(engine.db.setting(key) or cfg), "second": engine.line.second()}
        _fresh[key] = (time.monotonic() + 1, now)
    return now


def forget(at: int | str) -> None:
    """The settings were changed: what is running reads them again now."""
    _fresh.pop(f"offsite:{at}", None)


def mirror(engine, run, repo, cfg: dict, hours=None) -> dict:
    """Bring the other side up to date. Returns the free and total space there, if it is known, and what it then holds."""
    t = Target(engine, repo.id, cfg)
    t.hold = run
    # A missing marker means the share is not mounted. Copying anyway would fill the local disk.
    try:
        t.run(["--list-only"], f"{t.dest}/{MARKER}", None, check=run.check)
    except LinkDown:
        raise
    except OffsiteError as e:
        raise OffsiteError(f"The offsite folder is not ready: {e}") from e
    if not (repo.path / "vmbackup-repo.json").exists():
        raise OffsiteError("The repository itself is not available")

    at_once, busy = cfg.get("at_once", STREAMS), [0]

    def pace() -> int:
        """Asked every second, because it can differ by the time of day, and somebody can change it while this runs."""
        now = rules(_settings(engine, cfg), time.time())
        if any(run.stats.get(k) != v for k, v in now.items()):
            with run._m:
                run.stats.update(now)
        return now["limit"]

    t.pace = pace
    copy = ["-t", "--omit-dir-times", "--partial-dir=.partial", "--info=progress2,name0", "--chmod=D700,F600"]
    deep = f"offsite_repair:{_mark(repo.id, cfg)}"
    space = _space(t, cfg)
    began, sent = time.monotonic(), Count(run)
    with repo.lock.shared():  # clean-up here cannot remove packs while they are being copied
        run.now("Comparing both sides to see what is new")
        # Read before the data files are: a backup that finishes meanwhile then waits for the next copy, with all its data.
        lists = {part: _here(repo.path / part) for part in ("points", "settings")}
        far = _listing(t, ("packs", "points"), run)
        known = _known(engine, cfg)
        if narrowed(cfg):
            run.now("Finding out which data the chosen backups need")
            repo.refresh_index()
            chosen = _choose(cfg, [known[n] for n in lists["points"] if n in known], far["points"])
            need, bad = repo.packs_of((repo.load_point(p["vm_key"], p["id"]) for p in chosen), run.check)
            for p in bad:
                run.log(f"{p['vm_name']}: the backup of {_at(p['created'])} is damaged here, so it was not copied", "warning")
            lists["points"] = {_name(p): lists["points"][_name(p)] for p in chosen}
            for p in bad:
                lists["points"].pop(_name(p), None)
        packs, there = _here(repo.path / "packs"), far["packs"]
        if narrowed(cfg):
            packs = {n: f for n, f in packs.items() if n in need}
        new = [n for n, f in packs.items() if n not in there or there[n][1] != f.st_size]
        total = sum(packs[n].st_size for n in new)
        if space and total > space[0]:
            raise OffsiteError(f"The other NAS has {space[0] / 1e9:.0f} GB free, and {total / 1e9:.0f} GB is to be copied")
        new_points = [known[n] for n in lists["points"] if n not in far["points"] and n in known]
        fresh = sorted(new_points, key=lambda p: (p["vm_name"], p["created"]))
        names = sorted({p["vm_name"] for p in fresh})
        what = f"{_many(len(fresh), 'new backup')} of {_some(names)}" if fresh else "No new backups"
        source = engine.db.one("SELECT name FROM repos WHERE id=?", cfg["repo"])["name"]
        with run._m:
            run.stats["route"] = {"from": source, "to": place(cfg), "what": what}
        run.log(f"{what}, {total / 1e6:.1f} MB, to {place(cfg)}")
        for p in fresh:
            run.detail(f"{p['vm_name']}: the backup of {_at(p['created'])} is new there")
        run.bump(total=max(1, total))
        t.run(copy, f"{repo.path}/vmbackup-repo.json", f"{t.dest}/", None, run.check)
        # All folders first, or the connections below get in each other's way while each makes the same ones.
        t.run(["-r", "--exclude=.partial", "--include=*/", "--exclude=*", "--chmod=D700"], f"{repo.path}/", f"{t.dest}/", None, run.check)
        if engine.db.setting(deep):  # a check found damage, which size alone does not reveal
            run.now("Comparing every file, because the last check found damage")
            t.run([*copy, "--checksum", "--files-from=-"], f"{repo.path}/packs/", f"{t.dest}/packs/",
                  sent.stream(), run.check, "\n".join(packs), lambda: 1)  # fmt: skip
        else:
            run.now(f"Copying the data of {_many(len(fresh), 'new backup')} to {machine(cfg)}" if fresh else "Copying backup data")
            sizes = {n: packs[n].st_size for n in sorted(new, key=lambda n: packs[n].st_mtime)}
            _streams(run, sizes, sent, lambda names, tick, check: t.run(
                [*copy, "--files-from=-"], f"{repo.path}/packs/", f"{t.dest}/packs/", tick, check, names,
                lambda: max(1, busy[0])), hours, at_once, busy)  # fmt: skip
        for part, words in (("settings", "the server's settings"), ("points", "the list of restore points")):
            if lists[part]:
                run.now(f"Copying {words}")
                t.run([*copy, "--files-from=-"], f"{repo.path}/{part}/", f"{t.dest}/{part}/", None, run.check, "\n".join(lists[part]))
        engine.db.set_setting(deep, False)
        run.now("Removing what has been kept there long enough")
        keep, hold = goals.remote_days(engine.db, cfg)
        extra, removed, holds = _expire(engine, t, repo, keep, hold, run)
    purged = _purge(t, int(cfg.get("keep_deleted_days", 30)), run)  # set aside by version 1.3 and older
    took = max(0.1, time.monotonic() - began)
    fast = f" at {sent.total / 1e6 / took:.0f} MB/s" if sent.total > 50e6 else ""
    run.log(f"Offsite copy finished: {sent.total / 1e6:.1f} MB sent{fast}, {removed + purged} expired files removed there, "
            f"{extra} kept there that are gone here")  # fmt: skip
    return {"space": _space(t, cfg), "holds": holds}


def _at(t: float) -> str:
    return f"{datetime.fromtimestamp(t):%d %b %Y %H:%M}"


def _many(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _some(names: list[str]) -> str:
    return ", ".join(names) if len(names) <= 5 else f"{', '.join(names[:4])} and {len(names) - 4} more VMs"


def _expire(engine, t: Target, repo, keep: int, hold: int, run) -> tuple[int, int, dict]:
    """Remove what is gone here and old enough there. Returns how many such files stay, how many were removed, and what is left.

    A restore point goes when it is old enough. The data files it needs are not known here any more, but each of them
    disappeared here after the restore point was made. So a data file that waits for the full time from its own
    disappearance always outlives every restore point that needs it.
    """
    key, today, stay, done = f"offsite_gone:{_mark(repo.id, t.cfg)}", date.today(), 0, 0
    before, after = engine.db.setting(key) or {}, {}
    listed = _listing(t, ("points", "packs", "settings"), run)
    if listed["packs"] and not any(f.is_file() for f in (repo.path / "packs").rglob("*")):
        run.log("There are no backups here any more, so nothing was removed from the offsite copy")
        return sum(map(len, listed.values())), 0, _holds(listed)
    for part, there in listed.items():
        here = _here(repo.path / part)
        due = []
        for name, (made, _) in there.items():
            if name in here:
                continue
            gone = date.fromisoformat(before.get(f"{part}/{name}", today.isoformat()))
            age, away = (today - made).days, (today - gone).days
            if (age >= keep and away >= hold) if part == "points" else away >= max(keep, hold):
                due.append(name)
            else:
                after[f"{part}/{name}"] = gone.isoformat()
        stay += len(there.keys() - here.keys()) - len(due)
        if due:
            done += _delete(t, repo.path / part, part, due, run)
            for name in due:
                del there[name]
    engine.db.set_setting(key, after)
    return stay, done, _holds(listed)


def _holds(listed: dict) -> dict:
    return {"vms": len({n.split("/", 1)[0] for n in listed["points"]}), "points": len(listed["points"]),
            "size": sum(size for _, size in listed["packs"].values())}  # fmt: skip


def _listing(t: Target, parts: tuple[str, ...], run) -> dict[str, dict[str, tuple[date, int]]]:
    """The files there, by part, with their dates and sizes. Asked for in one go: a part that was never copied is then no error."""
    only = [f"--include=/{p}/***" for p in parts]
    text = t.run(["-r", "--list-only", "--exclude=.partial", "--exclude=.*.tmp", *only, "--exclude=*"], f"{t.dest}/", None,
                 check=run and run.check)  # fmt: skip
    out: dict[str, dict[str, tuple[date, int]]] = {p: {} for p in parts}
    for ln in text.splitlines():
        if (m := LISTED.match(ln)) and "/" in m[3]:
            part, name = m[3].split("/", 1)
            out[part][name] = (date.fromisoformat(m[2].replace("/", "-")), int(re.sub(r"\D", "", m[1])))
    return out


def _delete(t: Target, here: Path, part: str, names: list[str], run) -> int:
    """Delete exactly these files there. Everything else is protected, whatever the difference between both sides."""
    with tempfile.NamedTemporaryFile("w", suffix=".rules") as f:
        for n in names:
            if not re.fullmatch(r"[A-Za-z0-9._/@+-]+", n):
                raise OffsiteError(f"Unexpected file name on the offsite NAS: {n[:80]!r}")
            f.write(f"R /{n}\n")
        f.write("P *\n")
        f.flush()
        out = t.run(["-r", "--delete", "--existing", "--ignore-existing", "--itemize-changes", f"--filter=merge {f.name}"],
                    f"{here}/", f"{t.dest}/{part}/", check=run.check)  # fmt: skip
    return sum(ln.startswith("*deleting") and not ln.rstrip().endswith("/") for ln in out.splitlines())


def _purge(t: Target, days: int, run) -> int:
    try:
        listing = t.run(["--list-only"], f"{t.dest}/{GONE}/", None)
    except OffsiteError:
        return 0  # nothing was ever set aside
    old = []
    for ln in listing.splitlines():
        name = ln.split()[-1] if ln.split() else ""
        with contextlib.suppress(ValueError):
            if date.fromisoformat(name) < date.today() - timedelta(days=days):
                old.append(name)
    with tempfile.TemporaryDirectory() as empty:
        for name in old:
            run.check()
            # Syncing an empty folder over it deletes it, with nothing but rsync needed on the NAS.
            t.run(["-r", "--delete", f"--include=/{name}/***", "--exclude=*"], f"{empty}/", f"{t.dest}/{GONE}/")
    return len(old)


def try_speed(run, repo, cfg: dict, engine) -> dict:
    """Send a few data files for a trial, and say which part is the slow one: this side, the line, or the other NAS."""
    t = Target(engine, repo.id, cfg)
    t.run(["--list-only"], f"{t.dest}/{MARKER}", None, check=run.check)
    copy = ["--ignore-times", "--whole-file", "--info=progress2,name0", "--files-from=-"]  # nothing is held back by a speed limit
    with repo.lock.shared():
        packs = sorted(((f.stat().st_size, n) for n, f in ((str(p.relative_to(repo.path / "packs")), p)
                        for p in (repo.path / "packs").rglob("*") if p.is_file() and p.name[0] != ".")), reverse=True)  # fmt: skip
        some = [n for _, n in packs[: 2 * MOST]]
        if len(some) < 2 * STREAMS or packs[len(some) - 1][0] < 16e6:
            raise OffsiteError("There is too little backup data for a trial yet. Try it after a backup of about a gigabyte.")
        sizes = {n: size for size, n in packs[: len(some)]}

        def read(f: Path) -> None:
            run.check()
            with open(f, "rb") as g:
                os.posix_fadvise(g.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)  # from the disk or the NAS, not from memory
                while b := g.read(1 << 22):
                    run.bump(done=len(b))

        def read_all(folder: Path) -> None:
            with ThreadPoolExecutor(STREAMS) as pool:
                list(pool.map(read, [folder / n for n in some]))

        def timed(what: str, names: list[str], work) -> float:
            total = sum(sizes[n] for n in names)
            run.phase(what, total)
            t0 = time.monotonic()
            work()
            rate = total / max(0.05, time.monotonic() - t0)
            run.log(f"{what}: {_pace(rate)}")
            return rate

        def send(names: list[str], at_once: int) -> None:
            _streams(run, {n: sizes[n] for n in names}, Count(run), lambda given, tick, check: t.run(
                copy, f"{repo.path}/packs/", f"{t.dest}/{TRIAL}/", tick, check, given), None, at_once)  # fmt: skip

        try:
            reads = timed("Reading backups here", some, lambda: read_all(repo.path / "packs"))
            alone = timed("Sending one file at a time", some[:2], lambda: send(some[:2], 1))
            tried = {n: timed(f"Sending {n} files at a time", some, lambda n=n: send(some, n))
                     for n in (STREAMS, MOST) if len(some) >= 2 * n}  # fmt: skip
            back = None
            if cfg["kind"] == "share":
                # The other NAS still has these in memory, so its disks play no part in this. What is left is the line.
                back = timed("Reading them back from the other NAS's memory", some, lambda: read_all(Path(t.dest) / TRIAL))
        finally:
            with contextlib.suppress(OffsiteError), tempfile.TemporaryDirectory() as empty:
                t.run(["-r", "--delete", f"--include=/{TRIAL}/***", "--exclude=*"], f"{empty}/", f"{t.dest}/")
    best = MOST if tried.get(MOST, 0) > 1.15 * tried[STREAMS] else STREAMS
    sends = tried[best]
    if best != STREAMS:
        run.log(f"From now on, {best} files are copied at a time, because that is faster here")
    why = _why(reads, alone, sends, back)
    run.log(why)
    return {"reads": reads, "alone": alone, "sends": sends, "back": back, "at_once": best, "at": time.time(), "why": why}


def _why(reads: float, alone: float, sends: float, back: float | None) -> str:
    """Which part sets the speed, and what helps."""
    if reads < 1.3 * sends:
        return "Reading the backups here is the slow part, so look at this server's connection to its NAS and at that NAS's disks."
    if back and back > 1.4 * sends:
        return (f"The other NAS is the slow part: the line carried {_pace(back)}, when its disks were not needed. It confirms each file "
                "only when that is safe on its disks. On TrueNAS, a fast SSD as a log device for that pool helps.")  # fmt: skip
    if back:
        return ("The line between the places is the slow part, or the VPN on it: reading from the other NAS's memory is no faster. "
                "Look at the processors of both firewalls while a copy runs.")  # fmt: skip
    if sends > 2 * alone:
        return ("Each connection by itself is slow, which points to the line between the places: packets that get lost, or are too large "
                "for a VPN. A copy makes up for some of that by sending several files at a time.")  # fmt: skip
    return "The line, a VPN's encryption, or the disks of the other NAS set this speed."


def _pace(rate: float) -> str:
    return f"{rate / 1e6:.0f} MB/s, which is {rate * 8 / 1e6:.0f} Mbit/s"


def compare(engine, run, repo, cfg: dict, hours=None) -> None:
    """Read every file on both sides and report any difference. Slow on purpose."""
    t = Target(engine, repo.id, cfg)
    t.hold = run
    run.now("Reading every file on both sides. This takes as long as a full copy.")

    def check() -> None:
        run.check()
        if naspower.copy_off(engine.db, cfg.get("slot", cfg["repo"]), cfg) or line_off(engine, _settings(engine, cfg)):
            raise Paused
        if hours and not hours():
            raise OffsiteError("The hours for copying ended before everything was compared. Allow more hours, or choose Compare both "
                               "sides when the NAS stays on for longer.")  # fmt: skip

    with repo.lock.shared():
        there, sent = _listing(t, ("packs", "points"), run), engine.db.setting(f"offsite_state:{cfg.get('slot', cfg['repo'])}") or {}
        here = {part: _here(repo.path / part) for part in there}
        both = [f"{part}/{n}" for part in there for n in there[part] if n in here[part]]
        # What was made since the last copy is not missing there: it has not been sent yet.
        gone = [] if narrowed(cfg) else [f"{part}/{n}" for part in there for n, f in here[part].items()
                                         if n not in there[part] and f.st_mtime < (sent.get("asof") or 0)]  # fmt: skip
        # A few gigabytes at a time, which shows how far it is, and a pause loses no more than that.
        size = {name: here[name.split("/", 1)[0]][name.split("/", 1)[1]].st_size for name in both}
        run.bump(total=sum(size.values()))
        out = ""
        while both:
            some = [both.pop()]
            while both and len(some) < 512 and sum(size[n] for n in some) < 4e9:
                some.append(both.pop())
            out += t.run(["--files-from=-", "--checksum", "--dry-run", "--itemize-changes"], f"{repo.path}/", f"{t.dest}/",
                         check=check, given="\n".join(some)) + "\n"  # fmt: skip
            run.bump(done=sum(size[n] for n in some))
    bad = [ln.split(None, 1)[1] for ln in out.splitlines() if ln.startswith("<f") or ln.startswith(">f")] + gone
    if bad:
        engine.db.set_setting(f"offsite_repair:{_mark(repo.id, cfg)}", True)
        raise OffsiteError(f"{len(bad)} files are missing or different on the offsite NAS, such as {bad[0].strip()}. "
                           "The next copy replaces them.")  # fmt: skip
    run.log("Every file on the offsite NAS matches")


# ---------------------------------------------------------------------- when to run


def start(engine, at: int | str, user: str, what: str = "copy", points: list[dict] | None = None) -> int:
    cfg = engine.db.setting(f"offsite:{at}")
    if not cfg or not cfg.get("enabled"):
        raise OffsiteError("The offsite copy is turned off")
    if cfg["kind"] == "link" and not cfg.get("linked"):
        raise OffsiteError("The other NAS has not made contact yet. Finish its setup first.")
    key = f"offsite_state:{at}"
    if running(engine, at):
        raise OffsiteError("The offsite copy is already running")
    rid = _repo_of(at)
    if what in ("copy", "check") and cfg.get("line", "any") != "any":
        engine.line.fresh()
        if line_off(engine, cfg):
            if what == "copy":
                engine.db.set_setting(f"offsite_next:{at}", time.time())
            raise OffsiteError(f"{other_line(engine)} {'The copy starts by itself then.' if what == 'copy' else ''} "
                               "To do it now anyway, press Override the limit.".replace("  ", " "))  # fmt: skip
    repo = engine.repo(rid)
    name = engine.db.one("SELECT name FROM repos WHERE id=?", rid)["name"]
    # Somebody who starts it by hand wants it now, whatever the hours are.
    cfg["at_once"] = ((engine.db.setting(key) or {}).get("speed") or {}).get("at_once", STREAMS)
    forget(at)
    timed = user == "scheduler" and cfg.get("from")

    def hours() -> bool:
        """Whether it may go on now. A person can start it at any hour, but not keep a NAS from switching off."""
        now = _settings(engine, cfg)
        if naspower.copy_off(engine.db, str(at), cfg) or line_off(engine, now):
            return False
        return not timed or allowed(now, time.time())

    def note(**kw) -> None:
        engine.db.set_setting(key, {**(engine.db.setting(key) or {}), **kw})

    def work(run) -> None:
        run.stats.update(on=rid, copy=number(str(at)), yields=what in ("copy", "check"))
        if what == "bring":
            _persist(run, lambda: bring(engine, run, rid, repo, cfg, points or []))
            return
        if cfg["kind"] == "share":
            with contextlib.suppress(storage.StorageError):  # connected by an older version, it may still be a slow connection
                storage.ask("again", name=cfg["mount"], fast=True)
        if what == "speed":
            note(speed=try_speed(run, repo, cfg, engine))
            return
        if what == "check":
            before = (engine.db.setting(key) or {}).get("checked")
            note(checked=time.time())
            try:
                _persist(run, lambda: compare(engine, run, repo, cfg, hours), hours)
            except Paused:
                note(checked=before)
                why = other_line(engine) if line_off(engine, _settings(engine, cfg)) else "The NAS is being switched off."
                run.log(f"{why} So this comparison stopped. It starts anew the next time.", "warning")
            return
        run.stats.update(rules(_settings(engine, cfg), time.time()))  # known before the first file goes out
        asof = time.time()  # what is backed up from now on waits for the next copy
        try:
            result = _persist(run, lambda: mirror(engine, run, repo, cfg, hours), hours)
        except Paused:
            left = max(0, run.stats.get("total", 0) - run.stats["done"])
            off = naspower.copy_off(engine.db, str(at), cfg)
            line = not off and line_off(engine, _settings(engine, cfg))
            nas = off or (not line and allowed(cfg, time.time()))  # allowed: it is back already
            note(waiting=left, nas=nas, other_line=line)
            if line:
                engine.db.set_setting(f"offsite_next:{at}", time.time())  # as soon as the main line is back
                run.log(f"{other_line(engine)} The copy stopped with {left / 1e9:.1f} GB to go. The rest follows then.", "warning")
                return
            if nas:
                engine.db.set_setting(f"offsite_next:{at}", time.time())  # as soon as the NAS is back
                run.log(f"The NAS is being switched off, with {left / 1e9:.1f} GB to go. The rest follows when it is back.")
                return
            then = opens(cfg, time.time())
            engine.db.set_setting(f"offsite_next:{at}", then)
            run.log(f"The hours for copying are over, with {left / 1e9:.1f} GB to go. "
                    f"The rest follows {datetime.fromtimestamp(then):%A at %H:%M}.")  # fmt: skip
            return
        except Exception:
            if run.cancel.is_set():
                _finished(engine, at, run)
            raise
        note(done=time.time(), asof=asof, waiting=0, **result)
        _finished(engine, at, run)

    far = machine(cfg)
    title = {"copy": f"Copy {name} to {far}", "check": f"Check the copy of {name} on {far}",
             "speed": f"Speed from {name} to {far}", "bring": f"Bring back backups to {name}"}[what]  # fmt: skip
    r = engine.start("offsite", title, user, work, stop="cancel" if what == "speed" else "pause")
    note(run=r)
    return r


def other_line(engine) -> str:
    x = engine.line.about()
    if x["steady"]:
        return f"The main internet line, {x['main']}, is back. Copies wait a little to see that it stays."
    if x["lost"]:
        return "This server cannot find out which internet line is in use, so copies wait for the main one."
    return f"The internet runs over another line now, {x['now']}. Copies wait until the main one, {x['main']}, is back."


def _minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


ALWAYS, ONCE = -1, -2  # how long an override lasts, if it is not until a certain time: until it is taken back, or one finished copy


def overridden(cfg: dict, now: float) -> bool:
    """Whether somebody chose that the speed limit does not count for now."""
    free = cfg.get("free") or 0
    return free < 0 or free > now


def _elsewhere(cfg: dict, now: float) -> bool:
    """Whether the internet runs over another line than the main one, and nobody said that this does not matter."""
    return bool(cfg.get("second") and not (cfg.get("free_line") and overridden(cfg, now)))


def line_off(engine, cfg: dict) -> bool:
    """Whether this copy has to wait until the main internet line is back."""
    return cfg.get("line") == "stop" and _elsewhere({**cfg, "second": engine.line.second()}, time.time())


def line_used(engine) -> int | None:
    """How often to look which line is in use, if any copy or an alert wants to know."""
    want = [at for r in engine.db.q("SELECT id FROM repos") for at in slots(engine.db, r["id"])
            if (c := engine.db.setting(f"offsite:{at}") or {}).get("enabled") and c.get("line", "any") != "any"]  # fmt: skip
    if not want and not engine.line.main().get("alert"):
        return None
    return engine.line.every(any(running(engine, at) for at in want))


def rules(cfg: dict, now: float) -> dict:
    """What a running copy shows about its limits: whether there are any, what holds now, and what would hold without the override."""
    some = cfg.get("mbit") or cfg.get("from") or cfg.get("line", "any") != "any"
    return {"rules": bool(some), "over": overridden(cfg, now), "limit": limit(cfg, now),
            "held": limit({**cfg, "free": 0}, now)}  # fmt: skip


def told(db, stats: dict, title: str, status: str) -> tuple[list, list, str]:
    """For an email about a copy: numbers, details, and one sentence if there is something special to say."""
    from .letter import when  # it needs report.py, which needs this module

    at = next((x for x in slots(db, stats.get("on") or 0) if number(x) == stats.get("copy", 1)), "")
    st, route = db.setting(f"offsite_state:{at}") or {}, stats.get("route") or {}
    tiles, facts, moved = [], [], stats.get("work", 0) + stats.get("done", 0)
    copying = title.startswith("Copy ")
    if copying and moved:
        tiles.append([_size(moved), "Copied"])
    if copying and st.get("space"):
        tiles.append([_size(st["space"][0]), "Free there"])
    facts += [[k, route[v]] for k, v in (("What", "what"), ("From", "from"), ("To", "to")) if route.get(v)]
    if copying and st.get("done"):
        facts.append(["Last complete copy", when(st["done"])])
    then = db.setting(f"offsite_next:{at}")
    if copying and then and then > time.time():
        facts.append(["Next copy", when(then)])
    if not copying or status not in ("success", "recovered"):
        return tiles, facts, ""
    if st.get("waiting"):
        return tiles, facts, f"The copy stopped with {_size(st['waiting'])} to go. The rest follows by itself."
    return tiles, facts, "Everything that belongs on the other NAS is there." if moved else "Nothing was new. The other NAS is up to date."


def _size(n: float) -> str:
    return f"{n / 1e12:.1f} TB" if n >= 1e12 else f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _finished(engine, at: int | str, run) -> None:
    """An override for one copy ends with it, however often a night or a lost connection came in between."""
    key = f"offsite:{at}"
    cfg = engine.db.setting(key) or {}
    if cfg.get("free") == ONCE:
        engine.db.set_setting(key, {**cfg, "free": 0})
        run.log("The speed limit counts again, because it was overridden for this copy only")


def allowed(cfg: dict, now: float) -> bool:
    """Whether a copy may run at this time of day. The hours may go past midnight."""
    return cfg.get("outside") == "slow" or _inside(cfg, now) or bool(cfg.get("free_past") and overridden(cfg, now))


def limit(cfg: dict, now: float) -> int:
    """The highest speed at this moment, in Mbit/s. 0 is none."""
    if cfg.get("line") == "slow" and _elsewhere(cfg, now):
        return min(limit({**cfg, "second": False}, now) or 1 << 30, int(cfg.get("line_mbit") or 10))
    most = int(cfg.get("mbit") or 0)
    if overridden(cfg, now):
        return int(cfg.get("free_mbit") or 0)
    if cfg.get("outside") != "slow" or _inside(cfg, now):
        return most
    return min(most or 1 << 30, int(cfg.get("slow_mbit") or 50))


def _inside(cfg: dict, now: float) -> bool:
    if not cfg.get("from") or cfg["from"] == cfg["until"]:
        return True
    t, a, b = datetime.fromtimestamp(now), _minutes(cfg["from"]), _minutes(cfg["until"])
    m = t.hour * 60 + t.minute
    return a <= m < b if a < b else m >= a or m < b


def opens(cfg: dict, now: float) -> float:
    """When the hours for copying start again."""
    return next_run({"type": "daily", "time": cfg["from"], "days": []}, now) or now


def there(engine, at: int | str, every: bool = True) -> list[dict]:
    """The restore points on the other side, or with "every" off, those that are only there any more."""
    cfg = engine.db.setting(f"offsite:{at}") or {}
    if not cfg.get("enabled") or (cfg["kind"] == "link" and not cfg.get("linked")):
        raise OffsiteError("There is no offsite copy to look in")
    rid = _repo_of(at)
    repo = engine.repo(rid)
    t = Target(engine, repo.id, cfg)
    here = _here(repo.path / "points")
    listed = _listing(t, ("points",), None)["points"]
    names, known = [n for n in listed if n not in here], _known(engine, {"repo": rid}) if every else {}
    out = [{"vm_key": p["vm_key"], "point": p["id"], "vm_name": p["vm_name"], "created": p["created"], "here": True,
            "size": sum(x.get("capacity") or 0 for x in p.get("disks", []))} for n, p in known.items() if n in listed]  # fmt: skip
    with tempfile.TemporaryDirectory(dir=_dir(engine)) as d:
        if names:
            t.run(["-t", "--files-from=-"], f"{t.dest}/points/", f"{d}/", given="\n".join(names))
        for f in Path(d).glob("*/*.vmbp"):
            try:
                p = repo.read_point(f.read_bytes(), f.parent.name, f.stem)
            except (RepositoryError, ValueError):
                continue
            size = sum(x.get("capacity", 0) for x in p.get("disks", []))
            out.append({"vm_key": f.parent.name, "point": f.stem, "vm_name": p["vm_name"], "created": p["created"], "size": size,
                        "here": False})  # fmt: skip
    return sorted(out, key=lambda p: p["created"], reverse=True)


def bring(engine, run, rid: int, repo, cfg: dict, points: list[dict]) -> None:
    """Fetch restore points that are only on the other side, with the data files they need.

    Which files those are is written only inside the files themselves. So fetch them in rounds, starting with the
    ones made just before the restore point, until nothing it needs is missing.
    """
    t = Target(engine, repo.id, cfg)
    t.hold = run
    got = Count(run)
    fetch = ["-t", "--partial-dir=.partial", "--info=progress2,name0", "--files-from=-"]
    with repo.lock.shared():
        run.now("Looking at what is there")
        there = _listing(t, ("points", "packs"), run)
        only = {n: v for n, v in there["packs"].items() if n not in _here(repo.path / "packs")}
        with tempfile.TemporaryDirectory(dir=_dir(engine)) as d:
            for p in points:
                name = f"{p['vm_key']}/{p['point']}.vmbp"
                if name not in there["points"]:
                    raise OffsiteError(f"The restore point {p['point']} is not on the other NAS any more")
                t.run(["-t", "--files-from=-"], f"{t.dest}/points/", f"{d}/", check=run.check, given=name)
                raw = (Path(d) / name).read_bytes()
                point = repo.read_point(raw, p["vm_key"], p["point"])
                label = f"{point['vm_name']} of {datetime.fromtimestamp(point['created']):%d %b %Y %H:%M}"
                made, n = date.fromtimestamp(point["created"]), 4 * STREAMS
                order = sorted(only, key=lambda k: (only[k][0] > made, abs((only[k][0] - made).days)))
                while not repo.complete(point):
                    if not order:
                        raise OffsiteError(f"Some data of {label} is on neither side, so it cannot come back")
                    now, order = order[:n], order[n:]
                    sizes = {k: only.pop(k)[1] for k in now}
                    run.bump(total=sum(sizes.values()))
                    run.now(f"Fetching {label}")
                    _streams(run, sizes, got, lambda names, tick, check: t.run(
                        fetch, f"{t.dest}/packs/", f"{repo.path}/packs/", tick, check, names))  # fmt: skip
                    repo.refresh_index()
                    n = min(n * 2, 512)
                kept = engine.db.setting("kept", {})
                kept[f"{rid}/{p['vm_key']}/{p['point']}"] = "Brought back from the offsite copy"
                engine.db.set_setting("kept", kept)  # first, or the job's rules could remove it again at once
                repo.add_point(raw, p["vm_key"], p["point"])
                run.log(f"{label} is back. It stays until you let it expire.")
    run.log(f"Fetched {got.total / 1e6:.1f} MB")


def _persist(run, copy, hours=None) -> None:
    """Try again after a dropped connection. What was sent already is kept on the other side, so each try goes on from there."""
    tries = 0
    while True:
        before = run.stats["done"] + run.stats.get("work", 0)
        try:
            return copy()
        except LinkDown as e:
            if run.stats["done"] + run.stats.get("work", 0) > before:
                tries = 0
            if tries == len(WAITS):
                raise
            wait = WAITS[tries]
            tries += 1
            run.log(f"{e} Trying again in {wait} min.", "warning")
            run.phase(f"The connection dropped. Trying again at {time.strftime('%H:%M', time.localtime(time.time() + wait * 60))}")
            until = time.monotonic() + wait * 60
            while (left := until - time.monotonic()) > 0:
                if run.cancel.wait(min(5, left)):
                    run.check()
                if hours and not hours():
                    raise Paused from None


def running(engine, at: int | str) -> bool:
    return (engine.db.setting(f"offsite_state:{at}") or {}).get("run") in engine.active


def after_job(engine, rid: int) -> None:
    """Copy as soon as a job has finished, if that is what was chosen, or when the hours for copying start."""
    for at in slots(engine.db, rid):
        cfg = engine.db.setting(f"offsite:{at}") or {}
        if not cfg.get("enabled") or cfg.get("when") != "after":
            continue
        if not allowed(cfg, time.time()):
            engine.db.set_setting(f"offsite_next:{at}", opens(cfg, time.time()))
            continue
        if line_off(engine, cfg):
            engine.db.set_setting(f"offsite_next:{at}", time.time())
            continue
        try:
            start(engine, at, "scheduler")
        except OffsiteError:  # such as one that is still running, which does not have the new backups
            engine.db.set_setting(f"offsite_next:{at}", time.time() + 300)


def tick(engine, now: float) -> None:
    for at in [at for r in engine.db.q("SELECT id FROM repos") for at in slots(engine.db, r["id"])]:
        cfg = engine.db.setting(f"offsite:{at}") or {}
        if not cfg.get("enabled"):
            continue
        if cfg["kind"] == "link" and not cfg.get("linked"):
            meet(engine, at, cfg)
            continue
        if naspower.copy_off(engine.db, at, cfg):
            continue  # what is due starts when the NAS is back
        if line_off(engine, cfg):
            continue  # or when the main internet line is back
        key = f"offsite_next:{at}"
        due = engine.db.setting(key)
        st = engine.db.setting(f"offsite_state:{at}") or {}
        if cfg.get("check_days") and st.get("done") and allowed(cfg, now) and not running(engine, at):
            if now - (st.get("checked") or st["done"]) > cfg["check_days"] * 86400:
                with contextlib.suppress(Exception):
                    start(engine, at, "scheduler", "check")
                continue
            if not st.get("checked"):  # the count starts at the first copy, not again at each one
                engine.db.set_setting(f"offsite_state:{at}", {**st, "checked": st["done"]})
        if due and due <= now and not allowed(cfg, now):
            engine.db.set_setting(key, opens(cfg, now))
        elif due and due <= now:
            engine.db.set_setting(key, first(cfg, now))
            try:
                start(engine, at, "scheduler")
            except Exception as e:  # noqa: BLE001 - the scheduler must carry on
                engine.db.set_setting(key, now + 300)  # the NAS may still be starting
                print(f"Offsite copy did not start: {e}", flush=True)


def meet(engine, at: str, cfg: dict) -> None:
    """Once the other NAS has made contact, prove that the folder there works, and start the first copy."""
    key = f"offsite_state:{at}"
    st = engine.db.setting(key) or {}
    if link.state(at, cfg)["state"] != "contact":
        return
    try:
        prepare(engine, engine.repo(_repo_of(at)), cfg)
    except Exception as e:  # noqa: BLE001 - tried again in a moment, and shown on the page meanwhile
        engine.db.set_setting(key, {**st, "why": str(e)[:300]})
        return
    if engine.db.setting(f"offsite:{at}") != cfg:
        return  # changed meanwhile
    engine.db.set_setting(key, {k: v for k, v in st.items() if k != "why"})
    engine.db.set_setting(f"offsite:{at}", {**cfg, "linked": True})
    engine.db.audit("scheduler", "-", "offsite NAS linked", engine.db.one("SELECT name FROM repos WHERE id=?", _repo_of(at))["name"])
    if cfg.get("when") != "manual":
        start(engine, at, "scheduler")


def first(cfg: dict, now: float) -> float | None:
    return next_run({"type": "daily", "time": cfg["time"], "days": cfg.get("days", [])}, now) if cfg["when"] == "daily" else None


def status(engine, at: int | str) -> dict:
    cfg = engine.db.setting(f"offsite:{at}") or {}
    st = engine.db.setting(f"offsite_state:{at}") or {}
    last = engine.db.one("SELECT id,status,error,started,ended FROM runs WHERE id=?", st["run"]) if st.get("run") else None
    linked = {"link": link.state(at, cfg, st.get("why", ""))} if cfg.get("enabled") and cfg["kind"] == "link" else {}
    known = {k: st.get(k) for k in ("done", "space", "checked", "holds", "waiting", "nas", "other_line", "speed")}
    to = {"to": place(cfg), "machine": machine(cfg)} if cfg.get("enabled") else {}
    if cfg.get("enabled") and cfg.get("line", "any") != "any":
        cfg = {**cfg, "second": engine.line.second()}
        if cfg["second"]:
            cfg["line_why"] = other_line(engine)
    now = rules(cfg, time.time()) if cfg.get("enabled") else {}
    return {**cfg, **now, "n": number(str(at)), **to, **linked, **known, "keep": goals.remote_days(engine.db, cfg)[0], "last": last,
            "next": engine.db.setting(f"offsite_next:{at}")}  # fmt: skip

