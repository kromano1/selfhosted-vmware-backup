"""Browse and read files inside disks through an isolated libguestfs process."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from .nbd import NBDServer, Source

HELPER = Path(__file__).with_name("guestfs_helper.py")
VOLUME = re.compile(r"^[A-Za-z0-9/_.:@+-]{1,255}$")
ENV_KEEP = ("PATH", "LANG", "LIBGUESTFS_PATH", "LIBGUESTFS_BACKEND", "LIBGUESTFS_BACKEND_SETTINGS")


class GuestFSError(Exception):
    pass


def clean_path(p: str) -> str:
    """Normalise to an absolute path with no traversal."""
    if "\0" in p or len(p) > 4096:
        raise GuestFSError("Invalid path")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if ".." in parts:
        raise GuestFSError("Invalid path")
    return "/" + "/".join(parts)


def fast() -> bool:
    """Whether this machine can run the small VM that reads disks at full speed."""
    return os.access("/dev/kvm", os.R_OK | os.W_OK)


def _python() -> str:
    for p in (os.environ.get("VMBACKUP_GUESTFS_PYTHON"), "/usr/bin/python3", "/usr/bin/python3.12"):
        if p and Path(p).exists():
            r = subprocess.run([p, "-I", "-c", "import guestfs"], capture_output=True)  # noqa: S603
            if r.returncode == 0:
                return p
    raise GuestFSError("libguestfs is not installed (apt install python3-guestfs)")


class GuestFS:
    def __init__(self, sources: list[Source], work: Path, quick: bool = False):
        """``quick`` names the volumes by a short look instead of a full inspection."""
        work.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.dir = Path(tempfile.mkdtemp(prefix="gfs-", dir=work))
        self._lock = threading.Lock()
        self.used = time.monotonic()
        self.servers: list[NBDServer] = []
        self.proc: subprocess.Popen | None = None
        try:
            for i, s in enumerate(sources):
                self.servers.append(NBDServer(s, str(self.dir / f"{i}.sock")))
            env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
            env.setdefault("LIBGUESTFS_BACKEND", "direct")
            env["TMPDIR"] = env["LIBGUESTFS_TMPDIR"] = env["HOME"] = str(self.dir)
            env["LIBGUESTFS_CACHEDIR"] = str(work)
            self.proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                [_python(), "-I", str(HELPER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, env=env, start_new_session=True,
            )  # fmt: skip
            info = self._call("open", timeout=1200, sockets=[s.path for s in self.servers], quick=quick, cpus=min(4, os.cpu_count() or 1))
            self.os: str = info["os"]
            self.volumes: list[dict] = info["volumes"]
        except BaseException:
            self.close()
            raise

    def _call(self, op: str, timeout: float = 1800, **kw):
        with self._lock:
            if not self.proc or self.proc.poll() is not None:
                raise GuestFSError("The file browser has stopped; open the restore point again")
            self.used = time.monotonic()
            before = sum(s.errors for s in self.servers)
            timer = threading.Timer(timeout, self.proc.kill)
            timer.start()
            try:
                self.proc.stdin.write(json.dumps({"op": op, **kw}) + "\n")
                self.proc.stdin.flush()
                line = self.proc.stdout.readline()
            except OSError as e:
                raise GuestFSError("The file browser stopped unexpectedly") from e
            finally:
                timer.cancel()
            self.used = time.monotonic()
            if not line:
                raise GuestFSError("The file browser stopped unexpectedly")
            r = json.loads(line)
            if sum(s.errors for s in self.servers) != before:
                raise GuestFSError("Backup data could not be read: " + self.servers[0].last_error)
            if "error" in r:
                raise GuestFSError(r["error"])
            return r["ok"]

    def _vol(self, v: str) -> str:
        if v not in {x["id"] for x in self.volumes} or not VOLUME.match(v):
            raise GuestFSError("Unknown volume")
        return v

    def ls(self, volume: str, path: str) -> list[dict]:
        return self._call("ls", volume=self._vol(volume), path=clean_path(path))

    def walk(self, volume: str, path: str) -> Iterator[dict] | None:
        out = self.dir / f"walk-{time.monotonic_ns()}"
        if self._call("walk", timeout=6 * 3600, volume=self._vol(volume), path=clean_path(path), out=str(out)) is None:
            return None

        def rows():
            try:
                with open(out) as f:
                    for ln in f:
                        yield json.loads(ln)
            finally:
                out.unlink(missing_ok=True)

        return rows()

    def download(self, volume: str, path: str, dest: Path) -> None:
        self._call("download", timeout=6 * 3600, volume=self._vol(volume), path=clean_path(path), out=str(dest))

    def part(self, volume: str, path: str, dest: Path, limit: int, tail: bool = False) -> int:
        """Put the first (or last) ``limit`` bytes of a file into ``dest``. Returns the size of the whole file."""
        return self._call("part", timeout=300, volume=self._vol(volume), path=clean_path(path), out=str(dest), limit=limit, tail=tail)

    def close(self) -> None:
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(20)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait()
        for s in self.servers:
            s.close()
        shutil.rmtree(self.dir, ignore_errors=True)
