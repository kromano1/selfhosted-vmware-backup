"""The volumes of an Ubuntu-like disk get the same names from a short look as from a full inspection."""

import io
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from vmbackup.guestfs import HELPER, GuestFS

SCRIPT = """
part-init /dev/sda gpt
part-add /dev/sda p 2048 411647
part-add /dev/sda p 411648 -2048
mkfs ext4 /dev/sda1 label:BOOT
pvcreate /dev/sda2
vgcreate vg0 /dev/sda2
lvcreate root vg0 500
lvcreate data vg0 300
mkfs ext4 /dev/vg0/root
mkfs ext4 /dev/vg0/data
mount /dev/vg0/root /
mkdir-p /usr/lib
mkdir /bin
mkdir /etc
mkdir /boot
write /usr/lib/os-release "NAME=Ubuntu\\nID=ubuntu\\nVERSION_ID=24.04\\nPRETTY_NAME=\\"Ubuntu 24.04 LTS\\"\\n"
ln-s ../usr/lib/os-release /etc/os-release
write /etc/fstab "/dev/vg0/root / ext4 defaults 0 1\\nLABEL=BOOT /boot ext4 defaults 0 2\\n"
"""


class Image:
    def __init__(self, path: Path):
        self.f, self.size = path.open("rb"), path.stat().st_size

    def pread(self, length, offset):
        self.f.seek(offset)
        return self.f.read(length)


@pytest.mark.skipif(not shutil.which("guestfish"), reason="libguestfs is not installed")
def test_volume_names_and_order(tmp_path):
    img = tmp_path / "disk.img"
    with img.open("wb") as f:
        f.truncate(1200 << 20)
    subprocess.run(["guestfish", "--format=raw", "-a", img], input="run\n" + SCRIPT, text=True, check=True,
                   env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LIBGUESTFS_BACKEND": "direct", "HOME": str(tmp_path)})  # fmt: skip
    seen = []
    for quick in (True, False):
        fs = GuestFS([Image(img)], tmp_path / "work", quick=quick)
        try:
            seen.append([(v["name"], v["id"]) for v in fs.volumes])
            assert "Ubuntu 24.04" in fs.os
            assert "fstab" in [e["p"] for e in fs.ls("/dev/vg0/root", "/etc")]
        finally:
            fs.close()
    names = [("/", "/dev/vg0/root"), ("/dev/vg0/data", "/dev/vg0/data"), ("/boot", "/dev/sda1")]
    assert seen == [names, names]


@pytest.mark.parametrize("fails", [1, 2])
def test_the_helper_machine_gets_a_second_try(fails, monkeypatch):
    made = []

    class Machine:
        def __init__(self, **kw):
            made.append(self)
            self.drives, self.tell = 0, None

        def add_drive_opts(self, *a, **kw):
            self.drives += 1

        def set_event_callback(self, f, events):
            self.tell = f

        def launch(self):
            if len(made) <= fails:
                if self.tell:
                    self.tell(0, 0, "qemu: no memory\n", [])
                raise RuntimeError("guestfs_launch failed.\nThis usually means...")

        def __getattr__(self, name):  # close, set_memsize and so on
            return lambda *a: None

    fake = types.SimpleNamespace(GuestFS=Machine, EVENT_APPLIANCE=1, EVENT_LIBRARY=2)
    monkeypatch.setitem(sys.modules, "guestfs", fake)
    monkeypatch.setattr(sys, "stdin", io.StringIO())  # it answers questions until there are no more
    helper: dict = {}
    exec(compile(HELPER.read_text(), str(HELPER), "exec"), helper)  # noqa: S102
    if fails == 1:
        helper["start"](["a", "b"], 1)
    else:
        with pytest.raises(RuntimeError, match=r"^guestfs_launch failed\. \| qemu: no memory$"):
            helper["start"](["a", "b"], 1)
    assert [m.drives for m in made] == [2, 2]
