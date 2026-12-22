"""A minimal read-only NBD server on a private Unix socket.

It lets the libguestfs appliance read a restore point as if it were a disk, without
root, kernel modules, or ever writing the whole image to disk.
"""

from __future__ import annotations

import os
import socket
import struct
import threading
from typing import Protocol

NBDMAGIC = 0x4E42444D41474943
IHAVEOPT = 0x49484156454F5054
OPT_REPLY = 0x0003E889045565A9
REQ, REP = 0x25609513, 0x67446698
F_HAS, F_RO, F_MULTI = 1, 2, 256
FLAGS = F_HAS | F_RO | F_MULTI
MAX_READ = 32 << 20


class Source(Protocol):
    size: int

    def pread(self, length: int, offset: int) -> bytes: ...


def _recv(s: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        b = s.recv(n - len(buf))
        if not b:
            raise ConnectionError
        buf += b
    return bytes(buf)


class NBDServer:
    def __init__(self, source: Source, path: str):
        self.source, self.path = source, path
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            self.sock.bind(path)
        finally:
            os.umask(old)
        self.sock.listen(8)
        self.errors = 0
        self.last_error = ""
        threading.Thread(target=self._accept, daemon=True, name="nbd").start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(c,), daemon=True, name="nbd-client").start()

    def _client(self, c: socket.socket) -> None:
        with c:
            try:
                if self._negotiate(c):
                    self._transmit(c)
            except (OSError, struct.error):
                pass

    def _negotiate(self, c: socket.socket) -> bool:
        c.sendall(struct.pack(">QQH", NBDMAGIC, IHAVEOPT, 3))
        no_zeroes = struct.unpack(">I", _recv(c, 4))[0] & 2

        def reply(opt: int, kind: int, data: bytes = b"") -> None:
            c.sendall(struct.pack(">QIII", OPT_REPLY, opt, kind, len(data)) + data)

        while True:
            magic, opt, n = struct.unpack(">QII", _recv(c, 16))
            if magic != IHAVEOPT or n > 65536:
                return False
            _recv(c, n)
            if opt == 1:  # EXPORT_NAME
                c.sendall(struct.pack(">QH", self.source.size, FLAGS) + (b"" if no_zeroes else bytes(124)))
                return True
            if opt == 2:  # ABORT
                reply(opt, 1)
                return False
            if opt == 3:  # LIST
                reply(opt, 2, struct.pack(">I", 0))
                reply(opt, 1)
            elif opt in (6, 7):  # INFO, GO
                reply(opt, 3, struct.pack(">HQH", 0, self.source.size, FLAGS))
                reply(opt, 3, struct.pack(">HIII", 3, 1, 65536, MAX_READ))
                reply(opt, 1)
                if opt == 7:
                    return True
            else:
                reply(opt, 0x80000001)

    def _transmit(self, c: socket.socket) -> None:
        while True:
            magic, _, cmd, handle, off, n = struct.unpack(">IHHQQI", _recv(c, 28))
            if magic != REQ:
                return
            if cmd == 2:  # DISC
                return
            err, data = 0, b""
            if cmd == 0:
                if n > MAX_READ or off + n > self.source.size:
                    err = 22
                else:
                    try:
                        data = self.source.pread(n, off)
                    except Exception as e:  # noqa: BLE001 - any failure must become an I/O error, not bad data
                        self.errors += 1
                        self.last_error = str(e)
                        err = 5
            elif cmd == 1:
                _recv(c, n)
                err = 1
            elif cmd != 3:
                err = 1
            c.sendall(struct.pack(">IIQ", REP, err, handle) + data)

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
