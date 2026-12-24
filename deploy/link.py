#!/usr/bin/python3 -I
"""Makes the private link to a NAS at another place for Selfhosted VMware Backup. Runs as root, apart from the web console.

The console has no root rights, so it cannot make a network connection of its own. It asks for one of a few fixed things
over a local socket. Each link is a WireGuard tunnel between two addresses and nothing more: it adds no other route, and
the far side cannot open anything on this server through it. If no router can open a port, the tunnel runs inside
Tailscale, which finds the way between the two places. The keys are in /etc/vmbackup/links, which only root can read.

Only the Python standard library is used.
"""

import contextlib
import fcntl
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ETC = Path("/etc/vmbackup/links")
RUN = Path("/run/vmbackup-link")
NAME = re.compile(r"[a-z0-9]{1,10}")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
MTU = {"here": 1360, "there": 1360, "tail": 1200}  # also fits through PPPoE and IPv6, or inside Tailscale
TAIL_KEY = re.compile(r"[A-Za-z0-9_-]{16,300}")
TAIL_SERVER = Path("/etc/vmbackup/tailscale-server")  # for people who run their own Headscale: its https address
QUIET = 180  # seconds after which a link that works would have been heard from

# What comes in over a link may only be an answer. Everything else is dropped, whatever other firewall is used.
RULES = """table inet vmbackup_link
delete table inet vmbackup_link
table inet vmbackup_link {
  chain input { type filter hook input priority -10; iifname "vmb-*" ct state established,related accept; iifname "vmb-*" drop; }
  chain forward { type filter hook forward priority -10; iifname "vmb-*" drop; oifname "vmb-*" drop; }
}
"""


class LinkError(Exception):
    """A problem worth showing to the administrator as it is."""


def run(*argv: str, given: str = "", check: bool = True, timeout: int = 30) -> str:
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent", "WG_ENDPOINT_RESOLUTION_RETRIES": "1"}
    try:
        r = subprocess.run(argv, env=env, input=given, capture_output=True, text=True, errors="replace", timeout=timeout)
    except FileNotFoundError:
        raise LinkError("This server is missing a package for this. Run deploy/install.sh on it once more.") from None
    except subprocess.TimeoutExpired:
        raise LinkError(f"{argv[0]} took too long") from None
    if check and r.returncode:
        raise LinkError((r.stderr.strip().splitlines() or [f"{argv[0]} failed"])[-1][:300])
    return r.stdout


# ---------------------------------------------------------------------- saved links


def name_of(req: dict) -> str:
    n = req.get("name")
    if not isinstance(n, str) or not NAME.fullmatch(n):
        raise LinkError("Bad link name")
    return n


def load(name: str) -> dict | None:
    try:
        return json.loads((ETC / f"{name}.json").read_text())
    except FileNotFoundError:
        return None


def everything() -> dict[str, dict]:
    return {f.stem: json.loads(f.read_text()) for f in sorted(ETC.glob("*.json")) if NAME.fullmatch(f.stem)}


def save(name: str, s: dict) -> None:
    fd = os.open(ETC / f"{name}.new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "w") as f:
        json.dump(s, f)
    (ETC / f"{name}.new").replace(ETC / f"{name}.json")


def pair(taken: set[str]) -> tuple[str, str]:
    """Two addresses from a range that is set aside for tests between networks, so that no home or office uses it."""
    while True:
        n = secrets.randbelow(1 << 16) * 2
        a, b = (f"198.{18 + (m >> 16)}.{m >> 8 & 255}.{m & 255}" for m in (n, n + 1))
        if a not in taken and n & 255:
            return a, b


# ---------------------------------------------------------------------- the tunnel


@contextlib.contextmanager
def secret(value: str):
    """A key for one command, in a file only root can read, so that it never shows in the list of processes."""
    fd, path = tempfile.mkstemp(dir=RUN)
    try:
        with open(fd, "w") as f:
            f.write(value + "\n")
        yield path
    finally:
        os.unlink(path)


def device(name: str) -> str:
    return f"vmb-{name}"


def exists(name: str) -> bool:
    return Path(f"/sys/class/net/{device(name)}").exists()


def add(dev: str) -> None:
    try:
        run("ip", "link", "add", dev, "type", "wireguard")
    except LinkError as e:
        raise LinkError(f"This server's Linux has no WireGuard. Install the package linux-generic and restart it. ({e})") from None


def aim(name: str, s: dict) -> None:
    """Say where the other side is. A name is looked up again each time, for addresses that change."""
    if s["side"] == "tail":
        if at := in_tailscale(s["host"]):
            run("wg", "set", device(name), "peer", s["their_public"], "endpoint", f"{at}:{s['port']}")
    elif s["side"] == "there":
        try:
            run("wg", "set", device(name), "peer", s["their_public"], "endpoint", f"{s['host']}:{s['port']}")
        except LinkError as e:
            raise LinkError(f"The name {s['host']} was not found") from e


def up(name: str, s: dict) -> None:
    dev = device(name)
    run("nft", "-f", "-", given=RULES)  # first, so that the link never exists without it
    down(name, s)
    add(dev)
    try:
        # Through a pipe: keys stay out of the list of processes, and Ubuntu lets wg open files in few places only.
        listen = f"ListenPort = {s['port']}\n" if s["side"] == "here" else ""
        run("wg", "setconf", dev, "/dev/stdin", given=(
            f"[Interface]\nPrivateKey = {s['our_key']}\n{listen}[Peer]\nPublicKey = {s['their_public']}\nPresharedKey = {s['shared']}\n"
            f"AllowedIPs = {s['theirs']}/32\nPersistentKeepalive = 25\n"))  # fmt: skip
        run("ip", "address", "add", f"{s['ours']}/32", "dev", dev)
        run("ip", "link", "set", dev, "mtu", str(MTU[s["side"]]), "up")
        route = ("ip", "route", "replace", f"{s['theirs']}/32", "dev", dev, "src", s["ours"])
        try:
            run(*route, "congctl", "bbr")  # keeps its speed when a long line loses a packet now and then
        except LinkError:
            run(*route)
    except LinkError as e:
        down(name, s)
        if "in use" in str(e).lower():
            raise LinkError(f"UDP port {s['port']} is already used on this server. Choose another one.") from None
        raise
    let_in(s, True)
    with contextlib.suppress(LinkError):
        aim(name, s)  # tried again every minute


def down(name: str, s: dict) -> None:
    if exists(name):
        run("ip", "link", "del", device(name))
    let_in(s, False)


def let_in(s: dict, on: bool) -> None:
    """Ubuntu's own firewall drops what it does not know. If it is on, let the link's port through."""
    if s["side"] != "here":
        return
    with contextlib.suppress(OSError, LinkError):
        if "ENABLED=yes" not in Path("/etc/ufw/ufw.conf").read_text():
            return
        rule = ("INPUT", "-p", "udp", "--dport", str(s["port"]), "-m", "comment", "--comment", "vmbackup link", "-j", "ACCEPT")
        for tool in ("iptables", "ip6tables"):
            run(tool, "-w", "5", "-D", *rule, check=False)
            if on:
                run(tool, "-w", "5", "-I", *rule)


# ---------------------------------------------------------------------- Tailscale


def tailscale() -> dict:
    try:
        return json.loads(run("tailscale", "status", "--json", check=False) or "{}")
    except (LinkError, ValueError):
        return {}


def in_tailscale(host: str) -> str:
    """The address of a machine in the tailnet, by the name it was given in the text for the other side."""
    for p in (tailscale().get("Peer") or {}).values():
        if str(p.get("HostName", "")).lower() == host and p.get("TailscaleIPs"):
            return next((ip for ip in p["TailscaleIPs"] if ":" not in ip), "")
    return ""


def tail_server() -> str:
    try:
        url = TAIL_SERVER.read_text().strip()
    except OSError:
        return ""
    return url if re.fullmatch(r"https?://[A-Za-z0-9.:-]+(/[A-Za-z0-9._/-]*)?", url) else ""


def join(key: str) -> None:
    """Install Tailscale and sign this server in, unless that was done before. Nobody in the tailnet can connect to it."""
    if tailscale().get("BackendState") == "Running":
        return
    if not Path("/usr/bin/tailscale").exists():
        run("systemctl", "start", "vmbackup-link-tailscale.service", check=False, timeout=240)
        if not Path("/usr/bin/tailscale").exists():
            raise LinkError("Tailscale could not be installed. Can this server reach pkgs.tailscale.com? "
                            "See: journalctl -u vmbackup-link-tailscale")  # fmt: skip
    own = tail_server()
    with secret(key) as f:
        try:
            run("tailscale", "up", f"--auth-key=file:{f}", "--reset", "--shields-up", "--accept-dns=false", "--accept-routes=false",
                "--timeout=45s", *([f"--login-server={own}"] if own else []), timeout=60)  # fmt: skip
        except LinkError as e:
            raise LinkError(f"Tailscale did not accept this server: {e}. Make a new auth key and try again.") from None


def install_tailscale() -> int:
    """From Tailscale's own package source, so that it is updated with the rest of the system."""
    system = dict(ln.split("=", 1) for ln in Path("/etc/os-release").read_text().splitlines() if "=" in ln)
    base, release = f"https://pkgs.tailscale.com/stable/{system['ID']}", system["VERSION_CODENAME"].strip('"')
    try:
        urllib.request.urlopen(f"{base}/{release}.noarmor.gpg", timeout=30).close()  # noqa: S310 # nosec B310 - fixed https address
    except urllib.error.HTTPError:
        release = "noble"  # a new Ubuntu that they do not have yet
    for end, where in ((".noarmor.gpg", "/usr/share/keyrings/tailscale-archive-keyring.gpg"),
                       (".tailscale-keyring.list", "/etc/apt/sources.list.d/tailscale.list")):  # fmt: skip
        with urllib.request.urlopen(f"{base}/{release}{end}", timeout=30) as r:  # noqa: S310 # nosec B310 - fixed https address
            Path(where).write_bytes(r.read(1 << 20))
        os.chmod(where, 0o644)
    os.environ["DEBIAN_FRONTEND"] = "noninteractive"
    for argv in (["apt-get", "update", "-q"], ["apt-get", "install", "-yq", "tailscale"]):
        subprocess.run(argv, check=True)
    return 0


def seen(name: str) -> dict:
    if not exists(name):
        return {"up": False, "age": None, "from": "", "in": 0, "out": 0}
    peer = run("wg", "show", device(name), "dump").splitlines()[1].split("\t")
    at = int(peer[4])
    s, expires = load(name) or {}, None
    if s.get("side") == "tail":  # Tailscale signs machines out after half a year, unless a person turns that off there
        t = tailscale()
        mine = [p for p in (t.get("Peer") or {}).values() if str(p.get("HostName", "")).lower() == s["host"]]
        expires = min((str(p["KeyExpiry"])[:10] for p in [t.get("Self") or {}, *mine] if p.get("KeyExpiry")), default=None)
    return {"up": True, "expires": expires, "age": int(time.time()) - at if at else None, "from": "" if peer[2] == "(none)" else peer[2],
            "in": int(peer[5]), "out": int(peer[6])}  # fmt: skip


# ---------------------------------------------------------------------- what the console can ask for


def receiver(s: dict) -> dict:
    """What the other side needs. The console puts it in the text to paste there."""
    return {"key": s["their_key"], "server": s["our_public"], "shared": s["shared"], "password": s["password"],
            **{k: s[k] for k in ("ours", "theirs", "side", "host", "port")}, "tail_key": s.get("tail_key", ""),
            "tail_server": tail_server() if s["side"] == "tail" else ""}  # fmt: skip


def op_set(req: dict) -> dict:
    """Make a link or change it. Keys stay the same, so the other side need not be set up again, unless new ones are asked for."""
    name, side, host, port = name_of(req), req.get("side"), req.get("host"), req.get("port")
    if side not in MTU:
        raise LinkError("Bad side")
    old = load(name)
    tail_key = req.get("tail_key") or (old or {}).get("tail_key") or ""
    if side == "tail":
        if not isinstance(tail_key, str) or not TAIL_KEY.fullmatch(tail_key):
            raise LinkError("Paste the auth key that Tailscale gave you. It starts with tskey-auth-")
        host = old["host"] if old and old["side"] == "tail" else f"offsite-{secrets.token_hex(3)}"
        port = 51820
        join(tail_key)
    if not isinstance(host, str) or not HOST.fullmatch(host) or ".." in host:
        raise LinkError("Enter an address on the internet, such as 203.0.113.7 or home.example.net, and nothing else")
    if type(port) is not int or not (1024 if side == "here" else 1) <= port <= 65535:
        raise LinkError("Choose a port between 1024 and 65535")
    others = {n: s for n, s in everything().items() if n != name}
    if side == "here" and any(s["side"] == "here" and s["port"] == port for s in others.values()):
        raise LinkError(f"Another repository's link already uses port {port} on this server. Choose another one.")
    s = {} if req.get("fresh") or not old else dict(old)
    if not s:
        ours, theirs = pair({s["ours"] for s in others.values()})
        our_key, their_key = run("wg", "genkey").strip(), run("wg", "genkey").strip()
        s = {"our_key": our_key, "our_public": run("wg", "pubkey", given=our_key).strip(), "their_key": their_key,
             "their_public": run("wg", "pubkey", given=their_key).strip(), "shared": run("wg", "genpsk").strip(),
             "password": secrets.token_urlsafe(24), "ours": ours, "theirs": theirs}  # fmt: skip
    s |= {"side": side, "host": host, "port": port, "tail_key": tail_key if side == "tail" else ""}
    if s != old or not exists(name):
        try:
            if old:
                down(name, old)
            up(name, s)
        except LinkError:
            if old:
                with contextlib.suppress(LinkError):
                    up(name, old)
            raise
    save(name, s)
    return {"receiver": receiver(s)}


def op_show(req: dict) -> dict:
    s = load(name_of(req))
    if not s:
        raise LinkError("This server no longer has the keys of that link. Save its settings again to make new ones.")
    return {"receiver": receiver(s)}


def op_remove(req: dict) -> dict:
    name = name_of(req)
    if s := load(name):
        down(name, s)
        (ETC / f"{name}.json").unlink(missing_ok=True)
    return {}


def op_status(req: dict) -> dict:
    return seen(name_of(req))


OPS = {"set": op_set, "show": op_show, "remove": op_remove, "status": op_status}


@contextlib.contextmanager
def one_at_a_time():
    with open(RUN / "lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def serve_socket() -> None:
    """One request from the console, handed over by systemd as standard input."""
    s = socket.socket(fileno=os.dup(0))
    s.settimeout(10)
    try:
        data = b""
        while not data.endswith(b"\n") and len(data) < 4096 and (more := s.recv(4096)):
            data += more
        req = json.loads(data)
        op = OPS[req["op"]]
    except (OSError, ValueError, KeyError, TypeError):
        answer = {"error": "Bad request"}
    else:
        try:
            with one_at_a_time() if req["op"] in ("set", "remove") else contextlib.nullcontext():
                answer = {"ok": True, **op(req)}
        except LinkError as e:
            answer = {"error": str(e)}
        except Exception as e:  # noqa: BLE001 - the console needs an answer, and the journal the details
            print(f"{req['op']} failed: {type(e).__name__}: {e}", flush=True)
            answer = {"error": "Something went wrong. On the server, see: journalctl -u 'vmbackup-link*'"}
        if "error" in answer:
            print(f"{req['op']}: {answer['error']}", flush=True)
    with contextlib.suppress(OSError):
        s.sendall(json.dumps(answer).encode() + b"\n")


def keep() -> None:
    """Bring links back after a restart, and look the other side up again when it has gone quiet."""
    for name, s in everything().items():
        with one_at_a_time():
            try:
                if not exists(name):
                    up(name, s)
                    print(f"{name} is up", flush=True)
                elif (age := seen(name)["age"]) is None or age > QUIET:
                    aim(name, s)
            except LinkError as e:
                print(f"{name}: {e}", flush=True)


def main(a: list[str]) -> int:
    if os.geteuid():
        print("Run this as root", file=sys.stderr)
        return 1
    if a == ["tailscale"]:
        return install_tailscale()
    os.umask(0o077)
    ETC.mkdir(mode=0o700, parents=True, exist_ok=True)
    RUN.mkdir(mode=0o700, exist_ok=True)
    if a == ["socket"]:
        serve_socket()
    elif a == ["keep"]:
        keep()
    else:
        print("Usage: link.py socket | keep | tailscale")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
