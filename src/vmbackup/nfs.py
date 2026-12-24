"""A small NFSv3 server that presents restore points to ESXi as a writable datastore.

Reads come from the encrypted repository. Writes go to a sparse overlay file, so the backup is
never modified. It listens only while a recovery is active and answers only the ESXi hosts taking
part. NFSv3 has no real authentication, so that address list and a private network are the control.
"""

from __future__ import annotations

import errno
import hashlib
import mmap
import os
import socket
import stat
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

COW = 65536
MAXIO = 1 << 20
NFS, MOUNT, PORTMAP = 100003, 100005, 100000
FATTR = struct.Struct(">IIIIIQQIIQQIIIIII")
ERR = {
    errno.EPERM: 1, errno.ENOENT: 2, errno.EIO: 5, errno.EACCES: 13, errno.EEXIST: 17, errno.ENOTDIR: 20,
    errno.EISDIR: 21, errno.EINVAL: 22, errno.EFBIG: 27, errno.ENOSPC: 28, errno.EROFS: 30,
    errno.ENAMETOOLONG: 63, errno.ENOTEMPTY: 66, errno.ESTALE: 70, errno.ELOOP: 1,
}  # fmt: skip


class CowDisk:
    """A disk image that reads from a backup until a region is written."""

    def __init__(self, source, path: Path):
        self.source, self.path = source, path
        self.size = source.size
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.ftruncate(self.fd, self.size)
        n = max(1, (self.size + COW - 1) // COW)
        self.mfd = os.open(str(path) + ".map", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.ftruncate(self.mfd, n)
        self.map = mmap.mmap(self.mfd, n)
        self.locks = [threading.Lock() for _ in range(64)]
        self.served = 0  # bytes read by ESXi, to show how fast a move goes

    def pread(self, length: int, offset: int) -> bytes:
        end = min(self.size, offset + length)
        out = bytearray()
        while offset < end:
            i = offset // COW
            mine, j = self.map[i], i + 1
            while j * COW < end and self.map[j] == mine:
                j += 1
            n = min(end, j * COW) - offset
            out += os.pread(self.fd, n, offset) if mine else self.source.pread(n, offset)
            offset += n
        self.served += len(out)
        return bytes(out)

    def view(self, length: int, offset: int):
        """Read for sending: without copying, as long as nothing was written there."""
        if offset < self.size and self.map.find(b"\1", offset // COW, (min(self.size, offset + length) + COW - 1) // COW) < 0:
            data = self.source.view(length, offset)
            self.served += len(data)
            return data
        return self.pread(length, offset)

    def pwrite(self, data: bytes, offset: int) -> None:
        if offset + len(data) > self.size:
            raise OSError(errno.ENOSPC, "write past the end of the disk")
        pos = 0
        while pos < len(data):
            i, o = divmod(offset + pos, COW)
            n = min(COW - o, len(data) - pos)
            with self.locks[i % 64]:
                if not self.map[i]:
                    full = min(COW, self.size - i * COW)
                    if n < full:
                        old = bytearray(self.source.pread(full, i * COW))
                        old[o : o + n] = data[pos : pos + n]
                        os.pwrite(self.fd, old, i * COW)
                    else:
                        os.pwrite(self.fd, data[pos : pos + n], i * COW)
                    self.map[i] = 1  # only after the data is in place
                else:
                    os.pwrite(self.fd, data[pos : pos + n], offset + pos)
            pos += n

    def sync(self) -> None:
        os.fdatasync(self.fd)
        self.map.flush()

    def close(self) -> None:
        if hasattr(self.source, "close"):
            self.source.close()
        self.map.close()
        os.close(self.fd)
        os.close(self.mfd)


class Export:
    def __init__(self, name: str, root: Path, allowed: set[str]):
        self.name, self.root, self.allowed = name, root, allowed
        self.disks: dict[str, CowDisk] = {}
        # Derived from the name, so file handles held by ESXi survive a server restart.
        self.fsid = int.from_bytes(hashlib.sha256(name.encode()).digest()[:7], "big")
        self.paths: dict[int, str] = {root.stat().st_ino: ""}

    def add_disk(self, name: str, source) -> CowDisk:
        d = self.disks[name] = CowDisk(source, self.root / name)
        return d

    @property
    def served(self) -> int:
        return sum(d.served for d in self.disks.values())

    def close(self) -> None:
        for d in self.disks.values():
            d.close()


class X:
    """XDR reader."""

    def __init__(self, b: bytes):
        self.b, self.p = b, 0

    def u(self) -> int:
        v = struct.unpack_from(">I", self.b, self.p)[0]
        self.p += 4
        return v

    def q(self) -> int:
        v = struct.unpack_from(">Q", self.b, self.p)[0]
        self.p += 8
        return v

    def op(self, limit: int = MAXIO) -> bytes:
        n = self.u()
        if n > limit or self.p + n > len(self.b):
            raise ValueError("bad opaque length")
        v = self.b[self.p : self.p + n]
        self.p += (n + 3) & ~3
        return v


class Parts:
    """An answer with a large piece of data, which is sent without copying it into one string first."""

    def __init__(self, head: bytes, data):
        self.head, self.data = head, data

    def __radd__(self, b: bytes) -> Parts:
        return Parts(b + self.head, self.data)

    def send(self, c: socket.socket) -> None:
        pad = -len(self.data) % 4
        n = len(self.head) + len(self.data) + pad
        head = u32(0x80000000 | n) + self.head
        sent = c.sendmsg([head, self.data, bytes(pad)])
        if sent < n + 4:
            for part in (head, self.data, bytes(pad)):
                if sent < len(part):
                    c.sendall(memoryview(part)[sent:])
                sent = max(0, sent - len(part))


def opaque(b: bytes) -> bytes:
    return struct.pack(">I", len(b)) + b + bytes(-len(b) % 4)


u32 = struct.Struct(">I").pack


def _recvn(s: socket.socket, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        b = s.recv(n - len(out))
        if not b:
            raise ConnectionError
        out += b
    return bytes(out)


class NFSServer:
    def __init__(self, host: str = "0.0.0.0", port: int = 2049, portmap: bool = True):  # noqa: S104 # nosec B104
        self.exports: dict[str, Export] = {}
        self.verf = os.urandom(8)
        self.closed = False
        self.conns: set[socket.socket] = set()
        self.pool = ThreadPoolExecutor(16, thread_name_prefix="nfs")
        self.sock = socket.create_server((host, port), backlog=32)
        self.port = self.sock.getsockname()[1]
        self.pmap: socket.socket | None = None
        self.registered = False
        threading.Thread(target=self._accept, args=(self.sock,), daemon=True).start()
        if portmap and not self._register(True):
            # No rpcbind here, so answer port lookups ourselves.
            self.pmap = socket.create_server((host, 111))
            threading.Thread(target=self._accept, args=(self.pmap,), daemon=True).start()

    def _register(self, on: bool) -> bool:
        """Tell a local rpcbind where to find us. It accepts changes only from a reserved port."""
        try:
            for prog in (NFS, MOUNT):
                for call in (2, 1) if on else (2,):
                    with socket.socket() as s:
                        s.settimeout(3)
                        for p in range(1023, 900, -1):
                            try:
                                s.bind(("127.0.0.1", p))
                                break
                            except OSError:
                                continue
                        s.connect(("127.0.0.1", 111))
                        body = struct.pack(">6I", 1, 0, 2, PORTMAP, 2, call) + bytes(16)
                        body += struct.pack(">4I", prog, 3, 6, self.port)
                        s.sendall(u32(0x80000000 | len(body)) + body)
                        n = struct.unpack(">I", _recvn(s, 4))[0] & 0x7FFFFFFF
                        ok = _recvn(s, n)[-4:] == u32(1)
                        if call == 1 and not ok:
                            raise OSError("rpcbind refused the registration; is another NFS server running?")
            self.registered = on
            return True
        except ConnectionError:
            return False

    def close(self) -> None:
        self.closed = True
        if self.registered:
            self._register(False)
        for s in [self.sock, self.pmap, *self.conns]:
            if s:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                s.close()
        self.pool.shutdown(wait=True)

    # ------------------------------------------------------------------ RPC

    def _accept(self, srv: socket.socket) -> None:
        while not self.closed:
            try:
                c, addr = srv.accept()
            except OSError:
                return
            ip = addr[0]
            if not any(ip in e.allowed for e in list(self.exports.values())):
                c.close()
                continue
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
            self.conns.add(c)
            threading.Thread(target=self._serve, args=(c, ip), daemon=True).start()

    def _serve(self, c: socket.socket, ip: str) -> None:
        lock = threading.Lock()
        slots = threading.Semaphore(32)

        def answer(msg: bytes) -> None:
            try:
                r = self._rpc(msg, ip)
                if r is not None:
                    with lock:
                        if isinstance(r, Parts):
                            r.send(c)
                            return
                        c.sendall(u32(0x80000000 | len(r)) + r)
            except OSError:
                pass
            finally:
                slots.release()

        try:
            while True:
                msg, last = b"", False
                while not last:
                    h = struct.unpack(">I", _recvn(c, 4))[0]
                    last, n = bool(h >> 31), h & 0x7FFFFFFF
                    if len(msg) + n > MAXIO + 8192:
                        return
                    msg += _recvn(c, n)
                slots.acquire()
                self.pool.submit(answer, msg)
        except (OSError, RuntimeError):
            pass
        finally:
            self.conns.discard(c)
            c.close()

    def _rpc(self, msg: bytes, ip: str) -> bytes | Parts | None:
        try:
            x = X(msg)
            xid, kind, _, prog, ver, proc = (x.u() for _ in range(6))
            if kind != 0:
                return None
            x.u()
            x.op(400)
            x.u()
            x.op(400)
            head = struct.pack(">6I", xid, 1, 0, 0, 0, 0)
            if prog == PORTMAP and ver == 2:
                if proc == 0:
                    return head
                if proc == 3:
                    p = (x.u(), x.u(), x.u())
                    return head + u32(self.port if p[0] in (NFS, MOUNT) and p[1:] == (3, 6) else 0)
            elif prog == MOUNT and ver == 3:
                return head + self._mount(proc, x, ip)
            elif prog == NFS and ver == 3:
                fn = getattr(self, f"_p{proc}", None)
                if proc == 0:
                    return head
                if fn:
                    return head + self._call(fn, proc, x, ip)
            elif prog in (NFS, MOUNT):
                return struct.pack(">8I", xid, 1, 0, 0, 0, 2, 3, 3)
            return struct.pack(">6I", xid, 1, 0, 0, 0, 3 if prog in (NFS, MOUNT, PORTMAP) else 1)
        except (struct.error, ValueError, IndexError):
            return msg[:4] + struct.pack(">5I", 1, 0, 0, 0, 4)

    def _mount(self, proc: int, x: X, ip: str) -> bytes:
        if proc == 1:
            e = self.exports.get(x.op(1024).decode(errors="replace").strip("/"))
            if not e or ip not in e.allowed:
                return u32(13)
            return u32(0) + opaque(self._fh(e, e.root.stat().st_ino)) + struct.pack(">II", 1, 1)
        if proc == 5:
            out = b""
            for e in list(self.exports.values()):
                if ip in e.allowed:
                    out += u32(1) + opaque(f"/{e.name}".encode()) + u32(0)
            return out + u32(0)
        return u32(0) if proc == 2 else b""

    # failure bodies: how many empty optional-attribute fields follow the status, per procedure
    FAIL = {1: 0, 2: 2, 3: 1, 4: 1, 5: 1, 6: 1, 7: 2, 8: 2, 9: 2, 10: 2, 11: 2, 12: 2, 13: 2, 14: 4, 15: 3,
            16: 1, 17: 1, 18: 1, 19: 1, 20: 1, 21: 2}  # fmt: skip

    def _call(self, fn, proc: int, x: X, ip: str) -> bytes:
        try:
            return u32(0) + fn(x, ip)
        except OSError as e:
            return u32(ERR.get(e.errno or errno.EIO, 5)) + bytes(4 * self.FAIL.get(proc, 1))
        except (struct.error, ValueError):
            raise
        except Exception:  # noqa: BLE001 - damaged backup data must surface as an I/O error
            return u32(5) + bytes(4 * self.FAIL.get(proc, 1))

    # ------------------------------------------------------------------ handles and attributes

    @staticmethod
    def _fh(e: Export, ino: int) -> bytes:
        return struct.pack(">QQ", e.fsid, ino)

    def _resolve(self, fh: bytes, ip: str) -> tuple[Export, str]:
        if len(fh) != 16:
            raise OSError(errno.ESTALE, "")
        fsid, ino = struct.unpack(">QQ", fh)
        for e in list(self.exports.values()):
            if e.fsid == fsid:
                if ip not in e.allowed:
                    raise OSError(errno.EACCES, "")
                rel = e.paths.get(ino)
                if rel is not None:
                    try:
                        if os.lstat(e.root / rel).st_ino == ino:
                            return e, rel
                    except OSError:
                        pass
                for d, dirs, files in os.walk(e.root):
                    for n in dirs + files:
                        p = Path(d, n)
                        if os.lstat(p).st_ino == ino:
                            e.paths[ino] = str(p.relative_to(e.root))
                            return e, e.paths[ino]
        raise OSError(errno.ESTALE, "")

    @staticmethod
    def _name(raw: bytes) -> str:
        n = raw.decode("utf-8", "surrogateescape")
        if not n or n in (".", "..") or "/" in n or "\0" in n or n.endswith(".map"):
            raise OSError(errno.EACCES, "")
        if len(raw) > 255:
            raise OSError(errno.ENAMETOOLONG, "")
        return n

    def _attr(self, e: Export, rel: str) -> bytes:
        s = os.lstat(e.root / rel)
        t = 2 if stat.S_ISDIR(s.st_mode) else 1
        ts = []
        for ns in (s.st_atime_ns, s.st_mtime_ns, s.st_ctime_ns):
            ts += [ns // 10**9 & 0xFFFFFFFF, ns % 10**9]
        return FATTR.pack(
            t, stat.S_IMODE(s.st_mode), s.st_nlink, 0, 0, s.st_size, s.st_blocks * 512, 0, 0, e.fsid, s.st_ino, *ts
        )

    def _post(self, e: Export, rel: str) -> bytes:
        try:
            return u32(1) + self._attr(e, rel)
        except OSError:
            return u32(0)

    def _wcc(self, e: Export, rel: str) -> bytes:
        return u32(0) + self._post(e, rel)

    @staticmethod
    def _sattr(x: X) -> dict:
        r: dict = {}
        for k in ("mode", "uid", "gid"):
            if x.u():
                r[k] = x.u()
        if x.u():
            r["size"] = x.q()
        for k in ("atime", "mtime"):
            how = x.u()
            if how == 2:
                r[k] = x.u() * 10**9 + x.u()
            elif how == 1:
                r[k] = None
        return r

    def _apply(self, e: Export, rel: str, a: dict) -> None:
        p = e.root / rel
        if "size" in a and a["size"] != os.lstat(p).st_size:
            if rel in e.disks:
                raise OSError(errno.EPERM, "")
            fd = os.open(p, os.O_RDWR | os.O_NOFOLLOW)
            try:
                os.ftruncate(fd, a["size"])
            finally:
                os.close(fd)
        if "mode" in a:
            os.chmod(p, a["mode"] & 0o777 | (0o700 if p.is_dir() else 0o600))

    # ------------------------------------------------------------------ procedures

    def _p1(self, x, ip):  # GETATTR
        return self._attr(*self._resolve(x.op(64), ip))

    def _p2(self, x, ip):  # SETATTR
        e, rel = self._resolve(x.op(64), ip)
        self._apply(e, rel, self._sattr(x))
        return self._wcc(e, rel)

    def _child(self, x, ip) -> tuple[Export, str, str]:
        e, d = self._resolve(x.op(64), ip)
        n = self._name(x.op(1024))
        return e, d, f"{d}/{n}" if d else n

    def _p3(self, x, ip):  # LOOKUP
        e, d = self._resolve(x.op(64), ip)
        raw = x.op(1024)
        if raw == b".":
            rel = d
        elif raw == b"..":
            rel = d.rsplit("/", 1)[0] if "/" in d else ""
        else:
            n = self._name(raw)
            rel = f"{d}/{n}" if d else n
        ino = os.lstat(e.root / rel).st_ino
        e.paths[ino] = rel
        return opaque(self._fh(e, ino)) + self._post(e, rel) + self._post(e, d)

    def _p4(self, x, ip):  # ACCESS
        e, rel = self._resolve(x.op(64), ip)
        return self._post(e, rel) + u32(x.u() & 0x3F)

    def _p6(self, x, ip):  # READ
        e, rel = self._resolve(x.op(64), ip)
        off, n = x.q(), min(x.u(), MAXIO)
        if rel in e.disks:
            data, size = e.disks[rel].view(n, off), e.disks[rel].size
        else:
            fd = os.open(e.root / rel, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                data, size = os.pread(fd, n, off), os.fstat(fd).st_size
            finally:
                os.close(fd)
        return self._post(e, rel) + struct.pack(">II", len(data), off + len(data) >= size) + Parts(u32(len(data)), data)

    def _p7(self, x, ip):  # WRITE
        e, rel = self._resolve(x.op(64), ip)
        off, _, how, data = x.q(), x.u(), x.u(), x.op()
        if rel in e.disks:
            e.disks[rel].pwrite(data, off)
            if how:
                e.disks[rel].sync()
        else:
            fd = os.open(e.root / rel, os.O_RDWR | os.O_NOFOLLOW)
            try:
                os.pwrite(fd, data, off)
                if how:
                    os.fdatasync(fd)
            finally:
                os.close(fd)
        return self._wcc(e, rel) + struct.pack(">II", len(data), 2 if how else 0) + self.verf

    def _made(self, e, d, rel) -> bytes:
        ino = os.lstat(e.root / rel).st_ino
        e.paths[ino] = rel
        return u32(1) + opaque(self._fh(e, ino)) + self._post(e, rel) + self._wcc(e, d)

    def _p8(self, x, ip):  # CREATE
        e, d, rel = self._child(x, ip)
        how = x.u()
        p = e.root / rel
        if how == 2:
            v = x.b[x.p : x.p + 8]
            stamp = int.from_bytes(v, "big") & 0x3FFFFFFF
            try:
                os.close(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
                os.utime(p, ns=(stamp * 10**9, stamp * 10**9))
            except FileExistsError:
                if os.lstat(p).st_mtime_ns != stamp * 10**9:  # not a retry of the same request
                    raise
        else:
            a = self._sattr(x)
            os.close(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_EXCL if how == 1 else 0), 0o600))
            self._apply(e, rel, a)
        return self._made(e, d, rel)

    def _p9(self, x, ip):  # MKDIR
        e, d, rel = self._child(x, ip)
        os.mkdir(e.root / rel, 0o700)
        return self._made(e, d, rel)

    def _p12(self, x, ip):  # REMOVE
        e, d, rel = self._child(x, ip)
        if rel in e.disks:
            raise OSError(errno.EPERM, "")
        os.unlink(e.root / rel)
        return self._wcc(e, d)

    def _p13(self, x, ip):  # RMDIR
        e, d, rel = self._child(x, ip)
        os.rmdir(e.root / rel)
        return self._wcc(e, d)

    def _p14(self, x, ip):  # RENAME
        e, d1, a = self._child(x, ip)
        e2, d2, b = self._child(x, ip)
        if e is not e2 or a in e.disks or b in e.disks:
            raise OSError(errno.EPERM, "")
        os.rename(e.root / a, e.root / b)
        e.paths[os.lstat(e.root / b).st_ino] = b
        return self._wcc(e, d1) + self._wcc(e, d2)

    def _list(self, x, ip, plus: bool):
        e, d = self._resolve(x.op(64), ip)
        cookie, _ = x.q(), x.q()
        limit = min(x.u() if not plus else (x.u(), x.u())[1], MAXIO)
        up = d.rsplit("/", 1)[0] if "/" in d else ""
        names = [(".", d), ("..", up)]
        names += [(n, f"{d}/{n}" if d else n) for n in sorted(os.listdir(e.root / d)) if not n.endswith(".map")]
        out, eof = b"", True
        for i, (n, rel) in enumerate(names[cookie:], cookie + 1):
            try:
                ino = os.lstat(e.root / rel).st_ino
            except FileNotFoundError:
                continue
            item = u32(1) + struct.pack(">Q", ino) + opaque(os.fsencode(n)) + struct.pack(">Q", i)
            if plus:
                e.paths[ino] = rel
                item += self._post(e, rel) + u32(1) + opaque(self._fh(e, ino))
            if len(out) + len(item) > limit - 256:
                eof = False
                break
            out += item
        return self._post(e, d) + bytes(8) + out + u32(0) + u32(eof)

    def _p16(self, x, ip):
        return self._list(x, ip, False)

    def _p17(self, x, ip):
        return self._list(x, ip, True)

    def _p18(self, x, ip):  # FSSTAT
        e, rel = self._resolve(x.op(64), ip)
        s = os.statvfs(e.root)
        free = s.f_bavail * s.f_frsize
        total = s.f_blocks * s.f_frsize + sum(d.size for d in e.disks.values())
        return self._post(e, rel) + struct.pack(">6QI", total, free, free, 1 << 20, 1 << 19, 1 << 19, 0)

    def _p19(self, x, ip):  # FSINFO
        e, rel = self._resolve(x.op(64), ip)
        io = 262144
        return self._post(e, rel) + struct.pack(">7IQIII", io, io, 4096, io, io, 4096, 65536, 1 << 62, 0, 1, 0x18)

    def _p20(self, x, ip):  # PATHCONF
        e, rel = self._resolve(x.op(64), ip)
        return self._post(e, rel) + struct.pack(">6I", 1, 255, 1, 1, 0, 1)

    def _p21(self, x, ip):  # COMMIT
        e, rel = self._resolve(x.op(64), ip)
        if rel in e.disks:
            e.disks[rel].sync()
        return self._wcc(e, rel) + self.verf
