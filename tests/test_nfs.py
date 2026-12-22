import os
import secrets
import shutil
import subprocess

import pytest

from vmbackup.nfs import Export, NFSServer


class Mem:
    def __init__(self, data):
        self.data, self.size = data, len(data)

    def pread(self, n, off):
        return self.data[off : off + n]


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
