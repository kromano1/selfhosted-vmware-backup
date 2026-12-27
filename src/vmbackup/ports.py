"""Where the console listens: HTTPS on 443, and plain HTTP on 80 only to send people there.

Up to version 1.7 the console was on port 8443. Guest agents, Windows apps, uptime monitors and bookmarks from then
still use that port, so a server that was updated answers there too until an administrator turns it off.
"""

from __future__ import annotations

import asyncio
import re
import socket
import threading

MAIN, OLD, HTTP = 443, 8443, 80
HOST = re.compile(r"^(?:[A-Za-z0-9._-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\])$")
PATH = re.compile(r"^/[!-~]{0,2000}$")


def bind(host: str, port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        s.listen(1024)
    except OSError:
        s.close()
        raise
    s.setblocking(False)
    return s


def choose(db, host: str, port: int | None) -> tuple[list[socket.socket], tuple[int, ...]]:
    """Open what the console listens on. The first port is the one to give to people."""
    if port:
        return [bind(host, port)], (port,)
    if db.setting("old_port") is None:  # the first start of a new server, or of one that comes from version 1.7 or older
        db.set_setting("old_port", bool(db.one("SELECT 1 FROM users")))
    try:
        socks, ports = [bind(host, MAIN)], (MAIN,)
    except OSError as e:
        print(f"Port {MAIN} cannot be used ({e.strerror}), so the console stays on port {OLD}", flush=True)
        return [bind(host, OLD)], (OLD,)
    if db.setting("old_port"):
        try:
            socks.append(bind(host, OLD))
            ports += (OLD,)
        except OSError as e:
            print(f"The old port {OLD} cannot be used: {e.strerror}", flush=True)
    return socks, ports


def answer(head: bytes, here: str, port: int) -> bytes:
    """The answer to one HTTP request, which is never anything but the way to the same page over HTTPS."""
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        return b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    asked = next((ln[5:].strip() for ln in lines[1:] if ln[:5].lower() == "host:"), "")
    name = re.sub(r":\d{1,5}$", "", asked)
    if not HOST.match(name):
        name = f"[{here}]" if ":" in here else here
    to = f"https://{name}{'' if port == MAIN else f':{port}'}{parts[1] if PATH.match(parts[1]) else '/'}"
    body = b"" if parts[0] == "HEAD" else f"This console is only available over HTTPS: {to}\n".encode()
    # Not to be remembered by the browser, because the port can change. 308 keeps the method, unlike 301.
    return (f"HTTP/1.1 308 Permanent Redirect\r\nLocation: {to}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n").encode() + body  # fmt: skip


class Redirect:
    """A listener that reads one short request, sends the redirect and hangs up. It knows nothing of the console."""

    MOST, WAIT = 100, 5  # connections at once, and seconds for one

    def __init__(self, sock: socket.socket, port: int):
        self.sock, self.port, self.now = sock, port, 0

    async def one(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.now += 1
        try:
            if self.now <= self.MOST:
                async with asyncio.timeout(self.WAIT):
                    head = await r.readuntil(b"\r\n\r\n")
                    w.write(answer(head, w.get_extra_info("sockname")[0], self.port))
                    await w.drain()
        except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            self.now -= 1
            w.close()

    async def run(self) -> None:
        srv = await asyncio.start_server(self.one, sock=self.sock, limit=8192)
        async with srv:
            await srv.serve_forever()


def redirect(host: str, http: int, port: int) -> None:
    """Send plain HTTP to HTTPS. The console works without it, so a port that is taken is only reported."""
    try:
        sock = bind(host, http)
    except OSError as e:
        print(f"HTTP on port {http} is not sent on to HTTPS: {e.strerror}", flush=True)
        return
    threading.Thread(target=lambda: asyncio.run(Redirect(sock, port).run()), daemon=True, name="redirect").start()
