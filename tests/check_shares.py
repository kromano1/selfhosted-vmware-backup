"""Real NFS and SMB servers on this machine, used by the installed backup server. Part of check_install.py."""

import subprocess
import time
from pathlib import Path

NAS = Path("/srv/nas")
SMB_PW = "p w,o=1$x"
PHRASE = "a long repository passphrase"

# Backs up, reads back and cleans up real data on the share, as the backup service's own user.
USE = r"""
import secrets, sys, time
from pathlib import Path
from vmbackup.repository import BLOCK_SIZE, BlockMap, DiskReader, Repository, Session
place, cache = Path(sys.argv[1]), Path(sys.argv[2])
data = secrets.token_bytes(BLOCK_SIZE * 80)
r = Repository.create(place, "another long passphrase", cache)
try:
    Repository.open(place, "another long passphrase", cache)
    raise SystemExit("two servers could open it at once")
except Exception as e:
    assert "in use" in str(e), e
with Session(r) as s:
    m = BlockMap(len(data))
    for i in range(m.blocks):
        m[i] = s.add(data[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE])
    disk = {"capacity": len(data), "segments": m.save(s)}
    s.flush()
    r.save_point({"id": "p1", "vm_key": "vm", "vm_name": "vm", "created": time.time(), "disks": [disk]})
r.close()
r = Repository.open(place, "another long passphrase", cache)
d = DiskReader(r, r.load_point("vm", "p1")["disks"][0])
assert d.pread(d.size, 0) == data
r.delete_point("vm", "p1")
r.collect_garbage()
assert not list((place / "packs").glob("*/*")), "clean-up left files behind"
r.close()
print("  backed up, read back and cleaned up 80 MB", flush=True)
"""


def sh(cmd):
    print("+", cmd.splitlines()[0][:140], flush=True)
    subprocess.run(["bash", "-euo", "pipefail", "-c", cmd], check=True)


def servers():
    """A NAS that maps everyone to one account, one that trusts root, one that lets nobody write, and a Windows-style share."""
    sh("DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends nfs-kernel-server samba >/dev/null")
    sh('modprobe cifs || { apt-get install -yq "linux-modules-extra-$(uname -r)" >/dev/null; modprobe cifs; }')
    sh(f"mkdir -p {NAS}/mapped {NAS}/trusting {NAS}/locked {NAS}/smb && chown 12345:12345 {NAS}/mapped && chmod 755 {NAS}/*")
    me = "127.0.0.1"
    Path("/etc/exports").write_text(
        f"{NAS}/mapped {me}(rw,sync,no_subtree_check,all_squash,anonuid=12345,anongid=12345)\n"
        f"{NAS}/trusting {me}(rw,sync,no_subtree_check,no_root_squash)\n"
        f"{NAS}/locked {me}(rw,sync,no_subtree_check,root_squash)\n"
        f"{NAS}/other 192.0.2.1(rw,sync,no_subtree_check)\n")  # fmt: skip
    sh(f"mkdir -p {NAS}/other && exportfs -ra && systemctl restart nfs-server")
    sh(f"useradd -M -s /usr/sbin/nologin nasuser && chown nasuser {NAS}/smb")
    subprocess.run(["smbpasswd", "-s", "-a", "nasuser"], input=f"{SMB_PW}\n{SMB_PW}\n", text=True, check=True)
    Path("/etc/samba/smb.conf").write_text(
        f"[global]\nserver min protocol = SMB3\nmap to guest = never\n[Backup Store]\npath = {NAS}/smb\n"
        "valid users = nasuser\nread only = no\n")  # fmt: skip
    sh("systemctl restart smbd")


def fast(host):
    """An NFS share gets several connections, which a long line needs."""
    lines = [ln.split() for ln in open("/proc/mounts") if ln.startswith(host) and "/mnt/vmbackup/" in ln]
    assert lines and all("nconnect=4" in ln[3] for ln in lines), lines


def main(call, proof):
    servers()
    nfs = {"kind": "nfs", "host": "127.0.0.1", "share": f"{NAS}/mapped"}
    smb = {"kind": "smb", "host": "127.0.0.1", "share": "Backup Store", "user": "nasuser", "password": SMB_PW}
    found = call("POST", "/api/shares/find", nfs)["shares"]
    assert {f"{NAS}/mapped", f"{NAS}/locked"} <= set(found), found
    assert "Backup Store" in call("POST", "/api/shares/find", {**smb, "share": ""})["shares"]

    def refused(share):
        try:
            call("POST", "/api/shares/test", share)
        except SystemExit as e:
            print("  says:", str(e)[:330], flush=True)
            return str(e)
        raise SystemExit(f"should have been refused: {share}")

    assert "may not write" in refused({**nfs, "share": f"{NAS}/locked"})
    assert "allow the address 127.0.0.1" in refused({**nfs, "share": f"{NAS}/other"})
    assert "refused the user name or password" in refused({**smb, "password": "wrong"})
    assert "no share called" in refused({**smb, "share": "Nothing"})
    assert not list((NAS / "mapped").iterdir()), "a test leaves nothing on the NAS"

    # The console can choose the time zone and turn on the machine's own clock service.
    call("PUT", "/api/clock", {"zone": "Asia/Tokyo", "proof": proof()})
    call("POST", "/api/clock/keep")
    now = call("GET", "/api/clock")
    assert now["zone"] == "Asia/Tokyo" and now["offset"] == 540 and now["kept"]["on"], now
    call("PUT", "/api/clock", {"zone": "", "proof": proof()})

    ids = {}
    for name, share in (("Mapped", nfs), ("Trusting", {**nfs, "share": f"{NAS}/trusting"}), ("Windows", smb)):
        assert call("POST", "/api/shares/test", share)["found"] == "empty"
        ids[name] = call("POST", "/api/repos", {"name": name, "share": share, "passphrase": PHRASE, "create": True})["id"]
    repos = {r["name"]: r for r in call("GET", "/api/repos")}
    for name in ids:
        r = repos[name]
        assert r["share"]["connected"] and "error" not in r and r["system_disk"] is False and r["total"], r
        line = next(x for x in Path("/proc/mounts").read_text().splitlines() if x.split()[1] == str(Path(r["path"]).parent))
        assert all(o in line for o in ("nosuid", "nodev", "noexec")) and SMB_PW not in line, line
        print("  mounted:", line[:200], flush=True)
        share = Path(r["path"])
        args = [share / "check", f"/tmp/cache-{r['id']}"]
        subprocess.run(["runuser", "-u", "vmbackup", "--", "/opt/vmbackup/venv/bin/python", "-c", USE, *args], check=True, cwd="/")
        subprocess.run(["runuser", "-u", "vmbackup", "--", "rm", "-r", share / "check"], check=True)
    run = call("POST", f"/api/repos/{ids['Windows']}/maintain")["run"]
    for _ in range(60):
        got = next(x for x in call("GET", "/api/runs?limit=20") if x["id"] == run)
        if got["status"] not in ("queued", "running"):
            break
        time.sleep(1)
    assert got["status"] == "success", got

    print("  the shares go away and come back by themselves", flush=True)
    sh("umount -l /mnt/vmbackup/*")
    for _ in range(100):
        if all(r["share"]["connected"] and "error" not in r for r in call("GET", "/api/repos")):
            break
        time.sleep(1)
    else:
        raise SystemExit(f"not reconnected: {call('GET', '/api/repos')}")
    fast(nfs["host"])

    print("  a NAS that shares its folder before its pool is there", flush=True)
    sh(f"mkdir -p /srv/pool {NAS}/late && chown 12345:12345 /srv/pool && mount --bind /srv/pool {NAS}/late")
    sh(f"echo '{NAS}/late 127.0.0.1(rw,sync,no_subtree_check,all_squash,anonuid=12345,anongid=12345)' >>/etc/exports; exportfs -ra")
    b = {"name": "Late", "share": {**nfs, "share": f"{NAS}/late"}, "passphrase": PHRASE, "create": True}
    late = call("POST", "/api/repos", b)["id"]

    def now():
        return next(r for r in call("GET", "/api/repos") if r["id"] == late)

    def until(what, true, seconds):
        end = time.time() + seconds
        while not true(now()):
            if time.time() > end:
                raise SystemExit(f"never {what}: {now()}")
            time.sleep(2)

    mine = Path(now()["path"]).parent
    # The server holds its lock file open there, so only a lazy unmount works, which is also what it does itself.
    sh(f"umount -l {NAS}/late; exportfs -f; umount -l {mine}; mount -t nfs 127.0.0.1:{NAS}/late {mine}; test -z \"$(ls -A {mine})\"")
    until("noticed", lambda r: "may still be starting" in r.get("error", ""), 30)
    sh(f"mount --bind /srv/pool {NAS}/late; exportfs -f")
    until("found again", lambda r: "error" not in r, 200)

    print("  a NAS whose folder has a new identity after a restart: a stale file handle", flush=True)
    sh(f"cp -a /srv/pool /srv/pool2; umount -l {NAS}/late; rm -rf /srv/pool; mount --bind /srv/pool2 {NAS}/late; exportfs -f")
    seen = subprocess.run(["runuser", "-u", "vmbackup", "--", "stat", "-f", mine], capture_output=True, text=True)
    print("    ", seen.stderr.strip() or "no error seen, or it was repaired already", flush=True)
    time.sleep(3)  # a good answer from before counts for two seconds
    until("connected afresh", lambda r: "error" not in r, 200)
    subprocess.run(["runuser", "-u", "vmbackup", "--", "stat", "-f", mine], check=True, stdout=subprocess.DEVNULL)

    print("  a NAS that is switched off", flush=True)
    sh("systemctl stop nfs-server")
    until("noticed", lambda r: "does not answer" in r.get("error", "") or "not available" in r.get("error", ""), 60)
    print("    ", now()["error"], flush=True)
    for path in ("/api/jobs", "/api/points", "/api/settings"):
        began = time.time()
        call("GET", path)
        print(f"    {path} answered in {time.time() - began:.1f} s", flush=True)
        assert time.time() - began < 8, "the console does not wait for a NAS that is off"
    sh("systemctl start nfs-server")
    until("back", lambda r: "error" not in r, 300)
    call("POST", f"/api/repos/{late}/delete", {"proof": proof()})

    saved = Path("/etc/vmbackup/shares")
    assert saved.stat().st_mode & 0o777 == 0o700 and all(f.stat().st_mode & 0o777 == 0o600 for f in saved.iterdir())
    call("POST", f"/api/repos/{ids['Windows']}/share", {**smb, "password": ""})  # the saved password is used
    call("POST", f"/api/repos/{ids['Trusting']}/delete", {"proof": proof()})
    assert (NAS / "trusting/vmbackup/vmbackup-repo.json").exists() and len(list(saved.iterdir())) == 2
    r = call("POST", "/api/shares/test", {**nfs, "share": f"{NAS}/trusting"})
    assert r["found"] == "repository"
