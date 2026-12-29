"""Command line: run the server, and recover backups without it."""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import __version__, offsite


def pin_of(cert: Path) -> str:
    """The certificate's key in the form that curl takes, so that another program can be sure that it talks to this server."""
    import base64
    import hashlib

    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    key = x509.load_pem_x509_certificate(cert.read_bytes()).public_key()
    raw = hashlib.sha256(key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).digest()
    return base64.urlsafe_b64encode(raw).decode()


def make_certificate(cert: Path, key: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    k = ec.generate_private_key(ec.SECP256R1())
    host = socket.gethostname()
    names: list[x509.GeneralName] = [x509.DNSName(host), x509.DNSName(socket.getfqdn()), x509.DNSName("localhost")]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            names.append(x509.IPAddress(ipaddress.ip_address(s.getsockname()[0])))
    except OSError:
        pass
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host[:64])])
    now = datetime.now(UTC)
    c = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(k.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=825)).add_extension(x509.SubjectAlternativeName(names), False)
        .add_extension(x509.BasicConstraints(False, None), True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False).sign(k, hashes.SHA256())
    )  # fmt: skip
    for path, data in ((key, k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption())),
                       (cert, c.public_bytes(serialization.Encoding.PEM))):  # fmt: skip
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)


def fingerprint_of(cert: Path) -> str:
    import hashlib
    import ssl

    pem = cert.read_text()
    first = pem[pem.index("-----BEGIN CERTIFICATE") :].split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n"
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(first)).hexdigest()


def open_db(state: Path):
    from .db import Database, load_master_key

    return Database(state / "vmbackup.db", load_master_key(state / "master.key"))


def tell_systemd(text: str) -> None:
    """Tell systemd the console answers now. The installer goes back to the old version if this never comes."""
    where = os.environ.pop("NOTIFY_SOCKET", "")
    if where:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(text.encode(), "\0" + where[1:] if where.startswith("@") else where)


def serve(a) -> int:
    import uvicorn

    from . import clock, instant, ports
    from .api import create_app
    from .engine import Engine

    os.umask(0o077)
    state = a.state
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = open_db(state)
    clock.apply(db)
    cert, key = a.cert or state / "tls.crt", a.key or state / "tls.key"
    if not a.cert and not cert.exists():
        make_certificate(cert, key)
    fp = fingerprint_of(cert)
    socks, open_on = ports.choose(db, a.listen, a.port)
    port = open_on[0]
    (state / "port").write_text(str(port))  # for the installer, which prints the address
    token = state / "setup-code"
    if not db.one("SELECT 1 FROM users"):
        if not token.exists():
            token.write_text(secrets.token_hex(12))
        address = socket.gethostname() + ("" if port == ports.MAIN else f":{port}")
        print(f"First-time setup: open https://{address} and enter the code in {token}", flush=True)
    print(f"Certificate SHA-256: {fp}", flush=True)
    engine = Engine(db, state)
    engine.ports = open_on
    engine.pin = pin_of(cert)

    def begin() -> None:
        instant.resume(engine)
        engine.recover()
        instant.carry_on(engine)
        engine.scheduler()

    app = create_app(db, engine, token, fp)
    engine.warm()
    engine.machine.start()
    threading.Thread(target=engine.line.run, args=(engine.stop, lambda: offsite.line_used(engine)), daemon=True, name="line").start()
    threading.Thread(target=begin, daemon=True, name="scheduler").start()
    cfg = uvicorn.Config(
        app, host=a.listen, port=port, ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="warning",
        proxy_headers=False, server_header=False, date_header=True, timeout_keep_alive=30, limit_concurrency=400,
        h11_max_incomplete_event_size=65536,
    )  # fmt: skip
    cfg.load()
    import ssl

    cfg.ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    cfg.ssl.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")

    class Server(uvicorn.Server):
        async def startup(self, sockets=None) -> None:
            await super().startup(sockets)
            if self.started:
                tell_systemd("READY=1")

    if a.http_port:
        ports.redirect(a.listen, a.http_port, port)
    Server(cfg).run(sockets=socks)
    engine.stop.set()
    return 0


def _passphrase() -> str:
    return os.environ.get("VMBACKUP_PASSPHRASE") or getpass.getpass("Repository passphrase: ")


def recover(a) -> int:
    """Disaster recovery: needs only the repository folder and its passphrase."""
    from .repository import BLOCK_SIZE, HOLE, DiskReader, Repository, needs_passphrase

    with tempfile.TemporaryDirectory() as cache:
        repo = Repository.open(a.repo, _passphrase() if needs_passphrase(a.repo) else "", Path(cache), read_only=True)
        pts = repo.list_points()
        if not a.point:
            for p in pts:
                when = datetime.fromtimestamp(p["created"]).strftime("%Y-%m-%d %H:%M")
                print(f"{p['id']}  {when}  {p['kind']:8} {p.get('consistency', ''):11} {p['vm_name']}")
            return 0
        p = next((x for x in pts if x["id"] == a.point), None)
        if not p:
            print("Restore point not found", file=sys.stderr)
            return 1
        out = Path(a.out or p["id"])
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        if p["kind"] == "files":
            base = out.resolve()
            for e in repo.iter_files(p):
                dst = base / e["p"].lstrip("/").replace(":", "")
                if not dst.resolve().is_relative_to(base):
                    continue
                if e["k"] == "d":
                    dst.mkdir(parents=True, exist_ok=True)
                elif e["k"] == "f":
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with open(dst, "wb") as f:
                        for c in e.get("c", []):
                            f.write(repo.get(bytes.fromhex(c)))
                    os.utime(dst, ns=(e["t"], e["t"]))
            print(f"Files written to {out}")
            return 0
        import json

        (out / "vm.json").write_text(json.dumps(p["config"], indent=1))
        for i, d in enumerate(p["disks"]):
            r = DiskReader(repo, d)
            img = out / f"disk{i}.raw"
            with open(img, "wb") as f:
                f.truncate(r.size)
                for n in range(r.map.blocks):
                    if r.map[n] != HOLE:
                        f.seek(n * BLOCK_SIZE)
                        f.write(r.block(n))
            print(f"{d['label']} -> {img}")
        print("Turn a disk into a VMDK with: qemu-img convert -O vmdk -o subformat=streamOptimized disk0.raw disk0.vmdk")
    return 0


def admin(a) -> int:
    from .auth import Auth, AuthError

    db = open_db(a.state)
    if a.action == "restore-settings":
        from .watch import load_settings

        load_settings(Path(a.file), _passphrase(), db)
        print("Settings restored. Start the service and sign in with your old account.")
        return 0
    u = db.one("SELECT id,name,source FROM users WHERE name=?", a.user or "")
    if not u:
        print("User not found", file=sys.stderr)
        return 1
    if a.action == "reset-mfa":
        db.x("UPDATE users SET mfa=0, totp=NULL, totp_last=0, recovery='[]' WHERE id=?", u["id"])
    else:
        try:
            Auth(db).set_password(u["id"], getpass.getpass("New password: "), must_change=True)
        except AuthError as e:
            print(e, file=sys.stderr)
            return 1
    db.x("DELETE FROM sessions WHERE user=?", u["id"])
    db.x("DELETE FROM throttle")
    db.audit("(server console)", "local", a.action, u["name"])
    print("Done")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="vmbackup", description="Selfhosted VMware Backup")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the server")
    s.add_argument("--state", type=Path, default=Path("/var/lib/vmbackup"))
    s.add_argument("--listen", default="0.0.0.0")  # noqa: S104 # nosec B104 - a network service
    s.add_argument("--port", type=int, help="for the console, instead of 443")
    s.add_argument("--http-port", type=int, default=80, help="where plain HTTP is sent on to HTTPS; 0 for nowhere")
    s.add_argument("--cert", type=Path)
    s.add_argument("--key", type=Path)
    s.set_defaults(fn=serve)
    r = sub.add_parser("recover", help="read a repository without a server")
    r.add_argument("repo")
    r.add_argument("--point", help="restore point to extract; leave out to list them")
    r.add_argument("--out")
    r.set_defaults(fn=recover)
    d = sub.add_parser("admin", help="account rescue, and restoring settings to a new server")
    d.add_argument("action", choices=["reset-mfa", "reset-password", "restore-settings"])
    d.add_argument("--user")
    d.add_argument("--file")
    d.add_argument("--state", type=Path, default=Path("/var/lib/vmbackup"))
    d.set_defaults(fn=admin)
    a = p.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    time.tzset()
    sys.exit(main())
