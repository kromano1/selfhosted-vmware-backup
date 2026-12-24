"""The private link to a NAS at another place: what this server asks its root service, and the text for the other side.

The other NAS runs one small container, made from a text that a person pastes there. It holds the far end of a WireGuard
tunnel and an rsync service that can be reached only through it. See deploy/link.py for this server's end.
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

from . import storage

SOCKET = Path("/run/vmbackup-link.sock")
IMAGE = "alpine:3.23"
TAILSCALE = "tailscale/tailscale:stable"
QUIET = 180  # seconds after which a link that works would have been heard from

# Runs in the container on the other NAS. Plain sh, and readable, because people should see what they paste.
SCRIPT = r"""
set -eu
umask 077
say() { echo "$(date '+%F %T') $*"; }
need="wireguard-tools-wg iproute2-minimal rsync"
until apk info -e $need >/dev/null || apk add -q --no-cache $need; do
  say "Cannot download what this needs. Trying again in 30 seconds."
  sleep 30
done
echo "$KEY" >/run/key; echo "$SHARED" >/run/shared; echo "backup:$PASSWORD" >/run/password
ip link del wg0 2>/dev/null || true
ip link add wg0 type wireguard 2>/dev/null || { apk add -q --no-cache wireguard-go; wireguard-go wg0; }
wg set wg0 private-key /run/key ${LISTEN:+listen-port "$LISTEN"} \
  peer "$SERVER" preshared-key /run/shared allowed-ips "$THEIRS/32" persistent-keepalive 25
find_server() { [ -z "$ADDRESS" ] || wg set wg0 peer "$SERVER" endpoint "$ADDRESS" || say "Cannot find $ADDRESS"; }
find_server
ip address add "$OURS/32" dev wg0
ip link set wg0 mtu "$MTU" up
ip route add "$THEIRS/32" dev wg0
mkdir -p /run/about
space() { df -Pk /data | awk 'END {print $2, $4}' >/run/about/new && mv /run/about/new /run/about/space; }
space
cat >/run/rsyncd.conf <<END
address = $OURS
uid = 0
gid = 0
use chroot = yes
max connections = 16
list = no
auth users = backup
secrets file = /run/password
hosts allow = $THEIRS
[store]
path = /data
read only = no
[about]
path = /run/about
read only = yes
END
rm -f /var/run/rsyncd.pid
rsync --daemon --no-detach --config=/run/rsyncd.conf --log-file=/dev/stdout &
files=$!
say "Ready. Waiting for the backup server."
met=no
while kill -0 $files 2>/dev/null; do
  sleep 15
  space
  ip link show wg0 >/dev/null || exit 1
  last=$(wg show wg0 latest-handshakes | cut -f2)
  if [ $(($(date +%s) - ${last:-0})) -gt 180 ]; then
    [ "$met" = no ] || say "Lost the backup server. Looking for it."
    met=no
    find_server
  elif [ "$met" = no ]; then
    say "Connected to the backup server."
    met=yes
  fi
done
exit 1
"""


class LinkError(Exception):
    pass


def ask(op: str, **what) -> dict:
    if not SOCKET.exists():
        raise LinkError("This server cannot make links yet. Run deploy/install.sh on it once more.")
    try:
        return storage.ask(op, SOCKET, **what)
    except storage.StorageError as e:
        raise LinkError(str(e)) from None


def name(rid: int) -> str:
    return f"r{rid}"


def text(r: dict, folder: str) -> str:
    """What to paste on the other NAS. Every value was checked before it came here, so none can end its quotes."""
    side = r["side"]
    here, tail = side == "here", side == "tail"  # with the open port on this server's side, the other NAS calls
    env = {"KEY": r["key"], "SERVER": r["server"], "SHARED": r["shared"], "PASSWORD": r["password"], "OURS": r["theirs"],
           "THEIRS": r["ours"], "ADDRESS": f"{r['host']}:{r['port']}" if here else "", "LISTEN": "" if here else "51820",
           "MTU": "1200" if tail else "1360"}  # fmt: skip
    script = "\n".join(f"        {ln}".rstrip() for ln in SCRIPT.strip().replace("$", "$$").splitlines())
    net = f'    ports: ["{r["port"]}:51820/udp"]\n' if side == "there" else ""
    before = after = ""
    if tail:
        net = "    network_mode: service:tailscale\n    depends_on: [tailscale]\n"
        login = {"TS_AUTHKEY": r["tail_key"], "TS_AUTH_ONCE": "true", "TS_USERSPACE": "false", "TS_ACCEPT_DNS": "false",
                 "TS_STATE_DIR": "/var/lib/tailscale", "TS_HOSTNAME": r["host"],
                 **({"TS_EXTRA_ARGS": f"--login-server={r['tail_server']}"} if r["tail_server"] else {})}  # fmt: skip
        before = (f"  tailscale:\n    image: {TAILSCALE}\n    restart: unless-stopped\n    cap_add: [NET_ADMIN, NET_RAW]\n"
                  f"    devices: [/dev/net/tun]\n    volumes: [\"tailscale:/var/lib/tailscale\"]\n    environment:\n"
                  + "".join(f'      {k}: "{v}"\n' for k, v in login.items()))  # fmt: skip
        after = "volumes:\n  tailscale: {}\n"
    return (f"# Keeps an offsite copy of your VM backups. Made by Selfhosted VMware Backup.\n"
            f"# This text holds keys. Whoever has it can read and change that copy.\n"
            f"services:\n{before}  offsite-backup:\n    image: {IMAGE}\n    restart: unless-stopped\n    cap_add: [NET_ADMIN]\n"
            f"    devices: [/dev/net/tun]\n{net}    volumes:\n      - type: bind\n        source: {folder}\n        target: /data\n"
            f"        bind: {{create_host_path: false}}\n    environment:\n"
            + "".join(f'      {k}: "{v}"\n' for k, v in env.items())
            + f"    command:\n      - sh\n      - -c\n      - |\n{script}\n{after}")  # fmt: skip


def state(rid: int, cfg: dict, why: str = "") -> dict:
    """How the link is, in words for the person who sets it up."""
    try:
        s = ask("status", name=name(rid))
    except LinkError as e:
        return {"state": "broken", "why": str(e)}
    if s["age"] is None or s["age"] > QUIET:
        if cfg.get("linked"):
            return {"state": "lost", "age": s["age"], "why": "The other NAS does not answer. Is it on, and does its internet work?"}
        return {"state": "waiting", "age": s["age"], "why": ""}
    return {"state": "ready" if cfg.get("linked") else "contact", "why": why, "expires": s.get("expires"),
            **{k: s[k] for k in ("age", "from")}}  # fmt: skip


def my_address() -> str:
    """This place's address on the internet. Only somebody outside can see it, so ask Cloudflare, and only when told to."""
    try:
        with urllib.request.urlopen("https://1.1.1.1/cdn-cgi/trace", timeout=8) as r:  # noqa: S310 # nosec B310 - fixed https address
            said = dict(ln.split("=", 1) for ln in r.read(4096).decode().splitlines() if "=" in ln)
        return said["ip"]
    except (OSError, ValueError, KeyError):
        raise LinkError("This server could not find out. Search the web for your IP address from a computer at this place.") from None

