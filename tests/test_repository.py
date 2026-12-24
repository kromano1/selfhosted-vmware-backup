import os
import secrets
import time

import pytest

from vmbackup.repository import (
    BLOCK_SIZE,
    HOLE,
    BlockMap,
    DiskReader,
    IntegrityError,
    Repository,
    RepositoryError,
    Session,
    copy_point,
    needs_passphrase,
)

PW = "correct horse battery"


@pytest.fixture
def repo(tmp_path):
    r = Repository.create(tmp_path / "r", PW, tmp_path / "c")
    yield r
    r.close()


def make_point(repo, data: bytes, pid="p1", **kw):
    with Session(repo) as s:
        m = BlockMap(len(data))
        for i in range(m.blocks):
            b = data[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
            m[i] = s.add(b) if b.strip(b"\0") else HOLE
        disk = {"capacity": len(data), "segments": m.save(s)}
        s.flush()
        p = {"id": pid, "vm_key": "vm", "vm_name": "vm", "created": time.time(), "disks": [disk], **kw}
        repo.save_point(p)
        return p, s


def disk_bytes(repo, p):
    r = DiskReader(repo, p["disks"][0])
    return r.pread(r.size, 0)


def test_a_repository_without_a_passphrase(tmp_path):
    r = Repository.create(tmp_path / "r", "", tmp_path / "c")
    data = secrets.token_bytes(BLOCK_SIZE + 5 * 512)
    make_point(r, data)
    r.close()
    with pytest.raises(RepositoryError, match="has no passphrase"):
        Repository.open(tmp_path / "r", PW, tmp_path / "c")  # a swapped repository must not pass for the protected one
    r = Repository.open(tmp_path / "r", "", tmp_path / "c2")
    assert not r.protected and disk_bytes(r, r.load_point("vm", "p1")) == data
    r.close()
    p = Repository.create(tmp_path / "p", PW, tmp_path / "c")
    assert p.protected and needs_passphrase(tmp_path / "p") and not needs_passphrase(tmp_path / "r")
    p.close()
    with pytest.raises(RepositoryError, match="needs its passphrase"):
        Repository.open(tmp_path / "p", "", tmp_path / "c")
    with pytest.raises(RepositoryError, match="at least"):
        Repository.create(tmp_path / "q", "short", tmp_path / "c")


def packs(repo):
    return [p for p in (repo.path / "packs").glob("*/*")]


def test_roundtrip_dedupe_and_odd_size(repo):
    data = secrets.token_bytes(BLOCK_SIZE * 3) + bytes(BLOCK_SIZE * 2) + b"tail" * 128
    p, s1 = make_point(repo, data)
    assert disk_bytes(repo, repo.load_point("vm", "p1")) == data
    _, s2 = make_point(repo, data, "p2")
    assert s2.stored == 0 and s1.stored > 0
    r = DiskReader(repo, p["disks"][0])
    assert r.pread(100, BLOCK_SIZE - 50) == data[BLOCK_SIZE - 50 : BLOCK_SIZE + 50]


def test_nothing_readable_on_disk(repo):
    marker = b"TOP-SECRET-MARKER" * 5000
    make_point(repo, marker.ljust(BLOCK_SIZE, b"x"), vm_note="PLAINNAME")
    for f in repo.path.rglob("*"):
        if f.is_file():
            raw = f.read_bytes()
            assert b"TOP-SECRET" not in raw and b"PLAINNAME" not in raw
            assert f.stat().st_mode & 0o077 == 0


def test_wrong_passphrase_and_lock(repo, tmp_path):
    with pytest.raises(RepositoryError, match="Wrong"):
        Repository.open(repo.path, "not the passphrase", tmp_path / "x", read_only=True)
    with pytest.raises(RepositoryError, match="in use"):
        Repository.open(repo.path, PW, tmp_path / "y")


def test_corruption_is_found_and_healed(repo):
    data = secrets.token_bytes(BLOCK_SIZE * 2)
    p, _ = make_point(repo, data)
    f = packs(repo)[0]
    raw = bytearray(f.read_bytes())
    raw[5000] ^= 1
    f.write_bytes(raw)
    bad = repo.verify_point(p)
    assert len(bad["errors"]) == 1
    with pytest.raises(IntegrityError):
        disk_bytes(repo, p)
    p2, s = make_point(repo, data, "p2")  # a full read stores the lost block again
    assert s.new_chunks == 1
    assert disk_bytes(repo, p2) == data and disk_bytes(repo, p) == data


def test_manifest_swap_is_rejected(repo):
    make_point(repo, b"a" * 4096, "p1")
    make_point(repo, b"b" * 4096, "p2")
    d = repo.path / "points" / "vm"
    (d / "p1.vmbp").write_bytes((d / "p2.vmbp").read_bytes())
    with pytest.raises(IntegrityError):
        repo.load_point("vm", "p1")


def test_gc_keeps_live_data_and_frees_dead(repo):
    a, b = secrets.token_bytes(BLOCK_SIZE * 4), secrets.token_bytes(BLOCK_SIZE * 4)
    make_point(repo, a, "p1")
    make_point(repo, b, "p2")
    make_point(repo, a[: BLOCK_SIZE] + b[BLOCK_SIZE:], "p3")
    repo.delete_point("vm", "p1")
    r = repo.collect_garbage()
    assert r["packs_rewritten"] == 1
    assert disk_bytes(repo, repo.load_point("vm", "p3")) == a[:BLOCK_SIZE] + b[BLOCK_SIZE:]
    assert disk_bytes(repo, repo.load_point("vm", "p2")) == b
    repo.delete_point("vm", "p2")
    repo.delete_point("vm", "p3")
    repo.collect_garbage()
    assert packs(repo) == []


def test_gc_refuses_when_a_manifest_is_unreadable(repo):
    make_point(repo, secrets.token_bytes(BLOCK_SIZE), "p1")
    (repo.path / "points" / "vm" / "p1.vmbp").write_bytes(os.urandom(200))
    n = len(packs(repo))
    with pytest.raises(IntegrityError):
        repo.collect_garbage()
    assert len(packs(repo)) == n


def test_immutable_point_cannot_be_deleted(repo):
    make_point(repo, b"x" * 100, immutable_until=time.time() + 60)
    with pytest.raises(RepositoryError, match="immutab"):
        repo.delete_point("vm", "p1")


def test_index_rebuilds_from_packs(repo, tmp_path):
    data = secrets.token_bytes(BLOCK_SIZE * 2)
    p, _ = make_point(repo, data)
    fresh = Repository.open(repo.path, PW, tmp_path / "other-cache", read_only=True)
    assert disk_bytes(fresh, p) == data


def test_failed_session_leaves_nothing(repo):
    with pytest.raises(RuntimeError), Session(repo) as s:
        s.add(secrets.token_bytes(1000))
        raise RuntimeError
    assert packs(repo) == []


def test_copy_to_second_repository(repo, tmp_path):
    data = secrets.token_bytes(BLOCK_SIZE + 512)
    p, _ = make_point(repo, data)
    dst = Repository.create(tmp_path / "r2", "another long passphrase", tmp_path / "c2")
    copy_point(repo, dst, p)
    assert disk_bytes(dst, dst.load_point("vm", "p1")) == data


@pytest.mark.parametrize("bad", ["../x", "a/b", "", ".hidden", "a\0"])
def test_path_traversal_blocked(repo, bad):
    with pytest.raises(RepositoryError):
        repo.load_point("vm", bad)
    with pytest.raises(RepositoryError):
        repo.load_point(bad, "p1")


def test_a_repository_that_leaves_shrinking_to_the_nas(repo, tmp_path):
    text = (b"the same words again and again " * 40000)[:BLOCK_SIZE]
    before = secrets.token_bytes(BLOCK_SIZE)
    make_point(repo, before + text, pid="sealed")
    assert not any(text in f.read_bytes() for f in packs(repo))
    repo.plain = True
    old = set(packs(repo))
    data = before + text[::-1] + bytes(BLOCK_SIZE) + secrets.token_bytes(BLOCK_SIZE) + b"tail" * 100
    p, s = make_point(repo, data, pid="open")
    assert disk_bytes(repo, p)[: len(data)] == data
    (new,) = set(packs(repo)) - old
    raw = new.read_bytes()
    at = raw.index(text[::-1])
    assert at % BLOCK_SIZE == 0 and before not in raw, "lined up for the NAS, and what is here already is not sent again"
    assert len(raw) < 3 * BLOCK_SIZE + 4096, "small pieces fill the hole that lining up leaves"
    assert repo.verify_point(p)["errors"] == []

    repo.plain = False  # both kinds live side by side, whatever is chosen now
    make_point(repo, data[::-1], pid="again")
    ids = {q["id"] for q in repo.list_points()}
    repo.close()
    other = Repository.open(repo.path, PW, tmp_path / "elsewhere", read_only=True)
    assert ids == {"sealed", "open", "again"}
    assert all(other.verify_point(q)["errors"] == [] for q in other.list_points())
    other.close()


def test_changed_data_is_noticed_without_encryption(repo):
    repo.plain = True
    p, _ = make_point(repo, secrets.token_bytes(2 * BLOCK_SIZE))
    (f,) = packs(repo)
    raw = bytearray(f.read_bytes())
    raw[BLOCK_SIZE + 5] ^= 1
    f.write_bytes(raw)
    assert "damaged" in repo.verify_point(p)["errors"][0]


def test_clean_up_of_plain_packs(repo):
    repo.plain = True
    a, b = secrets.token_bytes(4 * BLOCK_SIZE), secrets.token_bytes(BLOCK_SIZE)
    make_point(repo, a + b, pid="p1")
    p2, _ = make_point(repo, b, pid="p2")
    repo.delete_point("vm", "p1")
    r = repo.collect_garbage()
    assert r["packs_rewritten"] and r["freed"] > 3 * BLOCK_SIZE
    assert disk_bytes(repo, p2)[: len(b)] == b and b in b"".join(f.read_bytes() for f in packs(repo))
