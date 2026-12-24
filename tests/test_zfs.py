"""What a real ZFS, the filesystem of TrueNAS, makes of a repository. CI makes the pool; see ci.yml."""

import os
import secrets
import subprocess
from pathlib import Path

import pytest

from vmbackup.repository import BLOCK_SIZE, Repository, Session

POOL = os.environ.get("VMBACKUP_ZPOOL")
pytestmark = pytest.mark.skipif(not POOL, reason="set VMBACKUP_ZPOOL to a pool with compression and deduplication")


def zfs(*args) -> str:
    subprocess.run(["sync"], check=True)
    subprocess.run(["sudo", "zpool", "sync", POOL], check=True)
    return subprocess.run(["sudo", *args], check=True, capture_output=True, text=True).stdout.strip()


def space(name: str) -> int:
    return int(zfs("zfs", "get", "-Hpo", "value", "used", f"{POOL}/{name}"))


def fill(name: str, plain: bool, tmp_path, blocks: list[bytes]) -> None:
    zfs("zfs", "create", f"{POOL}/{name}")
    zfs("chown", str(os.getuid()), f"/{POOL}/{name}")
    r = Repository.create(Path(f"/{POOL}/{name}/repo"), "", tmp_path / name)
    r.plain = plain
    with Session(r) as s:
        for b in blocks:
            s.add(b)
    r.close()


def test_the_nas_can_shrink_what_is_left_to_it(tmp_path):
    half = [secrets.token_bytes(BLOCK_SIZE // 2) + bytes([65 + i % 20]) * (BLOCK_SIZE // 2) for i in range(80)]
    size = len(half) * BLOCK_SIZE

    fill("one", True, tmp_path, half)
    assert space("one") < 0.65 * size, "it compresses"
    allocated = lambda: int(zfs("zpool", "list", "-Hpo", "allocated", POOL))  # noqa: E731
    before = allocated()
    fill("two", True, tmp_path, half)
    assert allocated() - before < 0.1 * size, "a second repository with the same data costs next to nothing"

    before = allocated()
    fill("three", False, tmp_path, half)
    more = allocated() - before
    assert 0.4 * size < more < 0.65 * size, "compressed here already, and sealed, so the NAS finds nothing more"
