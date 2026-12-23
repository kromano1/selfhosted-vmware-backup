#!/usr/bin/python3 -I
"""Installs new versions of Selfhosted VMware Backup. Runs as root, apart from the web console.

The console has no root rights, so it cannot install anything itself. It can only ask, over a local socket, for a check or
for one version by number. Where versions come from, and whose signature they need, is in files only root can change:

  /etc/vmbackup/update.json       {"repo": "https://...", "require_signature": true}
  /etc/vmbackup/release-signers   SSH public keys allowed to sign releases
  /etc/vmbackup/update-key        read-only deploy key, for a private repository

Only the Python standard library is used.
"""

import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

ETC = Path("/etc/vmbackup")
OPT = Path("/opt/vmbackup")
WORK = Path("/var/lib/vmbackup-update")
APP = "VMwareBackup.exe"
VERSION = re.compile(r"v(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
APP_LIMIT = 400 << 20


class UpdateError(Exception):
    """A problem worth showing to the administrator as it is."""


def number(v: str) -> tuple[int, ...]:
    m = VERSION.fullmatch("v" + v.removeprefix("v"))
    if not m:
        raise UpdateError("That is not a version number")
    return tuple(int(x) for x in m.groups())


def current() -> str:
    try:
        return (OPT / "current/VERSION").read_text().strip()
    except OSError:
        raise UpdateError("The server is not installed. Run deploy/install.sh first.") from None


def config() -> dict:
    try:
        c = json.loads((ETC / "update.json").read_text())
    except (OSError, ValueError):
        raise UpdateError("Updates are not set up. Run deploy/install.sh again.") from None
    return {"require_signature": True, **c}


def signers() -> bool:
    f = ETC / "release-signers"
    return f.exists() and any(x.strip() and not x.startswith("#") for x in f.read_text().splitlines())


# ---------------------------------------------------------------------- what the console sees


class Status:
    """A small file the console reads. It is touched every few seconds during an install, so a crash shows."""

    def __init__(self):
        self.path = WORK / "status.json"
        self.lock = threading.Lock()
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {"state": "idle"}

    def set(self, **kw) -> None:
        with self.lock:
            self.data.update(kw)
            tmp = self.path.with_suffix(".new")
            tmp.write_text(json.dumps(self.data))
            tmp.chmod(0o644)
            tmp.replace(self.path)


@contextlib.contextmanager
def only_one():
    with open("/run/vmbackup-update.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpdateError("An update or a check is already running") from None
        yield


# ---------------------------------------------------------------------- git


def git(*args: str, check: bool = True, timeout: int = 300, at: Path | None = None) -> subprocess.CompletedProcess:
    ssh = f"ssh -F none -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile={ETC}/known-hosts -o ConnectTimeout=20"
    if (ETC / "update-key").exists():
        ssh += f" -o IdentitiesOnly=yes -i {ETC}/update-key"
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": ssh}  # fmt: skip
    env |= {k: v for k, v in os.environ.items() if k.lower() in ("https_proxy", "no_proxy")}
    # A path on this server is allowed only because root wrote it in update.json.
    local = "always" if str(config()["repo"]).startswith("/") else "never"
    safe = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-c", "protocol.ssh.allow=always",
            "-c", f"protocol.file.allow={local}", "-c", "core.hooksPath=/dev/null", "-c", "transfer.fsckObjects=true",
            "-c", "safe.directory=*", "-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={ETC}/release-signers",
            "-c", "gpg.minTrustLevel=fully"]  # fmt: skip
    try:
        r = subprocess.run(["git", *safe, "-C", str(at or WORK / "repo.git"), *args], env=env, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UpdateError("The repository took too long to answer") from None
    if check and r.returncode:
        why = r.stderr.decode(errors="replace").strip().splitlines()
        raise UpdateError(f"git {args[0]} failed: {why[-1] if why else 'no reason given'}")
    return r


def fetch() -> None:
    repo = config()["repo"]
    if not (WORK / "repo.git/HEAD").exists():
        (WORK / "repo.git").mkdir(mode=0o700, exist_ok=True)
        git("init", "-q", "--bare")
    r = git("fetch", "-q", "--force", "--prune", "--no-tags", "--no-recurse-submodules", "--end-of-options", repo,
            "+refs/tags/v*:refs/tags/v*", check=False)  # fmt: skip
    if r.returncode:
        why = r.stderr.decode(errors="replace").strip()
        if any(s in why for s in ("could not read Username", "Permission denied", "not found", "Authentication failed")):
            raise UpdateError("GitHub refused access. A private repository needs a read-only deploy key. See docs/updates.md.")
        raise UpdateError(f"Cannot reach the repository. {(why.splitlines() or ['No reason given'])[-1]}")


def show(ref: str) -> str:
    return git("cat-file", "blob", ref).stdout.decode(errors="replace")


def inspect(name: str) -> dict:
    """Prove that one tag is a release we may install. Everything after this uses hashes, not names."""
    c = config()
    tag = git("rev-parse", "--verify", "--end-of-options", f"refs/tags/{name}").stdout.decode().strip()
    kind = git("cat-file", "-t", tag).stdout.decode().strip()
    message, by = "", ""
    if kind == "tag":
        head, _, message = git("cat-file", "tag", tag).stdout.decode(errors="replace").partition("\n\n")
        # The name inside the signed text must match. Otherwise an old signed release could be passed off as a new one.
        if f"\ntag {name}\n" not in f"\n{head}\n":
            raise UpdateError(f"{name} is a renamed copy of another release")
    if c["require_signature"]:
        if not signers():
            raise UpdateError("No release key is trusted yet. See docs/updates.md.")
        if kind != "tag":
            raise UpdateError(f"{name} is not signed")
        r = git("verify-tag", "--raw", tag, check=False)
        text = (r.stderr + r.stdout).decode(errors="replace")
        m = re.search(r'Good "git" signature for (.+?) with (\S+ key SHA256:\S+)', text)
        if r.returncode or not m:
            raise UpdateError(f"{name} is not signed with a key this server trusts")
        by = f"{m[1]} ({m[2]})"
    commit = git("rev-parse", "--verify", "--end-of-options", f"{tag}^{{commit}}").stdout.decode().strip()
    found = re.search(r'^version = "(.+?)"$', show(f"{commit}:pyproject.toml"), re.M)
    if not found or found[1] != name[1:]:
        raise UpdateError(f"{name} does not contain version {name[1:]}")
    app = re.search(rf"^sha256 ([0-9a-f]{{64}})  {re.escape(APP)}$", message, re.M)
    return {"version": name[1:], "commit": commit, "signed_by": by, "app": app[1] if app else ""}


def notes(commit: str, old: str, new: str) -> list[dict]:
    """The parts of CHANGELOG.md between the installed version and the new one."""
    r = git("cat-file", "blob", f"{commit}:CHANGELOG.md", check=False)
    out = []
    for part in re.split(r"^## ", r.stdout.decode(errors="replace"), flags=re.M)[1:]:
        title, _, body = part.partition("\n")
        v = title.split()[0].strip("[]")
        if VERSION.fullmatch("v" + v) and number(old) < number(v) <= number(new):
            out.append({"version": v, "changes": [re.sub(r"\s+", " ", x).strip() for x in re.split(r"^- ", body, flags=re.M)[1:]]})
    return out[:20]


def newest() -> tuple[dict | None, list[str]]:
    """The newest release that passes every check, and why any newer ones did not."""
    have, refused = number(current()), []
    names = git("for-each-ref", "--format=%(refname:strip=2)", "refs/tags/v*").stdout.decode().split()
    for name in sorted((n for n in names if VERSION.fullmatch(n) and number(n) > have), key=number, reverse=True)[:20]:
        try:
            return inspect(name), refused
        except UpdateError as e:
            refused.append(str(e))
    return None, refused


# ---------------------------------------------------------------------- the three things it can do


def check(status: Status) -> None:
    c = config()
    try:
        fetch()
        r, refused = newest()
        found = r and {"version": r["version"], "signed_by": r["signed_by"], "notes": notes(r["commit"], current(), r["version"])}
        status.set(checked=time.time(), problem="", available=found, refused=refused[:3], signed=c["require_signature"],
                   ready=signers() or not c["require_signature"], repo=c["repo"])  # fmt: skip
        fetch_app()
    except UpdateError as e:
        status.set(checked=time.time(), problem=str(e), repo=c["repo"], signed=c["require_signature"],
                   ready=signers() or not c["require_signature"])  # fmt: skip
        raise


def fetch_app() -> None:
    """Keep a copy of the matching Windows app, so the PCs that use it need no access to GitHub.

    It comes over git, like the code, because a read-only deploy key reaches nothing else in a private repository.
    """
    v, home = current(), OPT / "current"
    if (home / APP).exists() or git("rev-parse", "-q", "--verify", f"refs/tags/v{v}", check=False).returncode:
        return
    part, box = home / f"{APP}.part", WORK / "app.git"
    try:
        want = inspect(f"v{v}")["app"]
        if not want:
            return
        shutil.rmtree(box, ignore_errors=True)
        box.mkdir(mode=0o700)
        git("init", "-q", "--bare", at=box)
        ref = "+refs/app/windows:refs/app/windows"
        git("fetch", "-q", "--depth=1", "--no-tags", "--end-of-options", config()["repo"], ref, at=box, timeout=1200)
        if int(git("cat-file", "-s", f"refs/app/windows:{APP}", at=box).stdout) > APP_LIMIT:
            raise UpdateError("The Windows app is too large")
        data = git("cat-file", "blob", f"refs/app/windows:{APP}", at=box).stdout
        if hashlib.sha256(data).hexdigest() != want:
            raise UpdateError(f"the copy on GitHub is not the one that belongs to version {v}")
        part.write_bytes(data)
        part.chmod(0o644)
        part.replace(home / APP)
        print(f"Windows app {v} is ready", flush=True)
    except (UpdateError, OSError) as e:
        print(f"No Windows app: {e}", flush=True)
    finally:
        part.unlink(missing_ok=True)
        shutil.rmtree(box, ignore_errors=True)


def install(status: Status, version: str) -> None:
    old = current()
    status.set(state="installing", version=version, previous=old, step="Checking the release", error="", log=[], started=time.time())
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(5):
            status.set(beat=time.time())

    status.set(beat=time.time())
    threading.Thread(target=beat, daemon=True).start()
    try:
        fetch()
        if number(version) <= number(old):
            raise UpdateError(f"Version {old} is installed. Going back to an older one is not allowed.")
        r = inspect(f"v{version.removeprefix('v')}")
        src = WORK / "source"
        shutil.rmtree(src, ignore_errors=True)
        src.mkdir(mode=0o700)
        with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", r["commit"]).stdout)) as t:
            t.extractall(src, filter="data")
        run_installer(status, src)
        shutil.rmtree(src, ignore_errors=True)
        status.set(state="done", step="", available=None, finished=time.time())
        fetch_app()
    except Exception as e:
        why = str(e) if isinstance(e, UpdateError) else f"{type(e).__name__}: {e}"
        status.set(state="failed", step="", finished=time.time(), error=why)
        raise
    finally:
        stop.set()


def run_installer(status: Status, src: Path) -> None:
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "HOME": "/root", "VMBACKUP_UPDATE": "1"}
    env |= {k: v for k, v in os.environ.items() if k.lower() in ("https_proxy", "http_proxy", "no_proxy") or k == "VMBACKUP_TEST_INSTALL"}
    lines, last = [], ""
    with open(WORK / "install.log", "w") as log:
        os.fchmod(log.fileno(), 0o600)
        with subprocess.Popen(["bash", str(src / "deploy/install.sh")], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, env=env, cwd=src, text=True, errors="replace") as p:  # fmt: skip
            for line in p.stdout:
                log.write(line)
                log.flush()
                if not (line := line.strip()):
                    continue
                lines = [*lines[-60:], line[:300]]
                if line.startswith("Error: "):
                    last = line[7:]
                if line.startswith("== "):
                    status.set(step=line[3:], log=lines)
    if p.returncode:
        status.set(log=lines)
        raise UpdateError(last or f"The installer stopped. {lines[-1] if lines else ''}")


# ---------------------------------------------------------------------- ways in


def serve_socket() -> None:
    """One request from the console, handed over by systemd as standard input."""
    s = socket.socket(fileno=os.dup(0))
    s.settimeout(10)

    def answer(**kw) -> None:
        with contextlib.suppress(OSError):
            s.sendall(json.dumps(kw).encode() + b"\n")
            s.shutdown(socket.SHUT_WR)

    try:
        data = b""
        while not data.endswith(b"\n") and len(data) < 1024 and (more := s.recv(1024)):
            data += more
        req = json.loads(data)
        op, version = req["op"], str(req.get("version", ""))
        if op not in ("check", "install"):
            raise ValueError("unknown request")
        if op == "install":
            number(version)
    except (OSError, ValueError, KeyError, TypeError, UpdateError):
        return answer(error="Bad request")
    try:
        with only_one():
            status = Status()
            if op == "check":
                check(status)
                answer(ok=True)
            else:
                answer(ok=True)
                install(status, version)
    except UpdateError as e:
        print(f"{op} failed: {e}", flush=True)
        answer(error=str(e))


def trust(key: str) -> None:
    m = re.fullmatch(r"(ssh-ed25519|sk-ssh-ed25519@openssh\.com|ecdsa-sha2-nistp256) ([A-Za-z0-9+/=]{40,400})(?: .*)?", key.strip())
    if not m:
        raise UpdateError("Give the whole public key in quotes. It starts with ssh-ed25519.")
    f = ETC / "release-signers"
    f.write_text(f'owner namespaces="git" {m[1]} {m[2]}\n')
    f.chmod(0o644)
    settings(require_signature=True)
    print("Trusted. Only releases signed with this key will be installed.")


def settings(**kw) -> None:
    f = ETC / "update.json"
    f.write_text(json.dumps({**config(), **kw}, indent=2) + "\n")
    f.chmod(0o644)


def main(a: list[str]) -> int:
    if os.geteuid():
        print("Run this with sudo", file=sys.stderr)
        return 1
    os.umask(0o022)
    WORK.mkdir(mode=0o755, exist_ok=True)
    try:
        if a == ["socket"]:
            serve_socket()
        elif a == ["check"]:
            with only_one():
                s = Status()
                check(s)
            new = s.data.get("available")
            print("\n".join(s.data.get("refused", [])) or "", end="\n" if s.data.get("refused") else "")
            print(f"Version {new['version']} is available" if new else f"Version {current()} is up to date")
        elif len(a) == 2 and a[0] == "install":
            number(a[1])
            with only_one():
                install(Status(), a[1].removeprefix("v"))
            print(f"Version {current()} is installed")
        elif len(a) == 2 and a[0] == "trust":
            trust(a[1])
        elif a == ["allow-unsigned"]:
            settings(require_signature=False)
            print("Signatures are off. Anyone who can push to the repository can now run code as root here.")
        elif a == ["require-signature"]:
            settings(require_signature=True)
            print("Only signed releases will be installed.")
        else:
            print("Usage: vmbackup-update check | install VERSION | trust 'PUBLIC KEY' | require-signature | allow-unsigned")
            return 2
    except UpdateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
