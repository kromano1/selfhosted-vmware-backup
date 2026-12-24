"""Backup, restore, verification, retention and scheduling."""

from __future__ import annotations

import contextlib
import json
import secrets
import shutil
import smtplib
import ssl
import threading
import time
import traceback
import urllib.request
import zipfile
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

from pyVmomi import vim, vmodl

from . import guestfs, instant, offsite, report, update, watch
from .agents import AgentHub
from .db import Database
from .devices import BlockDevice, LinuxDevices
from .guestfs import GuestFS, GuestFSError, clean_path
from .policy import keep_points, next_run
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


class EngineError(Exception):
    pass


class Cancelled(Exception):
    pass


class Run:
    """One unit of visible work, with a log and live progress."""

    def __init__(self, db: Database, rid: int):
        self.db, self.id = db, rid
        self.cancel = threading.Event()
        self.repo: int | None = None  # the repository a backup wrote to
        self.stats: dict = {"read": 0, "stored": 0, "total": 0, "done": 0, "items": []}
        self._m = threading.Lock()
        self._saved = 0.0
        self.pending: dict[str, int] = {}  # per VM, the disks still to come, whose size is not in the total yet
        self._marks: deque[tuple[float, int]] = deque([(time.monotonic(), 0)])  # how far the work was, over the last minute

    def log(self, text: str, level: str = "info") -> None:
        self.db.x("INSERT INTO runlog VALUES(?,?,?,?)", self.id, time.time(), level, text[:2000])

    def bump(self, **kw) -> None:
        with self._m:
            for k, v in kw.items():
                self.stats[k] = self.stats.get(k, 0) + v
            self._mark(time.monotonic())
            if time.monotonic() - self._saved < 1:
                return
            self._saved = time.monotonic()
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
        recent = next((m for m in marks if now - m[0] <= 10), marks[-1])
        if total <= 100 or now - marks[0][0] < 3 or not done:
            return {"speed": None, "left": None, "more": False}  # some work reports percent, and a first guess is a bad one
        speed = max(0, done - recent[1]) / max(1.0, now - recent[0])
        steady = max(0, done - marks[0][1]) / (now - marks[0][0])
        left = max(0, total - done) / steady if steady > 0 else None
        return {"speed": round(speed), "left": round(left) if left is not None else None, "more": any(list(self.pending.values()))}

    def save(self) -> None:
        with self._m:
            text = json.dumps(self.stats)
        self.db.x("UPDATE runs SET stats=? WHERE id=?", text, self.id)

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled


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
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="run")
        self.browsers: dict[str, dict] = {}
        self.stop = threading.Event()
        self.agents = AgentHub(self)
        self.pacer = Pacer(db)

    # ------------------------------------------------------------------ lookups

    def vcenter(self, vid: int) -> VCenter:
        with self._m:
            if vid not in self._vc:
                r = self.db.one("SELECT * FROM vcenters WHERE id=?", vid)
                if not r:
                    raise EngineError("vCenter not found")
                pw = self.db.unseal(r["password"], f"vcenter:{r['host']}")
                self._vc[vid] = self.vcenter_factory(r["host"], r["user"], pw, r["fingerprint"], r["port"])
            return self._vc[vid]

    def forget_vcenter(self, vid: int) -> None:
        with self._m:
            vc = self._vc.pop(vid, None)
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

    def repo(self, rid: int) -> Repository:
        with self._m:
            if rid not in self._repos:
                r = self.db.one("SELECT * FROM repos WHERE id=?", rid)
                if not r:
                    raise EngineError("Repository not found")
                pw = self.db.unseal(r["passphrase"], f"repo:{r['path']}")
                self._repos[rid] = Repository.open(r["path"], pw, self.state / "cache")
            repo = self._repos[rid]
            if not (repo.path / "vmbackup-repo.json").exists():
                raise EngineError(f"Repository folder {repo.path} is not available. Is the share mounted?")
            return repo

    def close_repo(self, rid: int) -> None:
        with self._m:
            r = self._repos.pop(rid, None)
            self._points.pop(rid, None)
        if r:
            r.close()

    def points(self, rid: int) -> list[dict]:
        """Restore point summaries, cached so that listing does not re-read every manifest."""
        repo = self.repo(rid)
        with self._m:
            cache = self._points.setdefault(rid, {})
            found = {(f.parent.name, f.stem) for f in (repo.path / "points").glob("*/*.vmbp") if f.name[0] != "."}
            for k in cache.keys() - found:
                del cache[k]
            for k in found - cache.keys():
                try:
                    p = repo.load_point(*k)
                    cache[k] = {x: v for x, v in p.items() if x not in ("disks", "file_index", "config")} | {
                        "disks": [{x: d[x] for x in ("label", "capacity")} for d in p.get("disks", [])],
                        "repo": rid,
                    }
                except (RepositoryError, ValueError) as e:
                    cache[k] = {
                        "vm_key": k[0], "id": k[1], "vm_name": "Unreadable", "created": 0, "kind": "damaged",
                        "error": str(e), "repo": rid, "disks": [],
                    }  # fmt: skip
            return sorted(cache.values(), key=lambda p: p["created"], reverse=True)

    def _vm_lock(self, key: str) -> threading.Lock:
        with self._m:
            return self._vm_locks.setdefault(key, threading.Lock())

    # ------------------------------------------------------------------ runs

    def start(self, kind: str, title: str, user: str, fn: Callable[[Run], None], job: int | None = None) -> int:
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
            run.save()
            self.db.x("UPDATE runs SET status=?, ended=?, error=? WHERE id=?", status, time.time(), error[:2000], rid)
            self.active.pop(rid, None)
            watch.syslog(self.db, f"run={rid} kind={kind} title={title!r} status={status}", 6 if status == "success" else 4)
            if kind in ("backup", "verify", "maintenance", "offsite"):
                self.notify(title, status, error, run)
            if kind == "backup" and run.repo:
                offsite.after_job(self, run.repo)

        self.pool.submit(body)
        return rid

    def notify(self, title: str, status: str, error: str, run: Run) -> None:
        cfg = self.db.setting("notify", {})
        if status == "success" and not cfg.get("on_success"):
            return
        lines = [f"{title}: {status}", error] + [
            f"- {i['name']}: {i['status']} {i.get('error', '')}" for i in run.stats["items"]
        ]
        try:
            self.send(f"{title}: {status}", status, "\n".join(x for x in lines if x))
        except Exception as e:  # noqa: BLE001 - a broken mail server must not fail a backup
            run.log(f"Notification failed: {e}", "warning")

    def send(self, title: str, status: str, text: str) -> list[str]:
        """Send a message to the webhook and by email, whichever is set up. Returns where it went."""
        cfg, sent = self.db.setting("notify", {}), []
        if url := cfg.get("webhook"):
            if not url.startswith(("https://", "http://")):
                raise ValueError("Webhook must be an http(s) address")
            # "text" is what Slack and Teams read, "content" is Discord's, which takes 2000 characters
            body = json.dumps({"title": title, "status": status, "text": text, "content": f"{title}\n{text}"[:1990]}).encode()
            req = urllib.request.Request(url, body, {"Content-Type": "application/json", "User-Agent": "VMware-Backup"})  # noqa: S310
            urllib.request.urlopen(req, timeout=15).close()  # noqa: S310 # nosec B310 - scheme checked above
            sent.append("the webhook")
        if cfg.get("smtp_host") and cfg.get("mail_to"):
            m = EmailMessage()
            m["Subject"] = f"[VMware Backup] {title}".replace("\n", " ")
            m["From"], m["To"] = cfg.get("mail_from") or cfg["mail_to"], cfg["mail_to"]
            m.set_content(text)
            with smtplib.SMTP(cfg["smtp_host"], int(cfg.get("smtp_port", 587)), timeout=20) as s:
                if cfg.get("smtp_tls", True):
                    s.starttls(context=ssl.create_default_context())
                if cfg.get("smtp_user"):
                    s.login(cfg["smtp_user"], self.db.unseal(bytes.fromhex(cfg["smtp_password"]), "smtp"))
                s.send_message(m)
            sent.append(cfg["mail_to"])
        return sent

    def external_run(self, kind: str, title: str, user: str) -> Run:
        """A run whose work happens elsewhere, such as in the guest agent."""
        if update.running():
            raise EngineError("The server is being updated. Try again in a few minutes.")
        rid = self.db.x("INSERT INTO runs(kind,title,status,started,user) VALUES(?,?,'running',?,?)",
                        kind, title, time.time(), user)  # fmt: skip
        run = self.active[rid] = Run(self.db, rid)
        return run

    def finish_run(self, run: Run, kind: str, title: str, error: str = "") -> None:
        run.save()
        status = "failed" if error else "success"
        self.db.x("UPDATE runs SET status=?, ended=?, error=? WHERE id=?", status, time.time(), error[:2000], run.id)
        self.active.pop(run.id, None)
        self.notify(title, status, error, run)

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
                except Exception:  # noqa: BLE001
                    if attempt == 4:
                        raise
                    time.sleep(3)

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
        return self.start("backup", title, user, lambda run: self._job(run, jid, j["name"], spec, only), jid)

    def select_vms(self, spec: dict) -> list:
        vms = self.vcenter(spec["vcenter"]).list_vms()
        proxy = self.proxy(spec["vcenter"])
        chosen = set(spec.get("vms", []))
        never = set(self.db.setting("exclusions", [])) | {r.get("uuid") for r in instant.replicas(self)}
        never |= {v.instance_uuid for v in vms if v.moref in {s["vm"] for s in instant.live.values()}}
        vms = [v for v in vms if v.instance_uuid not in never]
        if spec.get("select") == "all":
            out = [v for v in vms if v.instance_uuid not in chosen and not v.template]
        elif spec.get("select") == "tag":
            ids = set(self.vcenter(spec["vcenter"]).tagged().get(spec.get("tag", ""), []))
            out = [v for v in vms if v.moref in ids and not v.template]
        else:
            out = [v for v in vms if v.instance_uuid in chosen]
        return [v for v in out if v.moref != proxy._moId]

    def _job(self, run: Run, jid: int, name: str, spec: dict, only: str | None = None) -> None:
        repo = self.repo(spec["repo"])
        run.repo = spec["repo"]
        run.stats["repo"] = self.db.one("SELECT name FROM repos WHERE id=?", spec["repo"])["name"]
        if repo.usage()["free"] < 2 << 30:
            raise EngineError("Less than 2 GB is free in the repository")
        vms = [v for v in self.select_vms(spec) if only in (None, v.instance_uuid)]
        if spec.get("select", "list") == "list" and not only:
            for u in set(spec["vms"]) - {v.instance_uuid for v in vms}:
                nm = spec.get("names", {}).get(u, u)
                run.stats["items"].append({"name": nm, "status": "failed", "error": "VM not found in vCenter"})
        if not vms:
            raise EngineError("No VMs match this job")

        run.pending = {v.moref: 1 for v in vms}

        def one(info) -> None:
            item, before = {"name": info.name, "status": "running"}, run.stats["read"]
            run.stats["items"].append(item)
            if run.cancel.is_set():
                item["status"] = "cancelled"
                return
            try:
                with self._vm_lock(info.instance_uuid):
                    warn, point = self._backup_vm(run, jid, name, spec, info, repo)
                    item.update(status="warning" if warn else "success", error="; ".join(warn), point=point["id"],
                                stored=point["stored"], seconds=point["seconds"], consistency=point["consistency"],
                                incremental=point["incremental"],
                                size=point.get("size") or sum(d["capacity"] for d in point.get("disks", [])))  # fmt: skip
                    if int(spec.get("parallel", 1)) == 1:
                        item["read"] = run.stats["read"] - before
                    alert = watch.inspect(self, spec["repo"], point)
                    if alert:
                        item.update(status="warning", error="; ".join([*warn, alert]))
                        run.log(f"{info.name}: {alert}", "warning")
                    else:
                        # Keep every older point while something looks wrong.
                        self._apply_retention(run, spec["repo"], point["vm_key"], jid, spec.get("retention", {}))
                    if spec.get("replica") and point["kind"] == "image":
                        instant.sync_replica(self, run, spec["vcenter"], repo, point, spec["replica"])
                    if spec.get("copy_repo"):
                        dst = self.repo(spec["copy_repo"])
                        copy_point(repo, dst, point, self._immutable(spec))
                        self._apply_retention(run, spec["copy_repo"], point["vm_key"], jid, spec.get("retention", {}))
                        run.log(f"{info.name}: copied to the second repository")
            except Cancelled:
                item["status"] = "cancelled"
            except Exception as e:  # noqa: BLE001 - one VM's failure must not stop the others
                traceback.print_exc()
                item.update(status="failed", error=msg(e)[:1000])
                run.log(f"{info.name}: {msg(e)}", "error")
            finally:
                run.pending.pop(info.moref, None)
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
        if spec.get("boot_test") and spec.get("type", "image") == "image":
            for i in [i for i in run.stats["items"] if i.get("point")]:
                key = next(v.instance_uuid for v in vms if v.name == i["name"])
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

        started = time.time()
        pid = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
        row = self.db.x("INSERT INTO inflight(kind,vcenter,vm,data) VALUES('snapshot',?,?,'{}')", vid, vm._moId)
        snap = None
        detached = True
        try:
            snap, consistency = self._take_snapshot(run, vc, vm, SNAPSHOT_PREFIX + pid, spec.get("guest", {}), warn)
            run.log(f"{vm.name}: {consistency}-consistent snapshot created")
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
            point = {
                "id": pid, "vm_key": vm_key, "vm_name": vm.name, "moref": vm._moId, "vcenter": vc.host,
                "kind": spec.get("type", "image"), "created": started, "consistency": consistency, "job": jid,
                "job_name": jname, "guest": info.guest, "immutable_until": self._immutable(spec),
                "config": vc.describe(config, vm.network), "skipped": skipped,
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
                point["seconds"] = round(time.time() - started, 1)
                repo.save_point(point)
                run.bump(stored=sess.stored)
            run.log(f"{vm.name}: saved {point['id']} ({sess.stored / 1e6:.1f} MB new)")
            return warn, point
        finally:
            # Deleting a snapshot whose disk is still attached here would leave the VM needing
            # consolidation, so check for leftovers instead of assuming.
            left = self.db.one("SELECT COUNT(*) n FROM inflight WHERE kind='disk' AND vcenter=?", vid)["n"]
            if not detached and left and self._still_attached(vc, proxy, vm):
                run.log(f"{vm.name}: a disk is still attached to the backup server; its snapshot was kept", "error")
            else:
                for s in vc.own_snapshots(vm):
                    vc.remove_snapshot(s)
                self.db.x("DELETE FROM inflight WHERE id=?", row)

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
        if prev and (forced or (every and time.time() - prev.get("last_full", 0) > every * 86400 - 3600)):
            run.log(f"{vm.name}: reading every allocated block this time, to check against the stored copy")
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
            if len(todo):
                with self.attached(vid, proxy, d.file, d.uuid, d.capacity, False) as dev:
                    copy_blocks(run, dev, m, todo, sess, int(spec.get("workers", 4)), self.pacer.wait)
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
        keep = keep_points(pts, policy)
        for p in pts:
            if p["id"] not in keep and p.get("immutable_until", 0) <= time.time():
                with repo.lock.shared():
                    repo.delete_point(vm_key, p["id"])
                run.log(f"{p['vm_name']}: removed expired restore point {p['id']}")

    # ------------------------------------------------------------------ restore whole VMs

    def restore_vm(self, rid: int, vm_key: str, pid: str, vid: int, target: dict, user: str) -> int:
        repo = self.repo(rid)
        point = repo.load_point(vm_key, pid)
        if point["kind"] != "image":
            raise EngineError("Only image backups can restore a whole VM")
        name = target.get("name", "").strip()
        if not name or len(name) > 80 or any(c in name for c in "/\\%"):
            raise EngineError("Enter a valid name for the restored VM")
        if any(v.name == name for v in self.vcenter(vid).list_vms()):
            raise EngineError("A VM with that name already exists")

        def work(run: Run) -> None:
            vc = self.vcenter(vid)
            proxy = self.proxy(vid)
            with repo.lock.shared():
                run.log(f"Creating {name}")
                vm = vc.create_vm(point["config"], point["disks"], target)
                try:
                    made, _ = vc.disks(vm.config)
                    if len(made) != len(point["disks"]):
                        raise EngineError("The new VM does not have the expected disks")
                    # Controllers get new keys, so match by order within the created spec.
                    for src, dst in zip(point["disks"], order_like(point, made, vm.config), strict=True):
                        run.log(f"Writing {src['label']}")
                        r = DiskReader(repo, src)
                        todo = [i for i in range(r.map.blocks) if r.map[i] != HOLE]
                        run.bump(total=len(todo) * BLOCK_SIZE)
                        with self.attached(vid, proxy, dst.file, dst.uuid, dst.capacity, True) as dev:
                            write_blocks(run, r, dev, todo, compare=False)
                except BaseException:
                    run.log(f"The restore did not finish. {name} is incomplete; delete it in vCenter.", "error")
                    with contextlib.suppress(Exception):
                        vc.wait(vm.Rename_Task(f"{name} (incomplete restore)"[:80]))
                    raise
            if point["config"].get("tpm") and target.get("new_tpm"):
                vc.add_tpm(vm)
                run.log("Added a new virtual TPM. BitLocker will ask for its recovery key at first boot.", "warning")
            if point["config"].get("encrypted"):
                run.log("The restored VM is not encrypted. Apply an encryption storage policy in vCenter.", "warning")
            if target.get("power_on"):
                vc.power_on(vm)
            run.log(f"{name} is restored")

        return self.start("restore", f"Restore {point['vm_name']} as {name}", user, work)

    def restore_in_place(self, rid: int, vm_key: str, pid: str, vid: int, power_on: bool, user: str) -> int:
        """Roll an existing VM's disks back, writing only the blocks that differ."""
        repo = self.repo(rid)
        point = repo.load_point(vm_key, pid)
        if point["kind"] != "image":
            raise EngineError("Only image backups can restore a whole VM")
        info = next((v for v in self.vcenter(vid).list_vms() if v.instance_uuid == vm_key), None)
        if not info:
            raise EngineError("The original VM no longer exists. Restore it as a new VM instead.")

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
                    dst = next((d for d in now if d.uuid == src["uuid"] and d.capacity == src["capacity"]), None)
                    if not dst:
                        raise EngineError(f"{src['label']} was replaced or resized. Restore as a new VM instead.")
                    pairs.append((src, dst))
                # Prove every block is readable before changing anything.
                run.log("Checking the restore point before touching the VM")
                bad = repo.verify_point(point)["errors"]
                if bad:
                    raise EngineError(f"This restore point is damaged, so nothing was changed: {bad[0]}")
                run.log("Shutting the VM down")
                vc.power_off(vm)
                # Writes from here bypass the VM's own tracking, so its next backup must read everything.
                self.db.x("INSERT OR REPLACE INTO force_full VALUES(?)", vm_key)
                for src, dst in pairs:
                    run.log(f"Rolling back {src['label']}")
                    r = DiskReader(repo, src)
                    run.bump(total=src["capacity"])
                    with self.attached(vid, proxy, dst.file, dst.uuid, dst.capacity, True) as dev:
                        write_blocks(run, r, dev, range(r.map.blocks), compare=True)
                if power_on:
                    vc.power_on(vm)
                run.log(f"{vm.name} is rolled back")

        return self.start("restore", f"Roll back {point['vm_name']}", user, work)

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
        b = {"id": sid, "user": user, "point": pid, "vm": point["vm_name"], "vm_key": vm_key, "state": "opening",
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
            last = b["fs"].used if b["fs"] else b["at"]
            if b["state"] != "opening" and time.monotonic() - last > self.BROWSE_IDLE or b["left"] and time.monotonic() - b["left"] > 600:
                self.close_browser(sid)

    def archive(self, sid: str, volume: str, paths: list[str], user: str) -> int:
        """Pack chosen files and folders into a ZIP for download."""
        b = self.browser(sid, user)
        fs = b["fs"]

        def work(run: Run) -> None:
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
            pts = [repo.load_point(vm_key, pid)] if vm_key and pid else []
            if not pts:
                newest: dict[str, dict] = {}
                for p in repo.list_points():
                    newest[p["vm_key"]] = p
                pts = list(newest.values())
            for p in pts:
                run.check()
                with repo.lock.shared():
                    r = repo.verify_point(p)
                bad = r["errors"]
                run.bump(done=r["bytes"])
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
            for sid, b in list(self.browsers.items()):
                if b["repo"] == rid and b["left"]:  # nobody is looking at these, and cleaning up needs them closed
                    self.close_browser(sid)
            try:
                r = repo.collect_garbage()
            except RepositoryBusy as e:
                run.log(str(e), "warning")
                r = {"freed": 0, "packs_removed": 0, "packs_rewritten": 0}
            run.log(f"Freed {r['freed'] / 1e6:.1f} MB: {r['packs_removed']} packs removed, {r['packs_rewritten']} compacted")

        return self.start("maintenance", f"Clean up {nm}", user, work)

    # ------------------------------------------------------------------ scheduler

    def scheduler(self) -> None:
        while not self.stop.wait(15):
            try:
                self._tick(time.time())
            except Exception:  # noqa: BLE001 - the scheduler must survive anything
                traceback.print_exc()

    def busy(self) -> list[str]:
        """What an update would interrupt."""
        ids = list(self.active)
        out = [r["title"] for r in self.db.q("SELECT id,title FROM runs WHERE status IN ('queued','running')") if r["id"] in ids]
        return out + [f"{s.get('name', 'A VM')} is running from a backup" for s in list(instant.live.values())]

    def _tick(self, now: float) -> None:
        if update.running():
            return  # everything due starts right after the update
        self._reap_browsers()
        self.agents.reap()
        offsite.tick(self, now)
        report.tick(self, now)
        for f in self.spool.glob("*.zip"):
            if now - f.stat().st_mtime > 6 * 3600:
                f.unlink(missing_ok=True)
        for j in self.db.q("SELECT * FROM jobs WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=?", now):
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
            self.db.x("DELETE FROM runlog WHERE ts<?", now - 180 * 86400)
            self.db.x("DELETE FROM runs WHERE started<? AND id NOT IN (SELECT run FROM runlog)", now - 180 * 86400)
            for r in self.db.q("SELECT id FROM repos"):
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
