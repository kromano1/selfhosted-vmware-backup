"""Backup, restore, verification, retention and scheduling."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import threading
import time
import traceback
import zipfile
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pyVmomi import vim, vmodl

from . import (
    __version__,
    alerts,
    directory,
    goals,
    guestfs,
    instant,
    letter,
    naspower,
    offsite,
    report,
    reports,
    storage,
    update,
    vcenter_account,
    watch,
)
from .agents import AgentHub
from .db import Database
from .devices import BlockDevice, LinuxDevices
from .guestfs import GuestFS, GuestFSError, clean_path
from .line import Line
from .machine import Machine
from .policy import keep_points, named, next_run, takes
from .repository import (
    BLOCK_SIZE,
    HOLE,
    BlockMap,
    DiskReader,
    FileIndexWriter,
    IntegrityError,
    Repository,
    RepositoryBusy,
    RepositoryError,
    Session,
    copy_point,
)
from .vsphere import SNAPSHOT_PREFIX, Attached, Disk, VCenter, msg

ZERO = bytes(BLOCK_SIZE)


INCOMPLETE = " (incomplete restore)"
LOOK, AGAIN = 5, 15  # seconds to wait for a storage that does not answer, and until a job looks for it again
HOLD = 4 * 3600  # A paused backup goes on by itself after this: the snapshot of the VM it was reading grows all the while.
HOLDS = {"maintenance": 1800, "offsite": 12 * 3600}  # Backups wait for a clean-up, and nothing waits for a copy.


class EngineError(Exception):
    pass


class RepositoryAway(EngineError):
    """The storage of a repository is off, or not connected yet. It may well come back by itself."""


class Cancelled(Exception):
    pass


class Run:
    """One unit of visible work, with a log and live progress."""

    def __init__(self, db: Database, rid: int):
        self.db, self.id = db, rid
        self.cancel = threading.Event()
        self.repo: int | None = None  # the repository a backup wrote to
        self.waiting = False  # for a storage that is away
        self.stats: dict = {"read": 0, "stored": 0, "total": 0, "done": 0, "items": []}
        self._m = threading.Lock()
        self._saved = 0.0
        self.rate: float | None = None
        self.pending: dict[str, int] = {}  # per VM, the disks still to come, whose size is not in the total yet
        self._marks: deque[tuple[float, int]] = deque([(time.monotonic(), 0)])  # how far the work was, over the last minute
        self.longest = HOLD
        self.until = 0.0  # when a paused run goes on by itself, or 0 while it is not paused
        self._since = self._idle = 0.0
        self._go = threading.Event()

    def log(self, text: str, level: str = "info") -> None:
        self.db.x("INSERT INTO runlog VALUES(?,?,?,?)", self.id, time.time(), level, text[:2000])

    def detail(self, text: str) -> None:
        """A step that matters only to somebody who looks closely: how long something took, or why it was done that way."""
        self.log(text, "detail")

    def bump(self, **kw) -> None:
        with self._m:
            for k, v in kw.items():
                self.stats[k] = self.stats.get(k, 0) + v
            self._mark(time.monotonic())
            if time.monotonic() - self._saved < 1:
                return
            self._saved = time.monotonic()
        self.save()

    def now(self, text: str) -> None:
        """What is being done at this moment, for the progress display. The log is for what is worth keeping."""
        with self._m:
            self.stats["now"] = text[:200]

    def phase(self, text: str, total: int = 0, step: int = 0, of: int = 0) -> None:
        """Start a part of the work with its own total, so that the bar and the time left are about that part."""
        with self._m:
            self.stats.update(now=text[:200], work=self.stats.get("work", 0) + self.stats["done"], done=0, total=total, step=step, of=of)
            self._marks.clear()
            self._marks.append((time.monotonic(), 0))
        self.save()

    def at(self, done: int, rate: float | None = None) -> None:
        """For work that somebody else does, such as vCenter: how far it is, and the speed if that is measured elsewhere."""
        with self._m:
            self.stats["done"], self.rate = done, rate
            self._mark(time.monotonic())
        self.save()

    def _mark(self, now: float) -> None:
        if now - self._marks[-1][0] >= 1 or not self.stats["done"]:
            if not self.stats["done"]:
                self._marks.clear()  # the clock starts when data moves, not while a snapshot is made
            self._marks.append((now, self.stats["done"]))
        while len(self._marks) > 2 and now - self._marks[1][0] > 60:
            self._marks.popleft()

    def pace(self, now: float | None = None) -> dict:
        """Bytes per second over the last ten seconds, and the seconds left at the last minute's pace."""
        now = now or time.monotonic()
        with self._m:
            done, total, marks = self.stats["done"], self.stats["total"], list(self._marks)
        more = any(list(self.pending.values()))
        recent = next((m for m in marks if now - m[0] <= 10), marks[-1])
        if self.until or 0 < total <= 100 or now - marks[0][0] < 3 or not done:
            return {"speed": None, "left": None, "more": more}  # some work reports percent, and a first guess is a bad one
        speed = max(0, done - recent[1]) / max(1.0, now - recent[0])
        steady = max(0, done - marks[0][1]) / (now - marks[0][0])
        left = max(0, total - done) / steady if steady > 0 and total else None
        speed = speed if self.rate is None else self.rate
        return {"speed": round(speed), "left": round(left) if left is not None else None, "more": more}

    def save(self) -> None:
        with self._m:
            text = json.dumps(self.stats)
        self.db.x("UPDATE runs SET stats=? WHERE id=?", text, self.id)

    def percent(self) -> float | None:
        """How far a job is, counted in VMs: the size of those still to come is not known yet."""
        with self._m:
            n, items = self.stats.get("vms", 0), [dict(i) for i in self.stats["items"]]
        if n < 2:
            return None
        parts = (min(0.99, i.get("done", 0) / i["total"]) if i.get("total") else 0 for i in items if i["status"] == "running")
        return min(100.0, 100 * (sum(i["status"] != "running" for i in items) + sum(parts)) / n)

    def check(self) -> None:
        """Between two pieces of work: stop here if somebody cancelled the run, and wait here while it is paused."""
        while not self.cancel.is_set() and self.until:
            left = self.until - time.time()
            if left <= 0:
                self.resume("Continued by itself after the longest time that a pause lasts")
            else:
                self._go.wait(left)
        if self.cancel.is_set():
            raise Cancelled

    def pause(self, by: str) -> None:
        with self._m:
            if self.cancel.is_set():
                raise EngineError("This run is being cancelled")
            if not self.until:
                self._since = time.monotonic()
            self.until = time.time() + self.longest
            self._go.clear()
            self.stats["paused"] = {"by": by, "until": self.until}
        self.log(f"Paused by {by}. It continues by itself after {report.span(self.longest)}")
        self.save()

    def resume(self, why: str) -> None:
        with self._m:
            if not self.until:
                return
            self._idle += time.monotonic() - self._since
            self.until = 0.0
            self.stats.pop("paused", None)
            self.stats["idle"] = round(self._idle)
            self._marks.clear()  # the pause says nothing about the speed
            self._marks.append((time.monotonic(), self.stats["done"]))
            self._go.set()
        self.log(why)
        self.save()

    def stop(self, by: str) -> None:
        with self._m:
            if self.cancel.is_set():
                return
            self.stats["stopping"] = True
            self.cancel.set()
            self._go.set()
        self.log(f"Cancelled by {by}", "warning")

    def rest(self, seconds: float) -> None:
        """Time spent waiting for something else, which says nothing about how fast this run is."""
        with self._m:
            self._idle += seconds
            self.stats["idle"] = round(self._idle)
            self._marks.clear()
            self._marks.append((time.monotonic(), self.stats["done"]))

    def idle(self) -> float:
        """Seconds that this run was paused, which are not part of how long the work takes."""
        with self._m:
            return self._idle + (time.monotonic() - self._since if self.until else 0)


class Part:
    """One machine's share of a run, so that its own progress can be shown as well."""

    def __init__(self, run: Run, item: dict):
        self.run, self.item = run, item

    def __getattr__(self, k: str):
        return getattr(self.run, k)

    def bump(self, **kw) -> None:
        with self.run._m:
            for k, v in kw.items():
                self.item[k] = self.item.get(k, 0) + v
        self.run.bump(**kw)

    def now(self, text: str) -> None:
        with self.run._m:
            self.item["now"] = text
        self.run.now(f"{self.item['name']}: {text}")


class Pacer:
    """Holds all backups together to one speed limit, if there is one now."""

    def __init__(self, db: Database):
        self.db = db
        self._m = threading.Lock()
        self._next = self._read = 0.0
        self._rate = 0.0

    def rate(self, now: float) -> float:
        """Bytes per second, or 0 for no limit."""
        s = self.db.setting("speed", {})
        a, b, h = int(s.get("from", 0)), int(s.get("to", 0)), datetime.fromtimestamp(now).hour
        inside = a == b or (a <= h < b if a < b else h >= a or h < b)
        return float(s.get("mb", 0)) * 1e6 if inside else 0.0

    def wait(self, n: int, cancel: threading.Event) -> None:
        with self._m:
            t = time.monotonic()
            if t - self._read > 5:  # a change in Settings, or the hour, takes effect within seconds
                self._read, self._rate = t, self.rate(time.time())
            if not self._rate:
                self._next = 0.0
                return
            at = max(self._next, t)
            self._next = at + n / self._rate
        if at > t:
            cancel.wait(at - t)


class FilesView:
    """Lets a file-level restore point be browsed with the same calls as a disk image."""

    os = ""

    def __init__(self, repo: Repository, point: dict):
        self.repo = repo
        self.volumes = [{"id": "files", "fs": "file backup", "name": "Files", "label": "", "size": 0}]
        self.children: dict[str, dict[str, dict]] = {"/": {}}
        self.files: dict[str, dict] = {}
        self.used = time.monotonic()
        for e in repo.iter_files(point):
            p = clean_path(e["p"])
            self.files[p] = e
            while p != "/":
                parent, name = p.rsplit("/", 1)
                parent = parent or "/"
                kids = self.children.setdefault(parent, {})
                new = name not in kids
                kids[name] = {**e, "p": name} if p in self.files else {"p": name, "k": "d", "s": 0, "t": 0}
                if not new:
                    break
                p = parent

    def ls(self, volume: str, path: str) -> list[dict]:
        self.used = time.monotonic()
        kids = self.children.get(clean_path(path), {})
        rows = [{k: v for k, v in e.items() if k != "c"} for e in kids.values()]
        return sorted(rows, key=lambda e: (e["k"] != "d", e["p"].lower()))

    def walk(self, volume: str, path: str) -> Iterator[dict] | None:
        root = clean_path(path)
        if root != "/" and root not in self.files and root not in self.children:
            return None

        def rows():
            stack = [root]
            while stack:
                p = stack.pop()
                e = self.files.get(p, {"k": "d", "s": 0, "t": 0})
                if p != "/":
                    yield {k: v for k, v in e.items() if k != "c"} | {"p": p}
                stack += [p.rstrip("/") + "/" + n for n in self.children.get(p, {})]

        return rows()

    def download(self, volume: str, path: str, dest: Path) -> None:
        self.used = time.monotonic()
        e = self.files.get(clean_path(path))
        if not e or e["k"] != "f":
            raise GuestFSError("That is not a file")
        with open(dest, "wb") as f:
            for c in e.get("c", []):
                f.write(self.repo.get(bytes.fromhex(c)))

    def part(self, volume: str, path: str, dest: Path, limit: int, tail: bool = False) -> int:
        self.used = time.monotonic()
        e = self.files.get(clean_path(path))
        if not e or e["k"] != "f":
            raise GuestFSError("That is not a file")
        have = b""
        for c in reversed(e.get("c", [])) if tail else e.get("c", []):
            block = self.repo.get(bytes.fromhex(c))
            have = block + have if tail else have + block
            if len(have) >= limit:
                break
        dest.write_bytes(have[-limit:] if tail else have[:limit])
        return e["s"]

    def close(self) -> None:
        self.children.clear()
        self.files.clear()


class Engine:
    BROWSE_IDLE = 20 * 60

    def __init__(self, db: Database, state: Path, devices=None, vcenter_factory: Callable[..., VCenter] = VCenter):
        self.db = db
        alerts.migrate(db)
        alerts.new_look(db)
        self.state = state
        self.spool = state / "spool"
        self.spool.mkdir(parents=True, exist_ok=True, mode=0o700)
        for f in self.spool.iterdir():
            f.unlink(missing_ok=True)
        self.devices = devices or LinuxDevices()
        self.vcenter_factory = vcenter_factory
        self._vc: dict[int, VCenter] = {}
        self._repos: dict[int, Repository] = {}
        self._points: dict[int, dict[tuple[str, str], dict]] = {}
        self._m = threading.RLock()
        self._vm_locks: dict[str, threading.Lock] = {}
        self.active: dict[int, Run] = {}
        self._beat = 0.0
        self._left = 0.0
        self._look_m = threading.Lock()
        self._looks: dict[str, tuple] = {}
        self._mended: dict[int, float] = {}
        self._devs: dict[int, int] = {}
        self._opening: dict[int, threading.RLock] = {}
        self._listing: dict[int, threading.Lock] = {}
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="run")
        self.far = ThreadPoolExecutor(max_workers=3, thread_name_prefix="offsite")  # days, over a slow link, so never in the way
        self.browsers: dict[str, dict] = {}
        self.stop = threading.Event()
        self.machine = Machine(self, state)
        self.line = Line(db)
        self.pin = ""  # of the console's certificate, for programs that talk to it
        self.ports: tuple[int, ...] = (443,)  # what the console answers on, the main one first
        self.agents = AgentHub(self)
        self.pacer = Pacer(db)

    # ------------------------------------------------------------------ lookups

    def vcenter(self, vid: int) -> VCenter:
        with self._m:
            r = self.db.one("SELECT * FROM vcenters WHERE id=?", vid)
            if not r:
                raise EngineError("vCenter not found")
            vc, sealed = self._vc.get(vid, (None, None))
            if sealed != r["password"]:
                pw = self.db.unseal(r["password"], f"vcenter:{r['host']}")
                if vc:  # a new password. Whatever is going on keeps its session, and only the next sign-in uses it
                    vc.use_password(pw)
                else:
                    vc = self.vcenter_factory(r["host"], r["user"], pw, r["fingerprint"], r["port"])
                self._vc[vid] = vc, r["password"]
            return vc

    def forget_vcenter(self, vid: int) -> None:
        with self._m:
            vc = self._vc.pop(vid, (None,))[0]
        if vc:
            vc.close()

    def proxy(self, vid: int):
        r = self.db.one("SELECT proxy_uuid FROM vcenters WHERE id=?", vid)
        vm = self.vcenter(vid).find_vm_by_uuid(r["proxy_uuid"]) if r and r["proxy_uuid"] else None
        if not vm:
            raise EngineError("The backup server's own VM was not found in this vCenter. Check its UUID in Settings.")
        if vm.snapshot:
            raise EngineError("The backup server VM has a snapshot. Remove it: disks cannot be hot-added safely.")
        return vm

    def _look(self, path: str, fresh: bool = False) -> int | None:
        """The device that a repository is on now, or None if it is not there.

        A share whose NAS is off does not fail: whoever touches it hangs until the NAS is back. So another thread does
        it, and only one for each folder, however often somebody asks. It asks for the free space first, because Linux
        goes on answering questions about files from memory for a minute, but never that one.
        """
        with self._look_m:
            t, got, since = self._looks.get(path, (None, [], 0))
            if got and got[0] is not None and not fresh and time.monotonic() - got[1] < 2:
                return got[0]
            if not t or not t.is_alive():
                got = []

                def touch(out=got) -> None:
                    try:
                        os.statvfs(path)
                        dev = os.stat(f"{path}/vmbackup-repo.json").st_dev
                    except OSError:
                        dev = None
                    out[:] = [dev, time.monotonic()]

                t = threading.Thread(target=touch, daemon=True, name="look")
                since = time.monotonic()
                self._looks[path] = (t, got, since)
                t.start()
        t.join(max(0.05, since + LOOK - time.monotonic()))  # not again for one that has been silent for so long already
        if not got:
            raise RepositoryAway("does not answer. It is probably switched off")
        return got[0]

    def _reading(self, rid: int, path: str, fn: Callable[[], Any]) -> Any:
        """Do something with a repository for somebody who is waiting. It may take long, but only while the NAS answers."""
        done: Future = Future()

        def go() -> None:
            try:
                done.set_result(fn())
            except BaseException as e:  # noqa: BLE001 - whoever asked gets it
                done.set_exception(e)

        threading.Thread(target=go, daemon=True, name="reading").start()
        while not wait([done], LOOK).done:
            self._there(rid, path, fresh=True)
        return done.result()

    def usage(self, rid: int) -> dict:
        repo = self.repo(rid)
        return self._reading(rid, str(repo.path), repo.usage)

    def _mend(self, rid: int, share: dict) -> None:
        """Ask for the share to be connected afresh, at most once a minute and without waiting for it."""
        now = time.monotonic()
        with self._look_m:
            if now < self._mended.get(rid, 0) + 60:
                return
            self._mended[rid] = now

        def go() -> None:
            with contextlib.suppress(storage.StorageError):  # the next try, or the page of the repository, says why
                storage.ask("again", name=share["name"], folder=share["folder"])

        threading.Thread(target=go, daemon=True, name="mend").start()

    def _there(self, rid: int, path: str, fresh: bool = False) -> int:
        share = self.db.setting(f"share:{rid}")
        try:
            dev = self._look(path, fresh)
        except RepositoryAway as e:
            raise RepositoryAway(f"{share['host'] if share else f'The storage of {path}'} {e}") from None
        if dev is None:
            if share:
                self._mend(rid, share)
                raise RepositoryAway(f"The folder {share['folder']} on {share['host']} is not available. The NAS may still be starting")
            raise RepositoryAway(f"Repository folder {path} is not available. Is the share mounted?")
        return dev

    def wait_for_repo(self, run: Run, rid: int) -> Repository:
        """For a job: a NAS that is switched off at night may need some minutes more than the schedule allows."""
        began, said = time.monotonic(), False
        limit = 60 * int(self.db.setting("nas_wait", 120))
        while True:
            try:
                repo = self.repo(rid)
            except RepositoryAway as e:
                run.check()
                waited = time.monotonic() - began
                if waited >= limit:
                    raise EngineError(f"{e}. Waited {round(waited / 60)} min for it" if said else str(e)) from None
                if not said:
                    run.log(f"{e}. The job starts as soon as it is there, and gives up after {limit // 60} min", "warning")
                    run.now("Waiting for the storage to come back")
                    said = run.waiting = True
                run.cancel.wait(min(AGAIN, max(0.1, limit - waited)))
                continue
            run.waiting = False
            if said:
                run.rest(time.monotonic() - began)
                run.log(f"The storage is back after {max(1, round((time.monotonic() - began) / 60))} min")
                run.now("")
            return repo

    def repo(self, rid: int) -> Repository:
        r = self.db.one("SELECT * FROM repos WHERE id=?", rid)
        if not r:
            raise EngineError("Repository not found")
        dev = self._there(rid, r["path"])
        # Never under the lock that everything else here needs too: opening it can hang, if the NAS goes off right now.
        with self._look_m:
            opening = self._opening.setdefault(rid, threading.RLock())
        with opening:
            idle = not instant.live and all(x.waiting for x in list(self.active.values()))
            if rid in self._repos and self._devs.get(rid) != dev and idle:
                self.close_repo(rid)  # the share was connected afresh, and the files held open are of the old connection
            if rid not in self._repos:
                pw = self.db.unseal(r["passphrase"], f"repo:{r['path']}")
                self._repos[rid] = Repository.open(r["path"], pw, self.state / "cache")
                self._repos[rid].plain = bool(self.db.setting(f"nas:{rid}"))
                self._devs[rid] = dev
            return self._repos[rid]

    def let_nas(self, rid: int, on: bool) -> None:
        """Leave compression, deduplication and encryption of new backups to the NAS, or do them here again."""
        self.db.set_setting(f"nas:{rid}", on)
        if repo := self._repos.get(rid):
            repo.plain = on

    def close_repo(self, rid: int) -> None:
        r = self._repos.pop(rid, None)
        self._points.pop(rid, None)
        if r:
            r.close()

    def points(self, rid: int) -> list[dict]:
        """Restore point summaries, cached so that listing does not re-read every manifest."""
        repo = self.repo(rid)

        def read() -> list[dict]:
            with one:  # the first listing of a large repository takes a while, and need not be done twice
                old, new = self._points.get(rid, {}), {}
                for f in (repo.path / "points").glob("*/*.vmbp"):
                    if f.name[0] != ".":
                        k = (f.parent.name, f.stem)
                        new[k] = old.get(k) or self._summary(repo, rid, *k)
                if self._repos.get(rid) is repo:
                    self._points[rid] = new
            return sorted(new.values(), key=lambda p: p["created"], reverse=True)

        with self._look_m:
            one = self._listing.setdefault(rid, threading.Lock())
        return self._reading(rid, str(repo.path), read)

    @staticmethod
    def _summary(repo: Repository, rid: int, vm_key: str, pid: str) -> dict:
        try:
            p = repo.load_point(vm_key, pid)
            return {x: v for x, v in p.items() if x not in ("disks", "file_index", "config", "place")} | {
                "disks": [{x: d[x] for x in ("label", "capacity")} for d in p.get("disks", [])],
                "repo": rid,
            }
        except (RepositoryError, ValueError) as e:
            return {
                "vm_key": vm_key, "id": pid, "vm_name": "Unreadable", "created": 0, "kind": "damaged",
                "error": str(e), "repo": rid, "disks": [],
            }  # fmt: skip

    def _vm_lock(self, key: str) -> threading.Lock:
        with self._m:
            return self._vm_locks.setdefault(key, threading.Lock())

    # ------------------------------------------------------------------ runs

    def start(self, kind: str, title: str, user: str, fn: Callable[[Run], None], job: int | None = None,
              stop: str = "pause") -> int:  # fmt: skip
        """Do some work in the background. "stop" says what a person can do to it: pause and cancel it, only cancel it, or neither."""
        with self._m:
            if update.running():
                raise EngineError("The server is being updated. Try again in a few minutes.")
            if job and any(
                self.db.one("SELECT 1 FROM runs WHERE id=? AND job=?", r, job) for r in list(self.active)
            ):
                raise EngineError("This job is already running")
            rid = self.db.x(
                "INSERT INTO runs(job,kind,title,status,started,user) VALUES(?,?,?,?,?,?)",
                job, kind, title, "queued", time.time(), user,
            )  # fmt: skip
            run = self.active[rid] = Run(self.db, rid)
            run.longest = HOLDS.get(kind, HOLD)
            run.stats.update(can_pause=stop == "pause", no_cancel=stop == "no")

        def body() -> None:
            status, error = "success", ""
            try:
                run.check()
                self.db.x("UPDATE runs SET status='running', started=? WHERE id=?", time.time(), rid)
                fn(run)
                if any(i.get("status") == "failed" for i in run.stats["items"]):
                    status = "failed"
                elif any(i.get("status") == "warning" for i in run.stats["items"]) or run.stats.get("warning"):
                    status = "warning"
            except Cancelled:
                status, error = "cancelled", "Cancelled"
            except Exception as e:  # noqa: BLE001 - every failure must be recorded, whatever it is
                status, error = "failed", msg(e)
                run.log(error, "error")
                traceback.print_exc()
            for k in ("paused", "stopping", "can_pause", "no_cancel", "risky", "limit", "held", "rules", "over", "yields"):
                run.stats.pop(k, None)
            run.save()
            self.db.x("UPDATE runs SET status=?, ended=?, error=? WHERE id=?", status, time.time(), error[:2000], rid)
            self.active.pop(rid, None)
            watch.syslog(self.db, f"run={rid} kind={kind} title={title!r} status={status}", 6 if status == "success" else 4)
            if kind in ("backup", "verify", "maintenance", "offsite", "move"):
                self.notify(kind, title, status, error, run)
            if kind == "backup" and run.repo:
                offsite.after_job(self, run.repo)

        (self.far if kind == "offsite" else self.pool).submit(body)
        return rid

    def notify(self, kind: str, title: str, status: str, error: str, run: Run) -> None:
        before = ""
        if status == "success":
            # The first success after a problem is worth knowing about, and closes an open incident.
            last = self.db.one("SELECT status FROM runs WHERE kind=? AND title=? AND id<? AND ended IS NOT NULL ORDER BY id DESC LIMIT 1",
                               kind, title, run.id)  # fmt: skip
            if last and last["status"] in ("failed", "warning", "cancelled"):
                status, before = "recovered", last["status"]
        items, stats = run.stats["items"], run.stats
        words = {"failed": "failed", "warning": "finished with warnings", "success": "succeeded", "cancelled": "was cancelled",
                 "recovered": "works again"}  # fmt: skip
        lines = [error] if error and status != "cancelled" else []
        lines += [f"- {i['name']}: {i.get('error') or i['status']}" for i in items if i["status"] != "success"]
        good = sum(i["status"] in ("success", "warning") for i in items)
        started = self.db.one("SELECT started FROM runs WHERE id=?", run.id)["started"]
        size = report.size
        facts = [
            ("Machines", f"{good} of {len(items)} backed up" if kind == "backup" and items else ""),
            ("Took", report.span(time.time() - started)), ("Read", size(stats["read"]) if stats["read"] else ""),
            ("Newly stored", size(stats["stored"]) if stats["stored"] else ""), ("Repository", stats.get("repo", "")),
        ]  # fmt: skip
        rows = [["Machine", "Result", "Details", "Backup", "Consistency", "Size in GB", "Newly stored in GB", "Seconds", "Task", "Started"]]
        big = lambda n: "" if n is None else round(n / 1e9, 2)  # noqa: E731
        rows += [[i["name"], alerts.STATUS.get(i["status"], i["status"]), i.get("error", ""),
                  {True: "Incremental", False: "Full"}.get(i.get("incremental"), ""), i.get("consistency", ""), big(i.get("size")),
                  big(i.get("stored")), "" if i.get("seconds") is None else round(i["seconds"]), title,
                  time.strftime("%Y-%m-%d %H:%M", time.localtime(started))] for i in items]  # fmt: skip
        m = alerts.message(f"{title} {words[status]}", status, lines, facts, key=f"vmbackup {kind} {title}", rows=rows if items else (),
                           mail=self._letter(kind, title, status, error, run, started))  # fmt: skip
        try:
            for r in alerts.send(self.db, m, before):
                if r["error"]:
                    run.log(f"The alert to {r['name']} was not sent. {r['error']}", "warning")
        except Exception as e:  # noqa: BLE001 - a broken alert must not fail a backup
            run.log(f"Alerts were not sent: {msg(e)}", "warning")

    def _letter(self, kind: str, title: str, status: str, error: str, run: Run, started: float) -> dict | None:
        """The long version for an email: with the last good backup of what failed, free space and the next run."""
        items, stats, now, last = run.stats["items"], run.stats, time.time(), {}
        rid, extra, verdict = run.repo or stats.get("on"), [], ""
        try:
            if kind == "backup" and not items and title.startswith("Agent: "):  # a guest agent backs up its own machine
                items = [{"name": title[7:], "status": "success" if status == "recovered" else status, "error": error,
                          "read": stats["read"], "stored": stats["stored"], "seconds": now - started}]  # fmt: skip
            good = sum(i["status"] in ("success", "warning") for i in items)
            what = {"backup": "Machines backed up", "verify": "Backups without damage"}.get(kind)
            tiles = [[f"{good} of {len(items)}", what]] if what and items else []
            tiles += [[report.span(now - started), "Time taken"]]
            if kind == "maintenance" and "freed" in stats:
                tiles.append([report.size(stats["freed"]) if stats["freed"] else "Nothing", "Freed"])
            if kind == "offsite":
                more, extra, verdict = offsite.told(self.db, stats, title, status)
                tiles += more
            tiles += [[report.size(stats[k]), name] for k, name in (("read", "Read"), ("stored", "New data stored")) if stats[k]]
            task = "Backup by the guest agent" if title.startswith("Agent: ") else reports.KINDS.get(kind, kind.capitalize())
            facts = [["Task", task], ["Started", letter.when(started)], ["Finished", letter.when(now)]]
            if stats["read"] and now - started > 1:
                facts.append(["Average speed", f"{report.size(stats['read'] / (now - started))}/s"])
            bad = {i["key"]: i["name"] for i in items if i["status"] == "failed" and i.get("key")}
            space = ""
            if rid and kind != "offsite":
                name = self.db.one("SELECT name FROM repos WHERE id=?", rid)["name"]
                try:
                    u = self.usage(rid)
                    space = f", {report.gb(u['free'])} of {report.gb(u['total'])} free"
                    made = {}
                    for p in self.points(rid) if bad else []:
                        if p["vm_key"] in bad and p["created"] < started:
                            made[p["vm_key"]] = max(p["created"], made.get(p["vm_key"], 0))
                except Exception:  # noqa: BLE001 - its storage may be why the job failed, so go by what was seen last
                    made = {k: p["created"] for k, p in (self.db.setting(f"newest:{rid}") or {}).items()}
                last = {who: made.get(k) for k, who in bad.items()}
                facts.append(["Repository", f"{name}{space}"])
            j = self.db.one("SELECT j.next_run, j.enabled FROM runs r JOIN jobs j ON j.id=r.job WHERE r.id=?", run.id)
            if j and j["enabled"] and (j["next_run"] or 0) > now:
                facts.append(["Next run", letter.when(j["next_run"])])
            out = letter.of_run(kind, status, error or stats.get("warning") or "", items, tiles, [*facts, *extra], last, alerts.STATUS,
                                report.size, report.span)  # fmt: skip
            return {**out, "verdict": verdict or out["verdict"]}
        except Exception as e:  # noqa: BLE001 - then the email has the short version
            print(f"The long version of an email was not made: {msg(e)}", flush=True)
            return None

    def external_run(self, kind: str, title: str, user: str) -> Run:
        """A run whose work happens elsewhere, such as in the guest agent."""
        if update.running():
            raise EngineError("The server is being updated. Try again in a few minutes.")
        rid = self.db.x("INSERT INTO runs(kind,title,status,started,user) VALUES(?,?,'running',?,?)",
                        kind, title, time.time(), user)  # fmt: skip
        run = self.active[rid] = Run(self.db, rid)
        return run

    def finish_run(self, run: Run, kind: str, title: str, error: str = "") -> None:
        run.stats.pop("stopping", None)
        run.save()
        status = "cancelled" if error and run.cancel.is_set() else "failed" if error else "success"
        self.db.x("UPDATE runs SET status=?, ended=?, error=? WHERE id=?", status, time.time(), error[:2000], run.id)
        self.active.pop(run.id, None)
        self.notify(kind, title, status, error, run)

    # ------------------------------------------------------------------ attach helpers

    @contextlib.contextmanager
    def attached(self, vid: int, proxy, disk_file: str, uuid: str, capacity: int, writable: bool) -> Iterator[BlockDevice]:
        vc = self.vcenter(vid)
        with self._m:  # one attach at a time, so "which device is new" has a single answer
            before = self.devices.snapshot()
            att = vc.attach(proxy, disk_file, writable)
            row = self.db.x(
                "INSERT INTO inflight(kind,vcenter,vm,data) VALUES('disk',?,?,?)",
                vid, proxy._moId, json.dumps({"key": att.key, "unit": att.unit, "uuid": att.uuid, "capacity": att.capacity}),
            )  # fmt: skip
        dev = None
        try:
            if uuid and att.uuid and att.uuid != uuid:
                raise EngineError("vCenter attached a different disk than expected")
            if att.capacity != capacity:
                raise EngineError("The attached disk has an unexpected size")
            dev = BlockDevice(self.devices.find(att, before), writable)
            if dev.size != capacity:
                raise EngineError("The block device has an unexpected size")
            yield dev
            if writable:
                dev.flush()
        finally:
            if dev:
                dev.close()
            for attempt in range(5):
                try:
                    vc.detach(proxy, att)
                    self.db.x("DELETE FROM inflight WHERE id=?", row)
                    break
                except Exception as e:  # noqa: BLE001
                    if attempt == 4:
                        raise EngineError(f"{disk_file} could not be disconnected from the backup server. {msg(e)} "
                                          "Restart the backup server, which then tries again.") from e  # fmt: skip
                    time.sleep(3)

    def warm(self) -> None:
        """Do now what the first page after a start would wait for: sign in to vCenter, and read what is in the repositories."""

        def each(table: str, *todo) -> None:
            for r in self.db.q(f"SELECT id FROM {table}"):  # noqa: S608 # nosec B608 - two fixed names
                for f in todo:
                    with contextlib.suppress(Exception):  # the page itself says what is wrong
                        f(r["id"])

        threading.Thread(target=each, args=("vcenters", lambda i: self.vcenter(i).list_vms()), daemon=True, name="warm vCenter").start()
        threading.Thread(target=each, args=("repos", self.usage, self.points), daemon=True, name="warm repositories").start()

    def recover(self) -> None:
        """Clean up after a crash: detach leftover disks first, then remove leftover snapshots."""
        self.db.x("UPDATE runs SET status='failed', ended=?, error='The server stopped during this run'"
                  " WHERE status IN ('queued','running')", time.time())  # fmt: skip
        stuck: set[int] = set()
        for r in self.db.q("SELECT * FROM inflight WHERE kind='disk'"):
            try:
                vc, d = self.vcenter(r["vcenter"]), json.loads(r["data"])
                vc.detach(vc.vm(r["vm"]), Attached(d["key"], d["unit"], d["uuid"], d["capacity"], ""))
                self.db.x("DELETE FROM inflight WHERE id=?", r["id"])
            except Exception as e:  # noqa: BLE001
                stuck.add(r["vcenter"])
                print(f"Could not detach a leftover disk: {msg(e)}", flush=True)
        for r in self.db.q("SELECT * FROM inflight WHERE kind='snapshot'"):
            if r["vcenter"] in stuck:
                continue
            try:
                vc = self.vcenter(r["vcenter"])
                for s in vc.own_snapshots(vc.vm(r["vm"])):
                    vc.remove_snapshot(s)
                self.db.x("DELETE FROM inflight WHERE id=?", r["id"])
            except Exception as e:  # noqa: BLE001
                print(f"Could not remove a leftover snapshot: {msg(e)}", flush=True)

    # ------------------------------------------------------------------ backup

    def run_job(self, jid: int, user: str, only: str | None = None) -> int:
        """Start a job, or with ``only`` just one of its VMs."""
        j = self.db.one("SELECT * FROM jobs WHERE id=?", jid)
        if not j:
            raise EngineError("Job not found")
        spec = json.loads(j["spec"])
        title = j["name"]
        if only:
            vm = next((v for v in self.select_vms(spec) if v.instance_uuid == only), None)
            if not vm:
                raise EngineError(f"{j['name']} does not back up this VM")
            title = f"{vm.name} ({j['name']})"
        return self.start("backup", title, user, lambda run: self._job(run, jid, j["name"], spec, only), jid, "cancel")

    def select_vms(self, spec: dict) -> list:
        vms = self.vcenter(spec["vcenter"]).list_vms()
        proxy = self.proxy(spec["vcenter"])
        never = set(self.db.setting("exclusions", [])) | {r.get("uuid") for r in instant.replicas(self)}
        never |= {v.instance_uuid for v in vms if v.moref in {s["vm"] for s in instant.live.values()}}
        vms = [v for v in vms if v.instance_uuid not in never]
        kind = spec.get("select", "list")
        ids = set(self.vcenter(spec["vcenter"]).tagged().get(spec.get("tag", ""), [])) if kind == "tag" else set()
        out = [v for v in vms if takes(spec, v.instance_uuid, v.name, v.moref in ids) and (kind == "list" or not v.template)]
        return [v for v in out if v.moref != proxy._moId]

    def left_out(self, spec: dict) -> dict[str, list[str]]:
        """The VMs that somebody chose not to back up, by where that was said."""
        never, chosen = set(self.db.setting("exclusions", [])), set(spec.get("vms", []))
        kind, words = spec.get("select", "list"), spec.get("skip_words", [])
        ids = set(self.vcenter(spec["vcenter"]).tagged().get(spec.get("tag", ""), [])) if kind == "tag" else set()
        out: dict[str, list[str]] = {}
        for v in sorted(self.vcenter(spec["vcenter"]).list_vms(), key=lambda v: v.name):
            if v.template or (kind == "tag" and v.moref not in ids) or (kind == "list" and v.instance_uuid not in chosen):
                continue
            why = ("in the general settings" if v.instance_uuid in never else "" if kind == "list" else
                   "in this job" if kind == "all" and v.instance_uuid in chosen else
                   f"by a word in the name ({', '.join(words)})" if named(v.name, words) else "")  # fmt: skip
            if why:
                out.setdefault(why, []).append(v.name)
        return out

    def _job(self, run: Run, jid: int, name: str, spec: dict, only: str | None = None) -> None:
        repo = self.wait_for_repo(run, spec["repo"])
        run.repo = spec["repo"]
        run.stats["repo"] = self.db.one("SELECT name FROM repos WHERE id=?", spec["repo"])["name"]
        if repo.usage()["free"] < 2 << 30:
            raise EngineError("Less than 2 GB is free in the repository")
        vms = [v for v in self.select_vms(spec) if only in (None, v.instance_uuid)]
        never = set(self.db.setting("exclusions", []))
        if not only:
            for why, who in self.left_out(spec).items():
                run.log(f"Left out {why}: {', '.join(who)}")
        if spec.get("select", "list") == "list" and not only:
            for u in set(spec["vms"]) - {v.instance_uuid for v in vms} - never:
                nm = spec.get("names", {}).get(u, u)
                run.stats["items"].append({"name": nm, "key": u, "status": "failed", "error": "VM not found in vCenter"})
        if not vms:
            raise EngineError("No VMs match this job")

        began, idle = time.monotonic(), run.idle()
        run.detail(f"Version {__version__}, {spec.get('type', 'image')} backup to {run.stats['repo']} at {repo.path}, "
                   f"{report.size(repo.usage()['free'])} free. "
                   f"{spec.get('parallel', 1)} VM at a time, {spec.get('workers', 4)} readers for each disk"
                   + (", stored as is for the NAS to compress" if repo.plain else ", compressed and encrypted here"))  # fmt: skip
        run.log(f"Backing up {len(vms)} VM{'' if len(vms) == 1 else 's'}: {', '.join(v.name for v in vms)}")
        if not only and spec.get("select", "list") != "list":  # the list comes fresh from vCenter each time
            seen, now = self.db.setting(f"seen:{jid}"), {v.instance_uuid: v.name for v in vms}
            if seen is not None:
                if new := [n for k, n in now.items() if k not in seen]:
                    run.log(f"New since the last run, and added by itself: {', '.join(new)}")
                if lost := [n for k, n in seen.items() if k not in now]:
                    run.log(f"Not in this job any more: {', '.join(lost)}")
            if seen != now:
                self.db.set_setting(f"seen:{jid}", now)
        run.pending = {v.moref: 1 for v in vms}
        run.stats.update(vms=len(vms) + len(run.stats["items"]), can_pause=True)

        def one(info) -> None:
            item = {"name": info.name, "key": info.instance_uuid, "status": "running", "read": 0}
            part = Part(run, item)
            run.stats["items"].append(item)
            try:
                run.check()
                with self._vm_lock(info.instance_uuid):
                    warn, point = self._backup_vm(part, jid, name, spec, info, repo)
                    item.update(status="warning" if warn else "success", error="; ".join(warn), point=point["id"],
                                stored=point["stored"], seconds=point["seconds"], consistency=point["consistency"],
                                incremental=point["incremental"],
                                size=point.get("size") or sum(d["capacity"] for d in point.get("disks", [])))  # fmt: skip
                    alert = watch.inspect(self, spec["repo"], point)
                    if alert:
                        item.update(status="warning", error="; ".join([*warn, alert]))
                        run.log(f"{info.name}: {alert}", "warning")
                    else:
                        # Keep every older point while something looks wrong.
                        self._apply_retention(run, spec["repo"], point["vm_key"], jid, spec.get("retention", {}))
                    if spec.get("replica") and point["kind"] == "image":
                        instant.sync_replica(self, part, spec["vcenter"], repo, point, spec["replica"])
                    if spec.get("copy_repo"):
                        part.now("Copying to the second repository")
                        dst = self.wait_for_repo(run, spec["copy_repo"])
                        copy_point(repo, dst, point, self._immutable(spec))
                        self._apply_retention(run, spec["copy_repo"], point["vm_key"], jid, spec.get("retention", {}))
                        run.log(f"{info.name}: copied to the second repository")
            except Cancelled:
                item["status"] = "cancelled"
            except Exception as e:  # noqa: BLE001 - one VM's failure must not stop the others
                traceback.print_exc()
                item.update(status="failed", error=msg(e)[:1000])
                run.log(f"{info.name}: {msg(e)}", "error")
                where = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(e.__traceback__)][-6:]
                run.detail(f"{info.name}: {type(e).__name__} at {' > '.join(where)}")
            finally:
                run.pending.pop(info.moref, None)
                with run._m:
                    for k in ("now", "done", "total"):
                        item.pop(k, None)
                run.save()

        with ThreadPoolExecutor(max_workers=max(1, min(4, int(spec.get("parallel", 1))))) as ex:
            list(ex.map(one, vms))
            for n in range(1, int(spec.get("retries", 0)) + 1):
                bad = {i["name"] for i in run.stats["items"] if i["status"] == "failed"}
                again = [v for v in vms if v.name in bad]
                if not again or run.cancel.is_set():
                    break
                minutes = int(spec.get("retry_minutes", 10))
                run.log(f"Trying again in {minutes} min ({n} of {spec['retries']}): {', '.join(v.name for v in again)}", "warning")
                if run.cancel.wait(minutes * 60):
                    break
                names = {v.name for v in again}
                run.stats["items"][:] = [i for i in run.stats["items"] if i["name"] not in names]
                run.pending = {v.moref: 1 for v in again}
                list(ex.map(one, again))
        run.check()
        s, took = run.stats, time.monotonic() - began - (run.idle() - idle)
        run.log(f"Read {report.size(s['read'])} in {report.span(took)}, {report.size(s['read'] / max(1, took))}/s over the whole job. "
                f"{report.size(s['stored'])} new in the repository, {report.size(repo.usage()['free'])} free")  # fmt: skip
        if spec.get("boot_test") and spec.get("type", "image") == "image":
            for i in [i for i in run.stats["items"] if i.get("point")]:
                key = next(v.instance_uuid for v in vms if v.name == i["name"])
                run.now(f"{i['name']}: starting the backup to prove that it boots")
                err = instant.boot_test(self, run, spec["repo"], key, i["point"], spec["vcenter"], spec["boot_test"])
                if err:
                    i.update(status="failed", error=f"boot test failed: {err}")

    @staticmethod
    def _immutable(spec: dict) -> float:
        d = int(spec.get("immutable_days", 0))
        return time.time() + d * 86400 if d > 0 else 0

    def _creds(self, cid: int | None) -> tuple[str, str] | None:
        if not cid:
            return None
        r = self.db.one("SELECT * FROM creds WHERE id=?", cid)
        if not r:
            raise EngineError("Guest credential not found")
        return r["user"], self.db.unseal(r["password"], f"cred:{r['id']}")

    def _take_snapshot(self, run: Run, vc: VCenter, vm, name: str, g: dict, warn: list[str]):
        """Create the snapshot with the guest processing the job asks for."""
        mode = g.get("mode", "prefer")
        powered = vm.runtime.powerState == "poweredOn"
        if not powered:
            return vc.snapshot(vm, name, None), "application"  # a clean, stopped disk
        creds = self._creds(g.get("creds"))
        timeout = float(g.get("script_timeout", 300))
        pre_ran = False
        try:
            if g.get("pre") and creds:
                pre_ran = True
                rc = vc.guest_script(vm, creds, g["pre"], timeout)
                if rc != 0:
                    raise EngineError(f"The pre-backup script in the guest exited with code {rc}")
                run.log(f"{vm.name}: pre-backup script finished")
            if mode != "off":
                run.detail(f"{vm.name}: asking the guest to pause its writes, through VMware Tools")
                try:
                    if vm.guest.toolsRunningStatus != "guestToolsRunning":
                        raise EngineError("VMware Tools is not running")
                    snap = vc.snapshot(vm, name, {"vss": g.get("vss", "copy")})
                    win = (vm.config.guestId or "").lower().startswith("win")
                    return snap, "application" if win else "filesystem"
                except (vmodl.MethodFault, EngineError) as e:
                    for s in vc.own_snapshots(vm):
                        vc.remove_snapshot(s)
                    if mode == "require":
                        raise EngineError(f"Application-aware snapshot failed: {msg(e)}") from e
                    warn.append(f"application-aware snapshot failed ({msg(e)}); this backup is crash-consistent")
                    run.log(f"{vm.name}: {warn[-1]}", "warning")
            return vc.snapshot(vm, name, None), "crash"
        finally:
            if g.get("post") and creds and (pre_ran or not g.get("pre")):
                try:
                    rc = vc.guest_script(vm, creds, g["post"], timeout)
                    if rc != 0:
                        warn.append(f"post-backup script exited with code {rc}")
                except Exception as e:  # noqa: BLE001 - reported as a warning
                    warn.append(f"post-backup script failed: {msg(e)}")

    def _backup_vm(self, run: Run, jid: int, jname: str, spec: dict, info, repo: Repository) -> tuple[list[str], dict]:
        vid = spec["vcenter"]
        vc = self.vcenter(vid)
        vm = vc.vm(info.moref)
        proxy = self.proxy(vid)
        vm_key = info.instance_uuid or info.uuid
        warn: list[str] = []
        proxy_encrypted = getattr(proxy.config, "keyId", None) is not None
        run.detail(f"{vm.name}: {info.guest or 'unknown system'}, {info.power.removeprefix('powered').lower()}, "
                   f"VMware Tools {info.tools or 'not known'}, "
                   f"{info.disks} disk{'' if info.disks == 1 else 's'} of {report.size(info.size)}, at {info.path}")  # fmt: skip
        for s in vc.own_snapshots(vm):
            run.log(f"{vm.name}: removing a snapshot left by an earlier run", "warning")
            vc.remove_snapshot(s)
        try:
            if vc.enable_cbt(vm):
                run.log(f"{vm.name}: turned on changed block tracking")
            cbt = True
        except Exception as e:  # noqa: BLE001 - falls back to reading everything
            cbt = False
            run.log(f"{vm.name}: reading every block, because {msg(e)}", "warning")

        started, idle = time.time(), run.idle()
        pid = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
        row = self.db.x("INSERT INTO inflight(kind,vcenter,vm,data) VALUES('snapshot',?,?,'{}')", vid, vm._moId)
        snap = None
        detached = True
        try:
            run.now("Making a snapshot")
            snap, consistency = self._take_snapshot(run, vc, vm, SNAPSHOT_PREFIX + pid, spec.get("guest", {}), warn)
            run.log(f"{vm.name}: {consistency}-consistent snapshot created in {report.span(time.time() - started)}")
            config = snap.config
            disks, skipped = vc.disks(config)
            warn += skipped
            if not disks:
                raise EngineError("This VM has no disks that can be backed up")
            if any(d.encrypted for d in disks) and not proxy_encrypted:
                raise EngineError(
                    "This VM's disks are encrypted. VMware only lets an encrypted VM attach them, so encrypt the "
                    "backup server VM's home files first (see docs/encrypted-vms.md)."
                )
            for d in disks:
                try:
                    why = vc.out_of_reach(proxy, d.file, vm)
                except Exception as e:  # noqa: BLE001 - then connecting it says whether it works
                    run.detail(f"{vm.name}: it was not checked whether the backup server can reach the disks: {msg(e)}")
                    break
                if why:
                    raise EngineError(f"{d.label}: {why}")
            point = {
                "id": pid, "vm_key": vm_key, "vm_name": vm.name, "moref": vm._moId, "vcenter": vc.host,
                "kind": spec.get("type", "image"), "created": started, "consistency": consistency, "job": jid,
                "job_name": jname, "guest": info.guest, "immutable_until": self._immutable(spec),
                "config": vc.describe(config, vm.network), "place": self._place(run, vc, vm, disks), "skipped": skipped,
            }  # fmt: skip
            with Session(repo) as sess:
                detached = False
                if point["kind"] == "files":
                    self._read_files(run, vid, proxy, disks, spec, repo, sess, point, warn)
                else:
                    self._read_image(run, vid, proxy, vm, snap, disks, cbt, spec, repo, sess, point)
                detached = True
                sess.flush()  # packs are durable before the manifest that refers to them
                point["stored"] = sess.stored
                point["seconds"] = round(time.time() - started - (run.idle() - idle), 1)
                repo.save_point(point)
                run.bump(stored=sess.stored)
            run.log(f"{vm.name}: saved restore point {point['id']} in {report.span(point['seconds'])}, {report.size(sess.stored)} new")
            until = f". Locked until {datetime.fromtimestamp(point['immutable_until']):%d %b %Y}" if point["immutable_until"] else ""
            run.detail(f"{vm.name}: {sess.new_chunks} new blocks were stored; the others were in the repository already{until}")
            return warn, point
        finally:
            # Deleting a snapshot whose disk is still attached here would leave the VM needing
            # consolidation, so check for leftovers instead of assuming.
            left = self.db.one("SELECT COUNT(*) n FROM inflight WHERE kind='disk' AND vcenter=?", vid)["n"]
            if not detached and left and self._still_attached(vc, proxy, vm):
                run.log(f"{vm.name}: a disk is still attached to the backup server; its snapshot was kept", "error")
            else:
                run.now("Removing the snapshot")
                t0 = time.monotonic()
                for s in vc.own_snapshots(vm):
                    vc.remove_snapshot(s)
                run.detail(f"{vm.name}: snapshot removed in {report.span(time.monotonic() - t0)}")
                self.db.x("DELETE FROM inflight WHERE id=?", row)

    @staticmethod
    def _place(run: Run, vc: VCenter, vm, disks: list[Disk]) -> dict:
        try:
            return vc.place(vm, disks)
        except Exception as e:  # noqa: BLE001 - only a restore in place of a deleted VM needs this
            run.log(f"{vm.name}: could not note where the VM is: {msg(e)}", "warning")
            return {}

    @staticmethod
    def _still_attached(vc: VCenter, proxy, vm) -> bool:
        VD = vim.vm.device.VirtualDisk
        ours = {(d.backing.uuid or "").lower() for d in vm.config.hardware.device if isinstance(d, VD)}
        return any(
            isinstance(d, VD) and (getattr(d.backing, "uuid", "") or "").lower() in ours
            for d in proxy.config.hardware.device
        )

    def _previous(self, repo: Repository, vm_key: str, kind: str) -> dict | None:
        pts = [p for p in repo.list_points(vm_key) if p["kind"] == kind]
        return pts[-1] if pts else None

    def _read_image(self, run, vid, proxy, vm, snap, disks: list[Disk], cbt, spec, repo, sess, point) -> None:
        vc = self.vcenter(vid)
        prev = self._previous(repo, point["vm_key"], "image")
        every = int(spec.get("full_every_days", 7))
        forced = self.db.one("SELECT 1 FROM force_full WHERE vm_key=?", point["vm_key"]) is not None
        known = prev is not None
        if prev and (forced or (every and time.time() - prev.get("last_full", 0) > every * 86400 - 3600)):
            why = "somebody asked for it" if forced else f"this happens every {every} days"
            run.log(f"{vm.name}: reading every allocated block this time, to check against the stored copy, because {why}")
            prev = None
        point["disks"] = []
        all_incremental = True
        run.pending[vm._moId] = len(disks)
        for d in disks:
            run.check()
            old = next(
                (o for o in (prev or {}).get("disks", [])
                 if o["key"] == d.key and o["uuid"] == d.uuid and o["capacity"] == d.capacity), None,
            )  # fmt: skip
            areas, base = None, None
            same_era = old and d.change_id and old["change_id"].split("/")[0] == d.change_id.split("/")[0]
            if cbt and same_era:
                try:
                    areas = vc.changed_areas(vm, snap, d, old["change_id"])
                    base = BlockMap.load(repo, old)
                except (vmodl.MethodFault, IntegrityError) as e:
                    run.log(f"{vm.name} {d.label}: reading every block, because {msg(e)}", "warning")
                    areas = base = None
            if areas is None:
                all_incremental = False
                if cbt and d.change_id:
                    with contextlib.suppress(vmodl.MethodFault):
                        areas = vc.changed_areas(vm, snap, d, "*")  # allocated blocks only
            m = base or BlockMap(d.capacity)
            todo = range(m.blocks) if areas is None else sorted(blocks_in(areas, m.blocks))
            run.pending[vm._moId] -= 1
            run.bump(total=len(todo) * BLOCK_SIZE)
            run.now(f"Reading {d.label}, {report.size(d.capacity)}")
            what = (f"changed since {datetime.fromtimestamp(prev['created']):%d %b %H:%M}" if base else
                    "the whole disk, because it is not known what is in use" if areas is None else
                    "everything in use" if old or known else "everything in use, because this is its first backup")  # fmt: skip
            run.detail(f"{vm.name} {d.label}: {report.size(d.capacity)}, {'thin' if d.thin else 'thick'}, {d.file}. "
                       f"Reading {report.size(len(todo) * BLOCK_SIZE)}: {what}")  # fmt: skip
            if len(todo):
                t0, idle, new = time.monotonic(), run.idle(), sess.stored
                with self.attached(vid, proxy, d.file, d.uuid, d.capacity, False) as dev:
                    t1 = time.monotonic()
                    copy_blocks(run, dev, m, todo, sess, int(spec.get("workers", 4)), self.pacer.wait)
                    t2 = time.monotonic()
                secs = max(0.001, t2 - t1 - (run.idle() - idle))
                run.detail(f"{vm.name} {d.label}: read in {report.span(secs)}, {report.size(len(todo) * BLOCK_SIZE / secs)}/s, about "
                           f"{report.size(sess.stored - new)} new. Attached in {report.span(t1 - t0)}, "
                           f"detached in {report.span(time.monotonic() - t2)}")  # fmt: skip
            point["disks"].append(
                {
                    "key": d.key, "label": d.label, "capacity": d.capacity, "uuid": d.uuid, "thin": d.thin,
                    "controller_key": d.controller_key, "unit": d.unit, "change_id": d.change_id,
                    "segments": m.save(sess),
                }
            )  # fmt: skip
        point["incremental"] = all_incremental
        point["last_full"] = prev.get("last_full", prev["created"]) if prev and all_incremental else point["created"]
        if not all_incremental:
            self.db.x("DELETE FROM force_full WHERE vm_key=?", point["vm_key"])

    def _read_files(self, run, vid, proxy, disks: list[Disk], spec, repo, sess, point, warn) -> None:
        """File-level backup: mount the snapshot in the appliance and copy only the chosen paths."""
        prev = self._previous(repo, point["vm_key"], "files")
        old = {e["p"]: e for e in repo.iter_files(prev)} if prev else {}
        w = FileIndexWriter(sess)
        files = size = 0
        with contextlib.ExitStack() as stack:
            devs = [stack.enter_context(self.attached(vid, proxy, d.file, d.uuid, d.capacity, False)) for d in disks]
            fs = GuestFS(devs, self.state / "guestfs")
            stack.callback(fs.close)
            tmp = self.spool / f"file-{secrets.token_hex(6)}"
            stack.callback(lambda: tmp.unlink(missing_ok=True))
            seen: set[str] = set()
            for want in spec.get("paths", []):
                found = False
                for vol, inner, prefix in locate(fs.volumes, want):
                    rows = fs.walk(vol, inner)
                    if rows is None:
                        continue
                    found = True
                    for e in rows:
                        run.check()
                        real = e["p"]
                        e["p"] = prefix.rstrip("/") + real if real != "/" else prefix
                        if e["p"] in seen:
                            continue
                        seen.add(e["p"])
                        if e["k"] == "f":
                            o = old.get(e["p"])
                            if o and all(o.get(k) == e[k] for k in ("s", "t", "ct")) and all(
                                repo.has(bytes.fromhex(c)) for c in o.get("c", [])
                            ):
                                e["c"] = o.get("c", [])
                            else:
                                try:
                                    fs.download(vol, real, tmp)
                                except GuestFSError as ex:
                                    warn.append(f"{e['p']} could not be read: {ex}"[:300])
                                    continue
                                with open(tmp, "rb") as f:
                                    e["c"] = [sess.add(b).hex() for b in iter(lambda: f.read(BLOCK_SIZE), b"")]
                                run.bump(read=e["s"])
                            files += 1
                            size += e["s"]
                        w.add(e)
                if not found:
                    warn.append(f"{want} was not found in the guest")
        if not files and len(warn):
            raise EngineError("No files were backed up: " + "; ".join(warn[:3]))
        del warn[20:]
        point.update(file_index=w.finish(), files=files, size=size, incremental=bool(prev))

    def _apply_retention(self, run: Run, rid: int, vm_key: str, jid: int, policy: dict) -> None:
        if not policy:
            return
        repo = self.repo(rid)
        pts = [p for p in self.points(rid) if p["vm_key"] == vm_key and p.get("job") == jid]
        kept = self.db.setting("kept", {})
        pts = [p for p in pts if f"{rid}/{vm_key}/{p['id']}" not in kept]  # these neither expire nor use up a place
        keep = keep_points(pts, goals.retention(self.db, policy))
        for p in pts:
            if p["id"] not in keep and p.get("immutable_until", 0) <= time.time():
                with repo.lock.shared():
                    repo.delete_point(vm_key, p["id"])
                run.log(f"{p['vm_name']}: removed expired restore point {p['id']} of {datetime.fromtimestamp(p['created']):%d %b %Y %H:%M}")
        if pts:
            oldest = datetime.fromtimestamp(min(p["created"] for p in pts if p["id"] in keep))
            many = "restore point" if len(keep) == 1 else "restore points"
            run.detail(f"{pts[0]['vm_name']}: {len(keep)} {many} of this job kept, the oldest from {oldest:%d %b %Y %H:%M}")

    def forget_vm(self, vm_key: str, name: str, by: str) -> dict:
        """Delete every backup of a VM. Locked ones cannot go yet, so they go by themselves on the day they can."""
        if any(s.get("vm_key") == vm_key for s in instant.live.values()):
            raise EngineError(f"{name} is running from one of these backups. Stop it or move it to storage first, under Recovery.")
        mark = {"name": name, "by": by, "ts": time.time()}
        with self._m:
            self.db.set_setting("leaving", {**self.db.setting("leaving", {}), vm_key: mark})
        return self._let_go(vm_key, mark)

    def keep_vm(self, vm_key: str) -> None:
        with self._m:
            self.db.set_setting("leaving", {k: v for k, v in self.db.setting("leaving", {}).items() if k != vm_key})

    def _let_go(self, vm_key: str, mark: dict) -> dict:
        now, kept = time.time(), self.db.setting("kept", {})
        out = {"deleted": 0, "locked": 0, "kept": 0, "until": 0, "away": 0}
        for r in self.db.q("SELECT id FROM repos"):
            try:
                repo, pts = self.repo(r["id"]), self.points(r["id"])
            except (EngineError, RepositoryError, OSError):
                out["away"] += 1
                continue
            for p in pts:
                if p["vm_key"] != vm_key or p["created"] > mark["ts"]:
                    continue  # made after somebody asked for this, so the VM is back
                if f"{r['id']}/{vm_key}/{p['id']}" in kept:
                    out["kept"] += 1
                elif p.get("immutable_until", 0) > now:
                    out["locked"] += 1
                    out["until"] = max(out["until"], p["immutable_until"])
                else:
                    try:
                        with repo.lock.shared():
                            repo.delete_point(vm_key, p["id"])
                        out["deleted"] += 1
                    except (RepositoryError, OSError) as e:
                        out["away"] += 1
                        print(f"{mark['name']}: {p['id']} was not deleted: {e}", flush=True)
        if not out["locked"] and not out["away"]:
            self.keep_vm(vm_key)  # nothing is left to wait for
        return out

    def _leave(self, now: float) -> None:
        if now < self._left + 3600:
            return
        self._left = now
        for key, mark in self.db.setting("leaving", {}).items():
            n = self._let_go(key, mark)["deleted"]
            if n:
                print(f"{mark['name']}: {n} backups deleted, as {mark['by']} asked, now that their lock has ended", flush=True)

    # ------------------------------------------------------------------ restore whole VMs

    def origin(self, rid: int, vm_key: str, pid: str, vid: int | None = None) -> dict:
        """What the VM of a restore point is or was like, for restoring it in place or as the start for changes."""
        point = self.repo(rid).load_point(vm_key, pid)
        if point["kind"] != "image":
            raise EngineError("Only image backups can restore a whole VM")
        rows = self.db.q("SELECT id,host FROM vcenters ORDER BY id")
        if not rows:
            raise EngineError("Connect a vCenter first")
        info = None
        if vid is None:
            for r in rows:
                with contextlib.suppress(Exception):  # one that is away cannot have it
                    info = next((v for v in self.vcenter(r["id"]).list_vms() if v.instance_uuid == vm_key), None)
                if info:
                    vid = r["id"]
                    break
            vid = vid or next((r["id"] for r in rows if r["host"] == point.get("vcenter")), rows[0]["id"])
        vc = self.vcenter(vid)
        info = info or next((v for v in vc.list_vms() if v.instance_uuid == vm_key), None)
        cfg, place = point["config"], point.get("place") or {}
        out = {"vcenter": vid, "exists": bool(info), "blocked": "", "lost": [], "need": []}
        if info:
            vm = vc.vm(info.moref)
            now, _ = vc.disks(vm.config)
            cfg, place = vc.describe(vm.config, vm.network), vc.place(vm, now)
            out["power"] = info.power
            if vm.snapshot:
                out["blocked"] = "The VM has a snapshot. Delete its snapshots in vCenter first."
            elif bad := next((d["label"] for d in point["disks"] if not self._same_disk(d, now)), None):
                out["blocked"] = f"{bad} was replaced or resized since this backup."
        t = vc.list_targets()
        same = point.get("vcenter") == next(r["host"] for r in rows if r["id"] == vid)

        def find(kind: str, name: str | None, moref: str = "") -> dict | None:
            hit = next((x for x in t[kind] if same and x["id"] == moref), None)
            return hit or next((x for x in t[kind] if name and x["name"] == name), None)

        homes = [find("datastores", n) for n in place.get("datastores", [])]
        store = find("datastores", place.get("home"))
        was = place.get("host") or {}
        host = find("hosts", was.get("name"), was.get("id", ""))
        want = {x["id"] for x in [store, *homes] if x}
        if not info and store and not (host and want <= set(host["datastores"])):
            host = next((x for x in t["hosts"] if want <= set(x["datastores"])), None)  # any other that reaches its storage
        nets = [find("networks", n["network"]) for n in cfg["nics"]]
        folder = find("folders", None, place.get("folder_id", ""))
        folder = folder or next((x for x in t["folders"] if x["path"] == place.get("folder")), None)
        if not info:
            out["need"] = [k for k, x in (("host", host), ("datastore", store)) if not x]
            out["lost"] = [f"The network {n['network']} no longer exists, so that adapter is left out."
                           for n, x in zip(cfg["nics"], nets, strict=True) if not x]  # fmt: skip
            if place.get("folder") and not folder:
                out["lost"].append(f"The folder {place['folder']} no longer exists, so the VM goes to the top level.")
            if point["disks"] and store and any(x is None for x in homes):
                out["lost"].append(f"One of its datastores no longer exists, so that disk goes to {store['name']}.")
        if not info and any(v.name == point["vm_name"] for v in vc.list_vms()):
            out["blocked"] = f"Another VM is called {point['vm_name']} now. Rename that one first."
        return {**out, "name": info.name if info else point["vm_name"],
                "host": host and host["id"], "host_name": host["name"] if host else "",
                "datastore": store and store["id"], "datastore_name": store["name"] if store else "",
                "disk_datastores": [x["id"] if x else None for x in homes], "folder": folder and folder["id"],
                "folder_name": folder["path"] if folder else "", "pool": (place.get("pool") or {}).get("id") if same else None,
                "nics": [{"network": n["network"], "mac": n["mac"], "id": x and x["id"]} for n, x in zip(cfg["nics"], nets, strict=True)],
                "cpus": cfg["cpus"], "memory_mb": cfg["memory_mb"], "tpm": bool(point["config"].get("tpm")),
                "encrypted": bool(point["config"].get("encrypted"))}  # fmt: skip

    def _same_disk(self, src: dict, now: list[Disk]) -> Disk | None:
        """The VM's disk that a backed-up disk came from, also after the VM was rebuilt here and got new disk IDs."""
        was = self.db.setting("rebuilt_disks", {})

        def first(u: str) -> str:
            for _ in range(100):
                if u not in was:
                    break
                u = was[u]
            return u

        return next((d for d in now if first(d.uuid) == first(src["uuid"]) and d.capacity == src["capacity"]), None)

    def restore_vm(self, rid: int, vm_key: str, pid: str, vid: int, target: dict, user: str) -> int:
        repo = self.repo(rid)
        point = repo.load_point(vm_key, pid)
        if point["kind"] != "image":
            raise EngineError("Only image backups can restore a whole VM")
        name = target.get("name", "").strip()
        if not name or len(name) > 80 or any(c in name for c in "/\\%"):
            raise EngineError("Enter a valid name for the restored VM")
        vc = self.vcenter(vid)
        vms = vc.list_vms()
        if any(v.name == name for v in vms):
            raise EngineError("A VM with that name already exists")
        if target.get("keep_uuid") and any(v.instance_uuid == vm_key for v in vms):
            raise EngineError("The original VM still exists, so the restored one needs its own identity")
        t = vc.list_targets()
        host = next((x for x in t["hosts"] if x["id"] == target.get("host")), None)
        wanted = {target.get("datastore"), *(target.get("disk_datastores") or [])}
        for ds in t["datastores"]:
            if host and ds["id"] in wanted and ds["id"] not in host["datastores"]:
                raise EngineError(f"{host['name']} cannot reach the datastore {ds['name']}. Choose another host or datastore.")

        def work(run: Run) -> None:
            with self._vm_lock(vm_key) if target.get("keep_uuid") else contextlib.nullcontext():
                self._rebuild(run, repo, point, vid, {**target, "name": name})

        how = f"Restore {name} in place" if target.get("as_before") else f"Restore {point['vm_name']} as {name}"
        return self.start("restore", how, user, work)

    def _rebuild(self, run: Run, repo: Repository, point: dict, vid: int, target: dict) -> None:
        """Create a VM from a restore point and fill its disks."""
        vc, proxy, name = self.vcenter(vid), self.proxy(vid), target["name"]
        if target.get("keep_uuid") and any(v.instance_uuid == point["vm_key"] for v in vc.list_vms()):
            raise EngineError("The original VM exists again, so nothing was restored")
        with repo.lock.shared():
            for note in target.get("notes", []):
                run.log(note, "warning")
            run.log(f"Creating {name}")
            run.now(f"Creating {name}")
            vm = vc.create_vm(point["config"], point["disks"], target)
            try:
                made, _ = vc.disks(vm.config)
                if len(made) != len(point["disks"]):
                    raise EngineError("The new VM does not have the expected disks")
                # Controllers get new keys, so match by order within the created spec.
                pairs = list(zip(point["disks"], order_like(point, made, vm.config), strict=True))
                if target.get("keep_uuid"):
                    # It is the same VM from now on: older restore points still fit it, and its next backup reads everything.
                    with self._m:
                        new = {d.uuid: s["uuid"] for s, d in pairs if d.uuid and s["uuid"] and d.uuid != s["uuid"]}
                        self.db.set_setting("rebuilt_disks", {**self.db.setting("rebuilt_disks", {}), **new})
                    self.db.x("INSERT OR REPLACE INTO force_full VALUES(?)", point["vm_key"])
                work = []
                for src, dst in pairs:
                    r = DiskReader(repo, src)
                    work.append((src, dst, r, [i for i in range(r.map.blocks) if r.map[i] != HOLE]))
                run.bump(total=sum(len(todo) for *_, todo in work) * BLOCK_SIZE)
                for src, dst, r, todo in work:
                    run.log(f"Writing {src['label']}")
                    run.now(f"Writing {src['label']}, {report.size(len(todo) * BLOCK_SIZE)}")
                    with self.attached(vid, proxy, dst.file, dst.uuid, dst.capacity, True) as dev:
                        write_blocks(run, r, dev, todo, compare=False)
            except BaseException:
                run.log(f"The restore did not finish. {name} is incomplete; delete it in vCenter.", "error")
                with contextlib.suppress(Exception):
                    vc.wait(vm.Rename_Task(f"{name[: 80 - len(INCOMPLETE)]}{INCOMPLETE}"))
                raise
        if target.get("keep_mac"):
            have = [n["mac"].lower() for n in vc.describe(vm.config)["nics"]]
            for nic in point["config"]["nics"]:
                if have and (nic.get("mac") or "").lower() not in have:
                    run.log(f"An adapter did not get its old MAC address {nic['mac']}. Check your DHCP reservations.", "warning")
        if point["config"].get("tpm") and target.get("new_tpm"):
            vc.add_tpm(vm)
            run.log("Added a new virtual TPM. BitLocker will ask for its recovery key at first boot.", "warning")
        if point["config"].get("encrypted"):
            run.log("The restored VM is not encrypted. Apply an encryption storage policy in vCenter.", "warning")
        if target.get("power_on"):
            vc.power_on(vm)
        run.log(f"{name} is restored")

    def restore_in_place(self, rid: int, vm_key: str, pid: str, vid: int, power_on: bool, user: str,
                         host: str | None = None, datastore: str | None = None, new_tpm: bool = False,
                         unplugged: bool = False) -> int:  # fmt: skip
        """Put a VM back as it was. One that still exists keeps its settings and only its changed blocks are written.
        One that was deleted is made again with its own name, place, network addresses and identity."""
        repo = self.repo(rid)
        o = self.origin(rid, vm_key, pid, vid)
        if o["blocked"]:
            raise EngineError(f"{o['blocked']} Or restore it somewhere else.")
        if not o["exists"]:
            store = o["datastore"] or datastore
            at = o["host"] or host
            if not at or not store:
                raise EngineError("Choose a host and a datastore, because the original ones are not known or no longer there")
            nets = {str(i): n["id"] for i, n in enumerate(o["nics"])}
            return self.restore_vm(rid, vm_key, pid, vid, {
                "name": o["name"], "host": at, "datastore": store, "disk_datastores": [x or store for x in o["disk_datastores"]] or None,
                "folder": o["folder"], "pool": self._usable_pool(vid, o["pool"], at), "networks": nets, "notes": o["lost"],
                "as_before": True, "keep_mac": True, "keep_uuid": True, "new_tpm": new_tpm, "power_on": power_on, "unplugged": unplugged,
            }, user)  # fmt: skip
        point = repo.load_point(vm_key, pid)
        info = next(v for v in self.vcenter(vid).list_vms() if v.instance_uuid == vm_key)

        def work(run: Run) -> None:
            vc = self.vcenter(vid)
            proxy = self.proxy(vid)
            with self._vm_lock(vm_key), repo.lock.shared():
                vm = vc.vm(info.moref)
                if vm.snapshot:
                    raise EngineError("Remove this VM's snapshots before restoring over it")
                now, _ = vc.disks(vm.config)
                pairs = []
                for src in point["disks"]:
                    dst = self._same_disk(src, now)
                    if not dst:
                        raise EngineError(f"{src['label']} was replaced or resized. Restore it somewhere else instead.")
                    pairs.append((src, dst))
                # Prove every block is readable before changing anything.
                run.log("Checking the restore point before touching the VM")
                run.phase("Checking the restore point. The VM still runs.", step=1, of=2)
                bad = self._verified(run, repo, point)["errors"]
                if bad:
                    raise EngineError(f"This restore point is damaged, so nothing was changed: {bad[0]}")
                run.log("Shutting the VM down")
                run.phase("Shutting the VM down", sum(s["capacity"] for s, _ in pairs), 2, 2)
                run.stats["risky"] = True  # stopping from here on leaves the VM half overwritten
                vc.power_off(vm)
                # Writes from here bypass the VM's own tracking, so its next backup must read everything.
                self.db.x("INSERT OR REPLACE INTO force_full VALUES(?)", vm_key)
                for src, dst in pairs:
                    run.log(f"Putting back {src['label']}")
                    run.now(f"Comparing {src['label']}, {report.size(src['capacity'])}, and writing what differs")
                    r = DiskReader(repo, src)
                    with self.attached(vid, proxy, dst.file, dst.uuid, dst.capacity, True) as dev:
                        write_blocks(run, r, dev, range(r.map.blocks), compare=True)
                if vm.name.endswith(INCOMPLETE):  # an earlier restore in place stopped halfway
                    vc.wait(vm.Rename_Task(point["vm_name"]))
                if unplugged and vc.connect_nics(vm, False):
                    run.log("The network adapters are left disconnected. Connect them in vCenter when you are ready.")
                if power_on:
                    vc.power_on(vm)
                run.log(f"{vm.name} is restored in place, with the settings it had")

        return self.start("restore", f"Restore {info.name} in place", user, work)

    @staticmethod
    def _verified(run: Run, repo: Repository, point: dict) -> dict:
        """Check every block of a restore point, showing how far that is."""
        before, told = [0], [False]

        def tick(done: int, total: int) -> None:
            run.check()
            if not told[0]:
                run.bump(total=total)
                told[0] = True
            run.bump(done=done - before[0])
            before[0] = done

        return repo.verify_point(point, tick)

    def _usable_pool(self, vid: int, moref: str | None, host: str) -> str | None:
        """The old resource pool, if it still exists and belongs to the same host or cluster."""
        if not moref:
            return None
        with contextlib.suppress(Exception):
            vc = self.vcenter(vid)
            if vc.obj(vim.ResourcePool, moref).owner._moId == vc.obj(vim.HostSystem, host).parent._moId:
                return moref
        return None

    def restore_disk(self, rid: int, vm_key: str, pid: str, index: int, vid: int, moref: str, user: str) -> int:
        """Restore one disk as an additional disk on any VM."""
        repo = self.repo(rid)
        point = repo.load_point(vm_key, pid)
        try:
            src = point["disks"][index]
        except (KeyError, IndexError) as e:
            raise EngineError("That disk is not in this restore point") from e

        def work(run: Run) -> None:
            vc = self.vcenter(vid)
            vm = vc.vm(moref)
            with repo.lock.shared():
                if vm.snapshot:
                    raise EngineError("Remove that VM's snapshots first")
                if vm.runtime.powerState != "poweredOff":
                    raise EngineError("Power that VM off first, so the new disk is not in use while it is filled")
                size = (src["capacity"] + 1023) // 1024 * 1024
                if size != src["capacity"]:
                    raise EngineError("Volumes from the guest agent are restored with the agent")
                dst = vc.add_disk(vm, size)
                r = DiskReader(repo, src)
                todo = [i for i in range(r.map.blocks) if r.map[i] != HOLE]
                run.bump(total=len(todo) * BLOCK_SIZE)
                run.now(f"Writing {src['label']}, {report.size(len(todo) * BLOCK_SIZE)}")
                with self.attached(vid, self.proxy(vid), dst.file, dst.uuid, dst.capacity, True) as dev:
                    write_blocks(run, r, dev, todo, compare=False)
            run.log(f"{src['label']} was added to {vm.name}")

        return self.start("restore", f"Restore {src['label']} from {point['vm_name']}", user, work)

    # ------------------------------------------------------------------ restore files

    def browse(self, rid: int, vm_key: str, pid: str, user: str) -> str:
        self._reap_browsers()
        for sid, b in list(self.browsers.items()):
            if (b["user"], b["repo"], b["vm_key"], b["point"]) == (user, rid, vm_key, pid) and b["state"] in ("opening", "ready"):
                b["left"] = None
                return sid
        away = sorted((b for b in list(self.browsers.values()) if b["left"]), key=lambda b: b["left"])
        if len(self.browsers) >= 4 and away:
            self.close_browser(away[0]["id"])
        if len(self.browsers) >= 4:
            raise EngineError("Four restore points are already open. Close one first.")
        repo = self.repo(rid)
        point = repo.load_point(vm_key, pid)
        sid = secrets.token_urlsafe(18)
        usual = f"open_took:{'fast' if guestfs.fast() else 'slow'}"
        b = {"id": sid, "usual": self.db.setting(usual),
             "user": user, "point": pid, "vm": point["vm_name"], "vm_key": vm_key, "state": "opening",
             "error": "", "fs": None, "lock": None, "at": time.monotonic(), "repo": rid, "left": None}  # fmt: skip
        self.browsers[sid] = b

        def work() -> None:
            lock = repo.lock.shared()
            lock.__enter__()
            try:
                if point["kind"] == "files":
                    fs = FilesView(repo, point)
                else:
                    fs = GuestFS([DiskReader(repo, d) for d in point["disks"]], self.state / "guestfs", quick=not guestfs.fast())
                    self.db.set_setting(usual, round(time.monotonic() - b["at"]))
                b.update(fs=fs, state="ready", lock=lock)
                if sid not in self.browsers:
                    self._close(b)
            except Exception as e:  # noqa: BLE001 - shown to the user
                lock.__exit__(None, None, None)
                b.update(state="failed", error=msg(e))

        threading.Thread(target=work, daemon=True).start()
        return sid

    def browser(self, sid: str, user: str) -> dict:
        b = self.browsers.get(sid)
        if not b or b["user"] != user:
            raise EngineError("That file browser is closed. Open the restore point again.")
        return b

    def leave_browser(self, sid: str) -> None:
        """The window was closed. Keep the backup open for ten minutes, because opening it again takes a while."""
        b = self.browsers.get(sid)
        if b and b["state"] in ("opening", "ready"):
            b["left"] = time.monotonic()
        else:
            self.close_browser(sid)

    def close_browser(self, sid: str) -> None:
        b = self.browsers.pop(sid, None)
        if b:
            self._close(b)

    @staticmethod
    def _close(b: dict) -> None:
        if b["fs"]:
            b["fs"].close()
        if b["lock"]:
            b["lock"].__exit__(None, None, None)
            b["lock"] = None

    def _reap_browsers(self) -> None:
        for sid, b in list(self.browsers.items()):
            if b.get("run") in self.active:
                continue  # its files are being restored, or that is paused
            last = b["fs"].used if b["fs"] else b["at"]
            if b["state"] != "opening" and time.monotonic() - last > self.BROWSE_IDLE or b["left"] and time.monotonic() - b["left"] > 600:
                self.close_browser(sid)

    def archive(self, sid: str, volume: str, paths: list[str], user: str) -> int:
        """Pack chosen files and folders into a ZIP for download."""
        b = self.browser(sid, user)
        fs = b["fs"]

        def work(run: Run) -> None:
            b["run"] = run.id
            tmp = self.spool / f"part-{run.id}"
            out = self.spool / f"{run.id}.zip"
            n = 0
            try:
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                    out.chmod(0o600)
                    for p in paths:
                        base = clean_path(p).rsplit("/", 1)[0]
                        for e in fs.walk(volume, p) or ():
                            run.check()
                            arc = e["p"][len(base) :].lstrip("/").replace("\\", "_")
                            when = time.localtime(max(315619200, min(e.get("t", 0) / 1e9, 4354819198)))[:6]
                            zi = zipfile.ZipInfo(arc + ("/" if e["k"] == "d" else ""), when)
                            zi.compress_type = zipfile.ZIP_DEFLATED
                            if e["k"] == "d":
                                z.writestr(zi, b"")
                            elif e["k"] == "f":
                                if shutil.disk_usage(self.spool).free < e["s"] * 2 + (1 << 30):
                                    raise EngineError("Not enough free space on the backup server for this download")
                                fs.download(volume, e["p"], tmp)
                                with open(tmp, "rb") as src, z.open(zi, "w", force_zip64=True) as dst:
                                    shutil.copyfileobj(src, dst, 1 << 20)
                                n += 1
                                run.bump(read=e["s"], done=e["s"])
                                run.now(f"{n} files packed, now {arc}")
                run.log(f"{n} files ready to download")
            except BaseException:
                out.unlink(missing_ok=True)
                raise
            finally:
                tmp.unlink(missing_ok=True)

        return self.start("files", f"Prepare files from {b['vm']}", user, work)

    def files_to_guest(self, sid: str, volume: str, paths: list[str], t: dict, user: str) -> int:
        """Copy files back into a running VM through VMware Tools, with no network path to it."""
        b = self.browser(sid, user)
        fs, creds = b["fs"], self._creds(t["creds"])
        dest = t["dest"].rstrip("/\\")
        if not dest and not t["dest"].startswith("/"):
            raise EngineError("Choose a destination folder")

        def work(run: Run) -> None:
            b["run"] = run.id
            vc = self.vcenter(t["vcenter"])
            vm = vc.vm(t["vm"])
            sep = "\\" if (vm.config.guestId or "").lower().startswith("win") else "/"
            tmp = self.spool / f"part-{run.id}"
            n = 0
            try:
                vc.guest_mkdir(vm, creds, dest or "/")
                for p in paths:
                    base = clean_path(p).rsplit("/", 1)[0]
                    for e in fs.walk(volume, p) or ():
                        run.check()
                        remote = dest + sep + e["p"][len(base) :].lstrip("/").replace("/", sep)
                        if e["k"] == "d":
                            vc.guest_mkdir(vm, creds, remote)
                        elif e["k"] == "f":
                            fs.download(volume, e["p"], tmp)
                            vc.guest_upload(vm, creds, tmp, remote, bool(t.get("overwrite")))
                            n += 1
                            run.bump(done=e["s"])
                            run.now(f"{n} files sent, now {remote}")
                        else:
                            run.log(f"Skipped {e['p']}: links and special files cannot be sent this way", "warning")
                run.log(f"{n} files restored into {vm.name}")
            finally:
                tmp.unlink(missing_ok=True)

        return self.start("files", f"Restore files into {t.get('vm_name', t['vm'])}", user, work)

    # ------------------------------------------------------------------ care of the repository

    def verify(self, rid: int, vm_key: str | None, pid: str | None, user: str) -> int:
        repo = self.repo(rid)

        def work(run: Run) -> None:
            run.stats["on"] = rid
            pts = [repo.load_point(vm_key, pid)] if vm_key and pid else []
            if not pts:
                newest: dict[str, dict] = {}
                for p in repo.list_points():
                    newest[p["vm_key"]] = p
                pts = list(newest.values())
            for n, p in enumerate(pts, 1):
                run.check()
                run.phase(f"Reading and checking every block of {p['vm_name']}", step=n, of=len(pts))
                with repo.lock.shared():
                    r = self._verified(run, repo, p)
                bad = r["errors"]
                run.stats["items"].append(
                    {"name": f"{p['vm_name']} {p['id']}", "status": "failed" if bad else "success",
                     "error": f"{len(bad)} damaged chunks: {bad[0]}" if bad else ""}
                )  # fmt: skip
                if bad:
                    self.db.x("INSERT OR REPLACE INTO force_full VALUES(?)", p["vm_key"])
                run.log(f"{p['vm_name']}: {r['chunks']} chunks checked, {len(bad)} damaged", "error" if bad else "info")

        return self.start("verify", "Verify backups", user, work)

    def maintain(self, rid: int, user: str) -> int:
        repo = self.repo(rid)
        nm = self.db.one("SELECT name FROM repos WHERE id=?", rid)["name"]

        def work(run: Run) -> None:
            run.stats["on"] = rid
            for sid, b in list(self.browsers.items()):
                if b["repo"] == rid and b["left"] and b.get("run") not in self.active:
                    # nobody is looking at these, and cleaning up needs them closed
                    self.close_browser(sid)
            try:
                r = repo.collect_garbage(progress=run.phase, tick=lambda n: run.bump(done=n), check=run.check)
            except RepositoryBusy as e:
                run.log(str(e), "warning")
                r = {"freed": 0, "packs_removed": 0, "packs_rewritten": 0}
            run.stats["freed"] = r["freed"]
            run.log(f"Freed {r['freed'] / 1e6:.1f} MB: {r['packs_removed']} packs removed, {r['packs_rewritten']} compacted")

        return self.start("maintenance", f"Clean up {nm}", user, work)

    # ------------------------------------------------------------------ scheduler

    def scheduler(self) -> None:
        while not self.stop.wait(15):
            try:
                self._tick(time.time())
            except Exception:  # noqa: BLE001 - the scheduler must survive anything
                traceback.print_exc()

    def _keep_signed_in(self, now: float) -> None:
        """vCenter ends a session that is quiet for half an hour, which a paused run or one large disk can be."""
        if self.active and now >= self._beat:
            self._beat = now + 300
            for vc in list(self._vc.values()):
                with contextlib.suppress(Exception):  # the run itself reports a vCenter that is away
                    _ = vc.si

    def busy(self) -> list[str]:
        """What an update would interrupt."""
        ids = list(self.active)
        out = [r["title"] for r in self.db.q("SELECT id,title FROM runs WHERE status IN ('queued','running')") if r["id"] in ids]
        return out + [f"{s.get('name', 'A VM')} is running from a backup" for s in list(instant.live.values())]

    def _tick(self, now: float) -> None:
        if update.running():
            return  # everything due starts right after the update
        self._reap_browsers()
        self._keep_signed_in(time.monotonic())
        self.agents.reap()
        offsite.tick(self, now)
        report.tick(self, now)
        goals.tick(self, now)
        directory.tick(self.db, now)
        vcenter_account.tick(self, now)
        self._leave(now)
        for f in self.spool.glob("*.zip"):
            if now - f.stat().st_mtime > 6 * 3600:
                f.unlink(missing_ok=True)
        for j in self.db.q("SELECT * FROM jobs WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=?", now):
            if naspower.repo_off(self.db, json.loads(j["spec"]).get("repo", 0)):
                continue  # its NAS is switched off for the night. It starts when that is back
            # Move the schedule on first. A run missed while the server was off starts once, now.
            nxt = next_run(json.loads(j["spec"]).get("schedule", {}), now)
            self.db.x("UPDATE jobs SET next_run=? WHERE id=?", nxt, j["id"])
            try:
                self.run_job(j["id"], "scheduler")
            except EngineError as e:
                print(f"Job {j['name']} did not start: {e}", flush=True)
        today = datetime.fromtimestamp(now)
        if today.hour == int(self.db.setting("maintenance_hour", 12)) and self.db.setting("maintained") != str(today.date()):
            self.db.set_setting("maintained", str(today.date()))
            self.db.x("DELETE FROM runlog WHERE ts<? OR (level='detail' AND ts<?)", now - 180 * 86400, now - 60 * 86400)
            self.db.x("DELETE FROM runs WHERE started<? AND id NOT IN (SELECT run FROM runlog)", now - 180 * 86400)
            for r in self.db.q("SELECT id FROM repos"):
                if naspower.repo_off(self.db, r["id"]):
                    print("Clean-up skipped: the NAS is switched off", flush=True)
                    continue
                try:
                    watch.save_settings(self, r["id"])
                    self.maintain(r["id"], "scheduler")
                    if today.weekday() == 6:
                        self.verify(r["id"], None, None, "scheduler")
                except (EngineError, RepositoryError) as e:
                    print(f"Maintenance skipped: {e}", flush=True)


# ---------------------------------------------------------------------- helpers


def blocks_in(areas: Iterable[tuple[int, int]], count: int) -> set[int]:
    out: set[int] = set()
    for start, length in areas:
        if length > 0:
            out.update(range(start // BLOCK_SIZE, min(count, (start + length - 1) // BLOCK_SIZE + 1)))
    return out


def _parallel(items: Iterable[int], fn: Callable[[int], None], workers: int, run: Run) -> None:
    it = iter(items)
    m = threading.Lock()
    failed = threading.Event()

    def loop() -> None:
        while not failed.is_set():
            run.check()
            with m:
                i = next(it, None)
            if i is None:
                return
            try:
                fn(i)
            except BaseException:
                failed.set()
                raise

    with ThreadPoolExecutor(max_workers=max(1, min(16, workers))) as ex:
        for f in [ex.submit(loop) for _ in range(max(1, min(16, workers)))]:
            f.result()


def copy_blocks(run: Run, dev: BlockDevice, m: BlockMap, todo: Iterable[int], sess: Session, workers: int,
                slow: Callable[[int, threading.Event], None] | None = None) -> None:  # fmt: skip
    def one(i: int) -> None:
        n = m.size_of(i)
        if slow:
            slow(n, run.cancel)
        data = dev.pread(n, i * BLOCK_SIZE)
        m[i] = HOLE if data == (ZERO if n == BLOCK_SIZE else bytes(n)) else sess.add(data)
        dev.drop_cache(i * BLOCK_SIZE, n)
        run.bump(read=n, done=n)

    _parallel(todo, one, workers, run)


def write_blocks(run: Run, r: DiskReader, dev: BlockDevice, todo: Iterable[int], compare: bool, workers: int = 4) -> None:
    """Write a backed-up disk to a device.

    With ``compare``, each block already on the device is hashed and matched against the block map,
    so unchanged data is never fetched, decrypted or written.
    """

    def one(i: int) -> None:
        n, off = r.map.size_of(i), i * BLOCK_SIZE
        want = r.map[i]
        if compare:
            now = dev.pread(n, off)
            same = now == (ZERO if n == BLOCK_SIZE else bytes(n)) if want == HOLE else r.repo.chunk_id(now) == want
            if same:
                run.bump(done=n)
                return
        dev.pwrite(r.block(i) or bytes(n), off)
        run.bump(written=n, done=n)

    _parallel(todo, one, workers, run)


def order_like(point: dict, made: list[Disk], config) -> list[Disk]:
    """Match new disks to backed-up ones by controller type, bus number and unit."""
    D = vim.vm.device
    bus = {}
    for c in config.hardware.device:
        if isinstance(c, D.VirtualController):
            fam = "scsi" if isinstance(c, D.VirtualSCSIController) else type(c).__name__
            bus[c.key] = (fam, c.busNumber)
    old = {c["key"]: c for c in point["config"]["controllers"]}
    out = []
    for d in point["disks"]:
        c = old.get(d["controller_key"])
        hits = [
            x for x in made
            if x.unit == d["unit"] and x.capacity == d["capacity"]
            and (c is None or bus[x.controller_key][1] == c["bus"])
            and (c is None or (bus[x.controller_key][0] == "scsi") == ("AHCI" not in c["type"] and "NVME" not in c["type"]))
        ]  # fmt: skip
        if len(hits) != 1:
            raise EngineError(f"Could not match {d['label']} on the new VM")
        out.append(hits[0])
    if len({x.key for x in out}) != len(out):
        raise EngineError("Could not match the disks on the new VM")
    return out


def locate(volumes: list[dict], want: str) -> list[tuple[str, str, str]]:
    """Turn C:\\Data or /var/lib into (volume, path inside it, display prefix), following mount points."""
    w = want.strip().replace("\\", "/")
    if len(w) >= 2 and w[1] == ":":
        drive = w[:2].upper()
        return [(v["id"], clean_path(w[2:]), f"/{drive}") for v in volumes if v["name"].upper() == drive]
    w = clean_path(w)
    mounts = [v for v in volumes if v["name"].startswith("/") and not v["name"].startswith("/dev/")]
    if not mounts and len(volumes) == 1:
        return [(volumes[0]["id"], w, "/")]
    out = []
    holder = max(
        (v for v in mounts if w == v["name"] or w.startswith(v["name"].rstrip("/") + "/")),
        key=lambda v: len(v["name"]), default=None,
    )  # fmt: skip
    if holder:
        out.append((holder["id"], clean_path(w[len(holder["name"].rstrip("/")) :]), holder["name"]))
    out += [(v["id"], "/", v["name"]) for v in mounts if v is not holder and v["name"].startswith(w.rstrip("/") + "/")]
    return out
