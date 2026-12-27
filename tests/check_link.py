"""The installed server copies to another NAS over the internet links, with Docker standing in for the NAS and the text
from the console pasted into it. Part of check_install.py."""

import json
import re
import secrets
import subprocess
import time
from pathlib import Path

FAR, HOME, NAS = Path("/srv/far"), Path("/srv/compose"), Path("/srv/nas/mapped/vmbackup")
CONF = """server_url: http://{ip}:8099
listen_addr: 0.0.0.0:8099
metrics_listen_addr: 127.0.0.1:9091
grpc_listen_addr: 127.0.0.1:50443
unix_socket: /var/run/headscale/headscale.sock
noise: {{private_key_path: /var/lib/headscale/noise_private.key}}
prefixes: {{v4: 100.64.0.0/10, v6: "fd7a:115c:a1e0::/48", allocation: sequential}}
derp: {{server: {{enabled: false}}, urls: ["https://controlplane.tailscale.com/derpmap/default"], auto_update_enabled: false}}
database: {{type: sqlite, sqlite: {{path: /var/lib/headscale/db.sqlite}}}}
dns: {{magic_dns: false, base_domain: tail.example.net, override_local_dns: false, nameservers: {{global: []}}}}
"""


def sh(cmd, **kw):
    print("+", cmd.splitlines()[0][:150], flush=True)
    return subprocess.run(["bash", "-euo", "pipefail", "-c", cmd], check=True, text=True, **kw).stdout


def headscale(ip):
    """A coordination server of our own, so that no account is needed."""
    d = Path("/srv/headscale")
    d.mkdir(exist_ok=True)
    (d / "config.yaml").write_text(CONF.format(ip=ip))
    where = f"-v {d}:/etc/headscale:ro -v headscale:/var/lib/headscale -p 8099:8099"
    sh(f"docker run -d --name headscale {where} headscale/headscale:0.29.7 serve")
    for _ in range(30):
        if subprocess.run("docker exec headscale headscale users create home", shell=True, capture_output=True).returncode == 0:
            break
        time.sleep(1)
    out = sh("docker exec headscale headscale preauthkeys create --user 1 --reusable --expiration 24h -o json", stdout=subprocess.PIPE)
    Path("/etc/vmbackup/tailscale-server").write_text(f"http://{ip}:8099\n")
    return json.loads(out)["key"]


def main(call, proof):
    rid = next(r["id"] for r in call("GET", "/api/repos") if r["name"] == "Mapped")
    ip = sh("ip -4 route get 1.1.1.1 | sed -n 's/.* src \\([0-9.]*\\).*/\\1/p'", stdout=subprocess.PIPE).strip()
    names = [secrets.token_hex(16) for _ in range(6)]
    for n in names:
        (NAS / "packs" / n[:2]).mkdir(exist_ok=True)
        (NAS / "packs" / n[:2] / n).write_bytes(secrets.token_bytes(64 << 20))
    sh(f"chown -R 12345:12345 {NAS}/packs")
    HOME.mkdir(exist_ok=True)
    ufw = Path("/etc/ufw/ufw.conf")
    before = ufw.read_text()
    ufw.write_text(before.replace("ENABLED=no", "ENABLED=yes"))

    def status():
        return call("GET", f"/api/repos/{rid}/offsite")

    def wait(what, good, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if good(s := status()):
                return s
            time.sleep(2)
        subprocess.run("docker ps -a; docker compose logs | tail -60; wg show; ip -br a; journalctl -u 'vmbackup-link*' | tail -30",
                       shell=True, cwd=HOME)  # fmt: skip
        raise SystemExit(f"{what} never happened: {status()}")

    def copied(s):
        if s["last"] and s["last"]["ended"] and s["last"]["status"] != "success":
            raise SystemExit(f"the copy failed: {s['last']}")
        return s["done"] and s["last"]["ended"]

    key = headscale(ip)
    for side, extra in (("here", {"host": ip, "port": 51820}), ("there", {"host": ip, "port": 51999}), ("tail", {"tail_key": key})):
        print(f"  a link with the port {side}", flush=True)
        far = FAR / side
        far.mkdir(parents=True)
        r = call("PUT", f"/api/repos/{rid}/offsite", {"kind": "link", "side": side, "path": str(far), "proof": proof(), **extra})
        assert status()["link"]["state"] == "waiting"
        (HOME / "compose.yaml").write_text(r["setup"]["text"])
        if side == "tail":
            # From 1.106 on Tailscale begins with a handshake that older ones do not know. Its own service tells both sides
            # what the other can do, and Headscale does not. The image is sometimes older than the package, so match them.
            sh("v=$(docker run --rm tailscale/tailscale:stable tailscale version | head -1); "
               "apt-get install -yq --allow-downgrades tailscale=$v >/dev/null; tailscale version | head -1")  # fmt: skip
        sh("docker compose up -d --quiet-pull 2>&1 | tail -5", cwd=HOME)
        wait("contact", lambda s: s["link"]["state"] == "ready", 240)
        s = wait("the first copy", copied, 240)
        repo = next(p for p in far.iterdir() if p.is_dir())
        assert all((repo / "packs" / n[:2] / n).stat().st_size == 64 << 20 for n in names) and (repo / "vmbackup-repo.json").exists()
        assert s["space"][1] > 1e9, s
        log = call("GET", f"/api/runs/{s['last']['id']}")["log"]
        print("   ", log[-1]["msg"], flush=True)
        assert "402.7 MB sent at" in log[-1]["msg"], "what was sent is counted"
        dev, theirs = f"vmb-r{rid}", json.loads(Path(f"/etc/vmbackup/links/r{rid}.json").read_text())
        print("    ", sh(f"ip route show {theirs['theirs']}", stdout=subprocess.PIPE).strip(), flush=True)
        if side == "here":
            assert "--dport 51820" in sh("iptables -S INPUT", stdout=subprocess.PIPE), "Ubuntu's firewall lets it in"
            print("  the other NAS cannot reach this server's console through the link", flush=True)
            box = "docker compose exec -T offsite-backup"
            port = Path("/var/lib/vmbackup/port").read_text()
            sh(f"{box} wget -qO- --no-check-certificate https://{ip}:{port}/ >/dev/null", cwd=HOME)
            assert subprocess.run(f"{box} timeout 5 wget -qO- --no-check-certificate https://{theirs['ours']}:{port}/", shell=True, cwd=HOME,
                                  capture_output=True).returncode  # fmt: skip
            print("  the link comes back after a restart, on both sides", flush=True)
            sh(f"ip link del {dev}; docker compose restart -t 1 2>&1 | tail -1", cwd=HOME)
            wait("the link again", lambda s: s["link"]["state"] == "ready", 200)
            call("POST", f"/api/repos/{rid}/offsite/check")
            wait("a clean check", lambda s: s["last"]["ended"] and copied(s), 200)
        sh("docker compose down -v -t 1 2>&1 | tail -1", cwd=HOME)

    print("  a copy on a share that the console connects", flush=True)
    share = {"kind": "nfs", "host": "127.0.0.1", "share": "/srv/nas/trusting", "folder": "copy"}
    call("PUT", f"/api/repos/{rid}/offsite", {"kind": "share", "share": share, "proof": proof()})
    assert not list(Path("/etc/vmbackup/links").iterdir()), "the link is gone"
    assert "vmb-" not in sh("ip -br link", stdout=subprocess.PIPE) and "51820" not in sh("iptables -S INPUT", stdout=subprocess.PIPE)
    call("POST", f"/api/repos/{rid}/offsite/copy")
    wait("the copy on the share", copied, 200)
    print("   ", re.sub(r"\s+", " ", call("GET", f"/api/runs/{status()['last']['id']}")["log"][-1]["msg"]), flush=True)
    assert len(list(Path("/srv/nas/trusting/copy").rglob("packs/*/*"))) == len(names)
    call("PUT", f"/api/repos/{rid}/offsite", {"enabled": False, "proof": proof()})
    assert "offsite" not in Path("/proc/mounts").read_text()
    ufw.write_text(before)
    for n in names:
        (NAS / "packs" / n[:2] / n).unlink()
