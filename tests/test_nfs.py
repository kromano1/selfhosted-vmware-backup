import os
import secrets
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from vmbackup.nfs import CowDisk, Export, NFSServer
from vmbackup.repository import BLOCK_SIZE as MB
from vmbackup.repository import HOLE, BlockMap, DiskReader, IntegrityError, Repository, Session


class Mem:
    def __init__(self, data):
        self.data, self.size = data, len(data)

    def pread(self, n, off):
        return self.data[off : off + n]

    view = pread


@pytest.fixture
def served(tmp_path):
    root = tmp_path / "x"
    root.mkdir()
    data = secrets.token_bytes((5 << 20) + 512)
    s = NFSServer("127.0.0.1", 0, portmap=False)
    e = Export("ir1", root, {"127.0.0.1"})
    e.add_disk("disk0-flat.vmdk", Mem(data))
    (root / "disk0.vmdk").write_text("descriptor")
    s.exports["ir1"] = e
    yield s, e, data
    s.close()
    e.close()


def test_copy_on_write(served):
    _, e, data = served
    d = e.disks["disk0-flat.vmdk"]
    want = bytearray(data)
    for off, n in [(0, 512), (70000, 10), (65530, 20), (1 << 20, 200000), (len(data) - 512, 512)]:
        b = secrets.token_bytes(n)
        d.pwrite(b, off)
        want[off : off + n] = b
    assert d.pread(d.size, 0) == bytes(want)
    assert e.disks["disk0-flat.vmdk"].source.data == data, "the backup itself is untouched"


@pytest.mark.skipif(not shutil.which("nfs-cp"), reason="libnfs-utils is not installed")
def test_real_client_library(served, tmp_path):
    s, _, data = served
    q = f"?nfsport={s.port}&mountport={s.port}&version=3"
    ls = subprocess.run(["nfs-ls", f"nfs://127.0.0.1/ir1{q}"], capture_output=True, text=True)
    assert "disk0-flat.vmdk" in ls.stdout, ls
    out = tmp_path / "o"
    subprocess.run(["nfs-cp", f"nfs://127.0.0.1/ir1/disk0-flat.vmdk{q}", str(out)], check=True, capture_output=True)
    assert out.read_bytes() == data
    (tmp_path / "in").write_bytes(b"z" * 100000)
    subprocess.run(["nfs-cp", str(tmp_path / "in"), f"nfs://127.0.0.1/ir1/new.log{q}"], check=True, capture_output=True)
    assert (served[1].root / "new.log").read_bytes() == b"z" * 100000


def test_other_hosts_are_refused(served):
    s, e, _ = served
    e.allowed = {"192.0.2.1"}
    r = subprocess.run(
        ["nfs-ls", f"nfs://127.0.0.1/ir1?nfsport={s.port}&mountport={s.port}"], capture_output=True, text=True, timeout=30
    )
    assert "disk0" not in r.stdout


@pytest.mark.parametrize("n", [b"..", b"a/b", b"", b"x\0", b"disk0-flat.vmdk.map"])
def test_names_cannot_escape(n):
    with pytest.raises(OSError):
        NFSServer._name(n)


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to mount")
def test_kernel_client(served, tmp_path):
    s, e, data = served
    m = tmp_path / "m"
    m.mkdir()
    opts = f"vers=3,proto=tcp,port={s.port},mountport={s.port},mountproto=tcp,nolock"
    if subprocess.run(["mount", "-t", "nfs", "-o", opts, "127.0.0.1:/ir1", str(m)], capture_output=True).returncode:
        pytest.skip("this kernel cannot mount NFS")
    try:
        f = m / "disk0-flat.vmdk"
        assert f.read_bytes() == data
        with open(f, "r+b") as h:
            h.seek(12345)
            h.write(b"changed")
        (m / "vm").mkdir()
        (m / "vm" / "a.vmx").write_text("x")
        (m / "vm" / "a.vmx").rename(m / "vm" / "b.vmx")
        assert os.listdir(m / "vm") == ["b.vmx"]
        (m / "vm" / "b.vmx").unlink()
        (m / "vm").rmdir()
    finally:
        subprocess.run(["umount", str(m)], check=True)
    assert e.disks["disk0-flat.vmdk"].pread(7, 12345) == b"changed"


@pytest.fixture
def disk(tmp_path):
    repo = Repository.create(tmp_path / "r", "", tmp_path / "c")
    data = [secrets.token_bytes(MB) if i % 3 else None for i in range(40)] + [secrets.token_bytes(5000)]
    with Session(repo) as s:
        m = BlockMap(40 * MB + 5000)
        for i, d in enumerate(data):
            m[i] = s.add(d) if d else HOLE
        seg = m.save(s)
        s.flush()
    yield repo, {"capacity": 40 * MB + 5000, "segments": seg}, b"".join(d or bytes(MB) for d in data)
    repo.close()


def test_reading_ahead_gives_the_same_data(disk, tmp_path):
    repo, spec, data = disk
    fetched, real = [], repo.get
    repo.get = lambda cid: fetched.append(cid) or real(cid)
    r = DiskReader(repo, spec, cache_blocks=64, ahead=8)
    d = CowDisk(r, tmp_path / "o.vmdk")
    parts = [(off, 65536) for off in range(0, len(data), 65536)]
    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(lambda p: bytes(d.view(p[1], p[0])), parts))
    assert b"".join(got) == data and d.served == len(data)
    assert len(fetched) == len(set(fetched)), "no block is fetched and decrypted twice"
    for off, n in [(MB - 10, 20), (len(data) - 3, 100), (len(data), 10), (3 * MB, MB), (0, 3 * MB)]:
        assert bytes(d.view(n, off)) == data[off : off + n]
    d.pwrite(b"new", 2 * MB + 7)
    assert bytes(d.view(10, 2 * MB + 5)) == data[2 * MB + 5 : 2 * MB + 7] + b"new" + data[2 * MB + 10 : 2 * MB + 15]
    d.close()


def test_a_damaged_block_is_an_error_for_everybody_who_waits(disk):
    repo, spec, _ = disk
    r = DiskReader(repo, spec, ahead=8)

    def broken(cid):
        time.sleep(0.05)
        raise IntegrityError("damaged")

    repo.get = broken
    with ThreadPoolExecutor(4) as ex:
        jobs = [ex.submit(r.view, 10, MB) for _ in range(4)]
        assert all(isinstance(j.exception(), IntegrityError) for j in jobs)
    assert not r._busy, "and the next one tries again"
    r.close()
