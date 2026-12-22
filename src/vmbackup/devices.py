"""Map a hot-added virtual disk to its Linux block device, and read or write it safely."""

from __future__ import annotations

import fcntl
import os
import stat
import struct
import time
from pathlib import Path

from .vsphere import Attached

SYS = Path("/sys/block")
BLKGETSIZE64 = 0x80081272


class DeviceError(Exception):
    pass


class LinuxDevices:
    """Finds disks by the SCSI WWID that ESXi derives from the VMDK UUID (needs disk.EnableUUID)."""

    def snapshot(self) -> set[str]:
        return {d.name for d in SYS.iterdir() if d.name.startswith("sd")}

    def find(self, att: Attached, before: set[str], timeout: float = 60) -> str:
        want = "naa." + att.uuid.replace("-", "").replace(" ", "").lower()
        end = time.monotonic() + timeout
        while True:
            hits = []
            for name in self.snapshot() - before:
                try:
                    wwid = (SYS / name / "device" / "wwid").read_text().strip().lower()
                    size = int((SYS / name / "size").read_text()) * 512
                    target = int((SYS / name / "device").resolve().name.split(":")[2])
                except (OSError, ValueError, IndexError):
                    continue
                # All three must agree. Writing to the wrong disk is the worst thing this could do.
                if wwid == want and size == att.capacity and target == att.unit:
                    hits.append(name)
            if len(hits) == 1 and Path("/dev", hits[0]).exists():
                return f"/dev/{hits[0]}"
            if len(hits) > 1:
                raise DeviceError(f"More than one new device matches disk {att.uuid}; refusing to guess")
            if time.monotonic() > end:
                raise DeviceError(
                    "The hot-added disk did not appear in Linux. Check that disk.EnableUUID is TRUE on the backup "
                    "server VM and that it uses a VMware Paravirtual SCSI controller."
                )
            time.sleep(0.5)


class BlockDevice:
    """Positional I/O on a device or image file. Thread-safe, because it only uses pread and pwrite."""

    def __init__(self, path: str, writable: bool = False):
        self.path = path
        self.writable = writable
        flags = (os.O_RDWR if writable else os.O_RDONLY) | os.O_CLOEXEC
        self.is_block = stat.S_ISBLK(os.stat(path).st_mode)
        if writable and self.is_block:
            flags |= os.O_EXCL  # fails if the kernel has the disk mounted or claimed by LVM/MD
        self.fd = os.open(path, flags)
        if self.is_block:
            self.size = struct.unpack("Q", fcntl.ioctl(self.fd, BLKGETSIZE64, b"\0" * 8))[0]
        else:
            self.size = os.fstat(self.fd).st_size

    def pread(self, length: int, offset: int) -> bytes:
        out = bytearray()
        while len(out) < length:
            b = os.pread(self.fd, length - len(out), offset + len(out))
            if not b:
                raise DeviceError(f"Unexpected end of {self.path} at {offset + len(out)}")
            out += b
        return bytes(out)

    def pwrite(self, data: bytes, offset: int) -> None:
        view = memoryview(data)
        while view:
            n = os.pwrite(self.fd, view, offset)
            view, offset = view[n:], offset + n

    def drop_cache(self, offset: int, length: int) -> None:
        os.posix_fadvise(self.fd, offset, length, os.POSIX_FADV_DONTNEED)

    def flush(self) -> None:
        os.fsync(self.fd)

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
