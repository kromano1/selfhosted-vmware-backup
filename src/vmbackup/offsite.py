"""Keep an automatic copy of a repository on another NAS.

The copy is made with rsync, either over SSH or to a mounted share. Files are already encrypted, so
the far side never needs the passphrase. The result is an ordinary repository that any server, or
the ``vmbackup recover`` command, can open.

Order matters. New data goes first and restore points last, so an interrupted copy never lists a
restore point it cannot restore. What disappears here stays there for the number of days that backups
are kept on that side, so it holds more history, and whoever empties this repository does not empty that one.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import re
import shutil
import subprocess
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

from . import goals
from .policy import next_run

MARKER = ".vmbackup-offsite"
GONE = ".deleted"
LISTED = re.compile(r"^-\S+\s+[\d,.]+ (\d{4}/\d\d/\d\d) \d\d:\d\d:\d\d (.+)$")
PATH = re.compile(r"^/[A-Za-z0-9._/@+-]{1,300}$")
HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$", re.I)
PROGRESS = re.compile(r"^\s*([\d,]+)\s+\d+%")


class OffsiteError(Exception):
    pass


class LinkDown(OffsiteError):
    """The connection failed, as it now and then does over the internet. Worth trying again."""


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
    if not PATH.match(cfg["path"]) or ".." in cfg["path"].split("/") or cfg["path"].count("/") < 2:
        raise OffsiteError("Enter a full folder path, such as /mnt/tank/backup-store-offsite")
    if cfg["kind"] == "ssh":
        if not HOST.match(cfg["host"]) or not USER.match(cfg["user"]):
            raise OffsiteError("Enter the NAS address and an SSH user name")
        if not re.fullmatch(r"[a-z0-9@.-]+ [A-Za-z0-9+/=]+", cfg["host_key"]):
            raise OffsiteError("Read and confirm the NAS's SSH key first")


class Target:
    """Runs rsync against one destination, with a fixed argument list and never a shell."""

    def __init__(self, engine, repo_id: str, cfg: dict):
        check_config(cfg)
        self.cfg = cfg
        # No --protect-args: rrsync refuses it, and PATH already limits what a path can contain.
        self.base = [_tool("rsync"), "--timeout=120"]
        root = cfg["path"].rstrip("/")
        if cfg["kind"] == "ssh":
            d = _dir(engine)
            public_key(engine)
            known = d / f"known_hosts-{repo_id}"
            name = cfg["host"] if cfg["port"] == 22 else f"[{cfg['host']}]:{cfg['port']}"
            known.write_text(f"{name} {cfg['host_key']}\n")
            ssh = [_tool("ssh"), "-p", str(cfg["port"]), "-i", str(d / "id_ed25519"), "-o", "BatchMode=yes",
                   "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known}",
                   "-o", "GlobalKnownHostsFile=/dev/null", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
                   "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-F", "/dev/null"]  # fmt: skip
            if any(" " in a for a in ssh if a.startswith("/")):
                raise OffsiteError("The server's state folder cannot contain spaces")
            self.base += ["-e", " ".join(ssh)]
            root = f"{cfg['user']}@{cfg['host']}:{root}"
        self.root = root
        self.dest = f"{root}/{repo_id}"

    def run(self, args: list[str], src: str, dst: str | None, tick=None, check=None) -> str:
        cmd = [*self.base, *args, src] + ([dst] if dst else [])
        with tempfile.TemporaryFile("w+") as err:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, bufsize=1)
            out: list[str] = []
            try:
                for ln in p.stdout:
                    m = PROGRESS.match(ln) if tick else None
                    if m:
                        tick(int(m[1].replace(",", "")))
                    elif len(out) < 200000:
                        out.append(ln)
                    if check:
                        check()
                p.wait()
            except BaseException:
                p.terminate()
                p.wait()
                raise
            err.seek(0)
            text = err.read().strip()
        if p.returncode not in (0, 24):  # 24: a file vanished while copying, which clean-up can cause
            dropped = p.returncode in (10, 12, 30, 35, 255) and "Permission denied (" not in text and "key verification failed" not in text
            raise (LinkDown if dropped else OffsiteError)(self.explain(p.returncode, text))
        return "".join(out)

    def explain(self, code: int, text: str) -> str:
        last = text.splitlines()[-1] if text else f"rsync ended with code {code}"
        if "Host key verification failed" in text:
            return "The NAS's SSH key has changed. If you did not change it, someone may be intercepting the connection."
        if "Permission denied (" in text:
            return "The NAS refused this server's SSH key. Add the public key to that user on the NAS."
        if code in (10, 12, 30, 35, 255):
            return f"The connection to the NAS failed or dropped. The next run carries on from here. ({last[:200]})"
        if "No space left" in text:
            return "The offsite NAS is full"
        return f"Offsite copy failed: {last[:300]}"


def prepare(engine, repo, cfg: dict) -> None:
    """Prove that the destination works, and leave a marker there."""
    if cfg["kind"] == "folder":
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


def mirror(engine, run, repo, cfg: dict) -> None:
    t = Target(engine, repo.id, cfg)
    # A missing marker means the share is not mounted. Copying anyway would fill the local disk.
    try:
        t.run(["--list-only"], f"{t.dest}/{MARKER}", None, check=run.check)
    except LinkDown:
        raise
    except OffsiteError as e:
        raise OffsiteError(f"The offsite folder is not ready: {e}") from e
    if not (repo.path / "vmbackup-repo.json").exists():
        raise OffsiteError("The repository itself is not available")
    copy = ["-rt", "--omit-dir-times", "--partial-dir=.partial", "--info=progress2,name0", "--no-inc-recursive",
            "--exclude=.*.tmp", "--exclude=.partial", "--chmod=D700,F600"]  # fmt: skip
    deep = f"offsite_repair:{repo.id}"
    if engine.db.setting(deep):
        copy.append("--checksum")  # a check found damage, which size and date alone would not reveal
    if cfg.get("mbit"):
        copy.append(f"--bwlimit={int(cfg['mbit']) * 1000 // 8}K")
    sent = 0
    with repo.lock.shared():  # clean-up here cannot remove packs while they are being copied
        run.now("Comparing both sides to see what is new")
        used = _news(t, copy, repo) if "--checksum" not in copy else repo.usage()["used"]
        run.bump(total=used)
        for part in ("vmbackup-repo.json", "packs/", "settings/", "points/"):
            src = repo.path / part
            if not src.exists():
                continue
            seen = [0]

            def tick(n: int, seen=seen) -> None:
                run.bump(done=max(0, n - seen[0]))
                seen[0] = max(seen[0], n)

            run.now({"packs/": "Copying backup data", "settings/": "Copying the server's settings",
                     "points/": "Copying the list of restore points"}.get(part, "Copying"))  # fmt: skip
            t.run(copy, f"{src}{'/' if part.endswith('/') else ''}", f"{t.dest}/{part}", tick, run.check)
            sent += seen[0]
        engine.db.set_setting(deep, False)
        run.now("Removing what has been kept there long enough")
        keep, hold = goals.remote_days(engine.db, cfg)
        extra, removed = _expire(engine, t, repo, keep, hold, run)
    purged = _purge(t, int(cfg.get("keep_deleted_days", 30)), run)  # set aside by version 1.3 and older
    run.log(f"Offsite copy finished: {sent / 1e6:.1f} MB sent, {removed + purged} expired files removed there, "
            f"{extra} kept there that are gone here")  # fmt: skip


def _expire(engine, t: Target, repo, keep: int, hold: int, run) -> tuple[int, int]:
    """Remove what is gone here and old enough there. Returns how many such files stay, and how many were removed.

    A restore point goes when it is old enough. The data files it needs are not known here any more, but each of them
    disappeared here after the restore point was made. So a data file that waits for the full time from its own
    disappearance always outlives every restore point that needs it.
    """
    key, today, stay, done = f"offsite_gone:{repo.id}", date.today(), 0, 0
    before, after = engine.db.setting(key) or {}, {}
    listed = _listing(t, ("points", "packs", "settings"), run)
    if listed["packs"] and not any(f.is_file() for f in (repo.path / "packs").rglob("*")):
        run.log("There are no backups here any more, so nothing was removed from the offsite copy")
        return sum(map(len, listed.values())), 0
    for part, there in listed.items():
        here = {str(f.relative_to(repo.path / part)) for f in (repo.path / part).rglob("*") if f.is_file()}
        due = []
        for name, made in there.items():
            if name in here:
                continue
            gone = date.fromisoformat(before.get(f"{part}/{name}", today.isoformat()))
            age, away = (today - made).days, (today - gone).days
            if (age >= keep and away >= hold) if part == "points" else away >= max(keep, hold):
                due.append(name)
            else:
                after[f"{part}/{name}"] = gone.isoformat()
        stay += len(there.keys() - here) - len(due)
        if due:
            done += _delete(t, repo.path / part, part, due, run)
    engine.db.set_setting(key, after)
    return stay, done


def _listing(t: Target, parts: tuple[str, ...], run) -> dict[str, dict[str, date]]:
    """The files there, by part, with their dates. Asked for in one go: a part that was never copied is then no error."""
    only = [f"--include=/{p}/***" for p in parts]
    text = t.run(["-r", "--list-only", "--exclude=.partial", "--exclude=.*.tmp", *only, "--exclude=*"], f"{t.dest}/", None,
                 check=run.check)  # fmt: skip
    out: dict[str, dict[str, date]] = {p: {} for p in parts}
    for ln in text.splitlines():
        if (m := LISTED.match(ln)) and "/" in m[2]:
            part, name = m[2].split("/", 1)
            out[part][name] = date.fromisoformat(m[1].replace("/", "-"))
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


def _news(t: Target, copy: list[str], repo) -> int:
    """How much is not on the other side yet. Without this the bar would count what is already there."""
    ask = [a for a in copy if not a.startswith("--info")] + ["--dry-run", "--stats"]
    try:
        out = t.run([*ask, "--exclude=lock"], f"{repo.path}/", f"{t.dest}/")
        m = re.search(r"Total transferred file size: ([\d,.]+)", out)
        return max(1, int(re.sub(r"\D", "", m[1])))
    except (OffsiteError, TypeError):
        return repo.usage()["used"]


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


def compare(engine, run, repo, cfg: dict) -> None:
    """Read every file on both sides and report any difference. Slow on purpose."""
    t = Target(engine, repo.id, cfg)
    run.now("Reading every file on both sides. This takes as long as a full copy.")
    with repo.lock.shared():
        out = t.run(["-r", "--checksum", "--dry-run", "--itemize-changes", "--exclude=.*.tmp", "--exclude=lock"],
                    f"{repo.path}/", f"{t.dest}/", check=run.check)  # fmt: skip
    bad = [ln.split(None, 1)[1] for ln in out.splitlines() if ln.startswith("<f") or ln.startswith(">f")]
    if bad:
        engine.db.set_setting(f"offsite_repair:{repo.id}", True)
        raise OffsiteError(f"{len(bad)} files are missing or different on the offsite NAS, such as {bad[0].strip()}. "
                           "The next copy replaces them.")  # fmt: skip
    run.log("Every file on the offsite NAS matches")


# ---------------------------------------------------------------------- when to run


def start(engine, rid: int, user: str, deep: bool = False) -> int:
    cfg = engine.db.setting(f"offsite:{rid}")
    if not cfg or not cfg.get("enabled"):
        raise OffsiteError("The offsite copy is turned off")
    key = f"offsite_state:{rid}"
    state = engine.db.setting(key) or {}
    if state.get("run") in engine.active:
        raise OffsiteError("The offsite copy is already running")
    repo = engine.repo(rid)
    name = engine.db.one("SELECT name FROM repos WHERE id=?", rid)["name"]

    def work(run) -> None:
        if deep:
            _persist(run, lambda: compare(engine, run, repo, cfg))
            return
        _persist(run, lambda: mirror(engine, run, repo, cfg))
        engine.db.set_setting(key, {**(engine.db.setting(key) or {}), "done": time.time()})

    r = engine.start("offsite", f"{'Check' if deep else 'Copy'} {name} offsite", user, work)
    engine.db.set_setting(key, {**state, "run": r})
    return r


def _persist(run, copy) -> None:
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
            if run.cancel.wait(wait * 60):
                run.check()


def after_job(engine, rid: int) -> None:
    """Copy as soon as a job has finished, if that is what was chosen."""
    cfg = engine.db.setting(f"offsite:{rid}") or {}
    if cfg.get("enabled") and cfg.get("when") == "after":
        with contextlib.suppress(OffsiteError):
            start(engine, rid, "scheduler")


def tick(engine, now: float) -> None:
    for r in engine.db.q("SELECT id FROM repos"):
        cfg = engine.db.setting(f"offsite:{r['id']}") or {}
        if not cfg.get("enabled"):
            continue
        key = f"offsite_next:{r['id']}"
        due = engine.db.setting(key)
        if due and due <= now:
            engine.db.set_setting(key, first(cfg, now))
            try:
                start(engine, r["id"], "scheduler")
            except Exception as e:  # noqa: BLE001 - the scheduler must carry on
                print(f"Offsite copy did not start: {e}", flush=True)


def first(cfg: dict, now: float) -> float | None:
    return next_run({"type": "daily", "time": cfg["time"], "days": cfg.get("days", [])}, now) if cfg["when"] == "daily" else None


def status(engine, rid: int) -> dict:
    cfg = engine.db.setting(f"offsite:{rid}") or {}
    st = engine.db.setting(f"offsite_state:{rid}") or {}
    last = engine.db.one("SELECT id,status,error,started,ended FROM runs WHERE id=?", st["run"]) if st.get("run") else None
    return {**cfg, "keep": goals.remote_days(engine.db, cfg)[0], "last": last, "done": st.get("done"),
            "next": engine.db.setting(f"offsite_next:{rid}")}  # fmt: skip

