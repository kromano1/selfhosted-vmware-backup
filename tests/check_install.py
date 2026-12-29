"""Installs, updates and breaks a real server on this machine. Only for a throwaway machine: the build runs it as root.

Usage: sudo python3 tests/check_install.py /path/to/checkout
"""

import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import ssl
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import check_link
import check_shares

SRC = Path(sys.argv[1])
PW = "correct-horse-battery-9"
TLS = ssl._create_unverified_context()  # the test server's own certificate, on this machine
key, token, last_code = "", "", ""
HERE = "https://127.0.0.1"


def run(*a, **kw):
    print("+", " ".join(map(str, a))[:150], flush=True)
    return subprocess.run([str(x) for x in a], check=True, **kw)


def call(method, path, body=None, retry=0):
    for i in range(retry + 1):
        req = urllib.request.Request(f"{HERE}{path}", method=method, headers={"Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)  # fmt: skip
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        else:
            req.add_header("X-Requested-With", "vmbackup")
        try:
            with urllib.request.urlopen(req, context=TLS, timeout=340) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise SystemExit(f"{method} {path}: {e.code} {e.read()[:500]}") from None
        except OSError:
            if i == retry:
                raise
            time.sleep(1)


def code():
    global last_code
    while True:
        h = hmac.new(base64.b32decode(key), struct.pack(">Q", int(time.time()) // 30), hashlib.sha1).digest()
        o = h[-1] & 15
        c = f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 10**6:06}"
        if c != last_code:
            last_code = c
            return c
        time.sleep(1)


def release(v, change=None):
    """Sign and tag a version, the way deploy/release.sh does."""
    for f in ("pyproject.toml", "src/vmbackup/__init__.py"):
        p = SRC / f
        p.write_text(re.sub(r'(version(?:__)? = ")[\d.]+"', rf'\g<1>{v}"', p.read_text(), count=1))
    log = SRC / "CHANGELOG.md"
    log.write_text(log.read_text().replace("\n## ", f"\n## {v}\n\n- Test release {v}\n\n## ", 1))
    if change:
        change()
    git = ["git", "-C", SRC, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "gpg.format=ssh", "-c", "user.signingkey=/root/sign"]
    run(*git, "commit", "-qam", v)
    run(*git, "tag", "-s", "-m", v, f"v{v}")


def update(v):
    call("POST", "/api/update/check", {})
    s = call("GET", "/api/update")
    assert s["available"] and s["available"]["version"] == v, s
    print("offered:", s["available"], flush=True)
    call("POST", "/api/update/install", {"version": v, "proof": {"password": PW, "code": code()}})
    end, seen = time.time() + 1500, ""
    while time.time() < end:
        time.sleep(2)
        try:
            s = call("GET", "/api/update", retry=90)
        except TimeoutError:
            continue
        if s["step"] != seen:
            seen = s["step"]
            print("  step:", seen, flush=True)
        if s["state"] in ("done", "failed") and s["version"] == v:
            return s
    raise SystemExit("the update never ended")


def version():
    return call("GET", "/api/me", retry=60)["version"]


assert os.geteuid() == 0 and os.environ.get("CI"), "only for a throwaway build machine"
os.environ["VMBACKUP_TEST_INSTALL"] = "1"
run("mkdir", "-p", "/etc/systemd/system/vmbackup-update@.service.d")
Path("/etc/systemd/system/vmbackup-update@.service.d/test.conf").write_text("[Service]\nEnvironment=VMBACKUP_TEST_INSTALL=1\n")
if not Path("/root/sign").exists():
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "/root/sign")
base = re.search(r'version = "(.+)"', (SRC / "pyproject.toml").read_text())[1]

taken = subprocess.run(["ss", "-Hltnp", "sport = :443"], capture_output=True, text=True).stdout.strip()
print("port 443 before the install:", taken or "free", flush=True)  # some of GitHub's machines have a program there

print("::group::First install", flush=True)
run("bash", SRC / "deploy/install.sh")
print("::endgroup::", flush=True)
PORT = Path("/var/lib/vmbackup/port").read_text()
assert PORT == ("8443" if taken else "443"), "it stays on the old port only if another program has the new one"
HERE += "" if PORT == "443" else f":{PORT}"
conf = json.loads(Path("/etc/vmbackup/update.json").read_text())
assert conf["require_signature"] is True and "selfhosted-vmware-backup" in conf["repo"], conf
Path("/etc/vmbackup/update.json").write_text(json.dumps({**conf, "repo": str(SRC)}))
call("POST", "/api/setup", {"token": Path("/var/lib/vmbackup/setup-code").read_text(), "name": "alex", "password": PW})
token = call("POST", "/api/login", {"name": "alex", "password": PW, "code": "", "client": "desktop"})["token"]
key = call("POST", "/api/me/mfa/begin", {"proof": {"password": PW}})["secret"]
call("POST", "/api/me/mfa/finish", {"code": code()})
assert version() == base

print("== http is sent on to https, and the old port is there only for servers that had it", flush=True)


def reply(*url):
    return subprocess.run(["curl", "-sk", "-m", "10", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", *url],
                          capture_output=True, text=True).stdout.strip()  # fmt: skip


assert reply("http://127.0.0.1/x?y=1") == f"308 {HERE}/x?y=1", reply("http://127.0.0.1/x?y=1")
assert reply("-L", "http://localhost/") == "200"
if not taken:
    assert reply("https://127.0.0.1:8443/") == "000"
    run("systemctl", "stop", "vmbackup")
    with sqlite3.connect("/var/lib/vmbackup/vmbackup.db") as d:
        d.execute("DELETE FROM settings WHERE k='old_port'")  # as an update from version 1.7 finds it
    run("systemctl", "start", "vmbackup")
    assert reply("https://127.0.0.1:8443/") == reply("https://127.0.0.1/") == "200"

print("== the server itself has no root rights", flush=True)
pid = subprocess.check_output(["systemctl", "show", "-P", "MainPID", "vmbackup"], text=True).strip()
assert Path(f"/proc/{pid}").stat().st_uid != 0
knock = "import socket;socket.socket(socket.AF_UNIX).connect('/run/vmbackup-update.sock')"
assert subprocess.run(["runuser", "-u", "nobody", "--", "python3", "-c", knock], capture_output=True).returncode

print("== repositories on a NAS, from the console alone", flush=True)
check_shares.main(call, lambda: {"password": PW, "code": code()})

print("== copies to a NAS at another place", flush=True)
check_link.main(call, lambda: {"password": PW, "code": code()})

print("== nothing is offered before a key is trusted", flush=True)
release("900.0.1")
call("POST", "/api/update/check", {})
s = call("GET", "/api/update")
assert not s["available"] and not s["ready"] and "No release key" in s["refused"][0], s
run("vmbackup-update", "trust", Path("/root/sign.pub").read_text())

print("== the server's own commands", flush=True)
assert run("vmbackup", "--version").strip()
r = subprocess.run(["vmbackup", "add-vcenter", "--host", "127.0.0.1:9"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
assert r.returncode == 1 and "Cannot reach 127.0.0.1" in r.stderr, r

print("== update from the console", flush=True)
s = update("900.0.1")
assert s["state"] == "done" and version() == "900.0.1", s
assert call("GET", "/api/me")["news"] and [p["version"] for p in call("GET", "/api/news")["parts"]] == ["900.0.1"], "what changed is shown"
call("POST", "/api/news/seen", {})
assert not call("GET", "/api/me")["news"]
time.sleep(12)
m = call("GET", "/api/server")
assert m["last"] and m["last"]["total"] > 1e9 and m["last"]["own_mem"] > 1e7 and m["points"] and m["disks"], m
assert not Path("/opt/vmbackup/current/build").exists()

print("== a version that cannot start is undone", flush=True)
cli = SRC / "src/vmbackup/cli.py"
good = cli.read_text()
release("900.0.2", lambda: cli.write_text(good.replace('    engine = Engine(db, state)\n',
        '    db.x("DELETE FROM users")\n    raise SystemExit("broken on purpose")\n')))  # fmt: skip
s = update("900.0.2")
assert s["state"] == "failed" and "old one is running again" in s["error"], s
assert version() == "900.0.1"  # still signed in, so the users the bad version deleted are back

print("== and a fixed one installs afterwards", flush=True)
release("900.0.3", lambda: cli.write_text(good))
s = update("900.0.3")
assert s["state"] == "done" and version() == "900.0.3", s
assert [p["version"] for p in call("GET", "/api/news")["parts"]] == ["900.0.3", "900.0.2"], "all since the last one seen"
kept = sorted(p.name for p in Path("/opt/vmbackup/releases").iterdir())
assert len(kept) == 2, kept
run("systemctl", "is-active", "vmbackup", "vmbackup-update.socket", "vmbackup-update-check.timer")

print("== files can be browsed with the installed file browser", flush=True)
run("setpriv", "--reuid=vmbackup", "--regid=vmbackup", "--init-groups", "env", "-u", "XDG_RUNTIME_DIR", "HOME=/tmp",
    "LIBGUESTFS_PATH=/opt/vmbackup/appliance", "LIBGUESTFS_BACKEND=direct", "guestfish", "-N", "/tmp/browse.img=fs:ext4:64M",
    "-m", "/dev/sda1", "write", "/hello", "yes", ":", "cat", "/hello")  # fmt: skip
print("ALL GOOD")
