"""Encrypted, deduplicating backup repository on any POSIX path (local disk, NFS, SMB mount).

On-disk layout::

    vmbackup-repo.json              format version, KDF parameters, wrapped master key
    packs/ab/<pack-id>         up to PACK_SIZE of encrypted chunks plus an encrypted footer
    points/<vm-key>/<id>.vmbp  one encrypted restore-point manifest per backup

Design rules that keep it safe:

* Files are only ever created (tmp + fsync + rename) or deleted, never modified.
* A restore point is written only after every pack it needs is durable.
* Each pack has its own AES-256-GCM key (HKDF over a random pack id) and uses a counter
  nonce inside the pack, so a nonce can never repeat under one key.
* A chunk id is a keyed BLAKE2b of the plaintext. It is the GCM associated data and is
  recomputed on read, so swapped, truncated or corrupted chunks are always detected.
* The chunk index is a disposable local cache; it is rebuilt from pack footers.
* In a repository that leaves shrinking to the NAS, new chunks are stored as they are: neither compressed
  nor encrypted, and full blocks at whole multiples of BLOCK_SIZE, so that a filesystem can compress and
  deduplicate them. Footers and manifests stay encrypted, and the keyed chunk id still reveals any change.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import sqlite3
import struct
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from hashlib import blake2b
from pathlib import Path

import zstandard
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

BLOCK_SIZE = 1 << 20
SEGMENT_BLOCKS = 4096
PACK_SIZE = 64 << 20
MAGIC = b"VMBKPCK1"
HEADER = len(MAGIC) + 16
FOOTER_NONCE = b"\xff" * 12
ENTRY = struct.Struct(">32sQIIB")
PACKED, PLAIN = 1, 2  # flags of a chunk: compressed, and stored without encryption
HOLE = b"\0" * 32
ZEROS = bytes(BLOCK_SIZE)
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
MIN_PASSPHRASE = 14
OPEN_FORMAT = 2  # like format 1, but the key is stored as it is, because no passphrase was wanted


class RepositoryError(Exception):
    pass


class RepositoryBusy(RepositoryError):
    pass


class IntegrityError(RepositoryError):
    pass


class DamagedChunk(IntegrityError):
    """Stored bytes were readable but failed authentication (as opposed to an I/O error)."""


def _hkdf(key: bytes, salt: bytes | None, info: bytes) -> bytes:
    return HKDF(algorithm=SHA256(), length=32, salt=salt, info=info).derive(key)


def _kek(passphrase: str, kdf: dict) -> bytes:
    # Bounds stop a tampered config from weakening the KDF or exhausting memory.
    if not (2 <= kdf["t"] <= 20 and 65536 <= kdf["m"] <= 2097152 and 1 <= kdf["p"] <= 16):
        raise RepositoryError("Repository KDF parameters are out of bounds")
    return hash_secret_raw(
        passphrase.encode(), bytes.fromhex(kdf["salt"]), kdf["t"], kdf["m"], kdf["p"], 32, Type.ID
    )


def check_passphrase(passphrase: str) -> None:
    if len(passphrase) < MIN_PASSPHRASE:
        raise RepositoryError(f"Passphrase must be at least {MIN_PASSPHRASE} characters")


def needs_passphrase(path: str | Path) -> bool:
    try:
        return json.loads((Path(path) / "vmbackup-repo.json").read_text()).get("format") != OPEN_FORMAT
    except (OSError, ValueError, AttributeError):
        return True


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    except OSError:
        pass  # some network filesystems do not support directory fsync
    finally:
        os.close(fd)


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.rename(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(path.parent)


class RWLock:
    """Many backup/restore sessions, or one garbage collection. Writers get priority."""

    def __init__(self) -> None:
        self._c = threading.Condition()
        self._readers = 0
        self._writer = False
        self._waiting = 0

    @contextlib.contextmanager
    def shared(self) -> Iterator[None]:
        with self._c:
            self._c.wait_for(lambda: not self._writer and not self._waiting)
            self._readers += 1
        try:
            yield
        finally:
            with self._c:
                self._readers -= 1
                self._c.notify_all()

    @contextlib.contextmanager
    def exclusive(self, timeout: float = 30) -> Iterator[None]:
        with self._c:
            self._waiting += 1
            try:
                # Give up rather than wait: waiting writers hold back new backups.
                if not self._c.wait_for(lambda: not self._writer and not self._readers, timeout):
                    raise RepositoryBusy("The repository is in use; cleanup will try again later")
                self._writer = True
            finally:
                self._waiting -= 1
                self._c.notify_all()
        try:
            yield
        finally:
            with self._c:
                self._writer = False
                self._c.notify_all()


class Repository:
    def __init__(self, path: Path, master: bytes, repo_id: str, cache_dir: Path, read_only: bool, protected: bool = True):
        self.path = path
        self.protected = protected
        self.id = repo_id
        self.read_only = read_only
        self.plain = False  # leave compression, and with it encryption, to the NAS for what is written from now on
        self.lock = RWLock()
        self._id_key = _hkdf(master, None, b"vmbackup chunk id")
        self._pack_root = _hkdf(master, None, b"vmbackup pack root")
        self._meta = AESGCM(_hkdf(master, None, b"vmbackup manifest"))
        self._lockfd: int | None = None
        if not read_only:
            self._lockfd = os.open(path / "lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(self._lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                os.close(self._lockfd)
                self._lockfd = None
                raise RepositoryError("Repository is in use by another server") from e
        cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._dblock = threading.RLock()
        self._db = sqlite3.connect(cache_dir / f"index-{repo_id}.db", check_same_thread=False)
        self._db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;"
            "CREATE TABLE IF NOT EXISTS pack(pack BLOB PRIMARY KEY, size INT) WITHOUT ROWID;"
            "CREATE TABLE IF NOT EXISTS chunk(id BLOB, pack BLOB, seq INT, off INT, clen INT, rlen INT, flags INT,"
            " PRIMARY KEY(id, pack)) WITHOUT ROWID;"
            "CREATE INDEX IF NOT EXISTS chunk_pack ON chunk(pack);"
        )
        self.bad_packs: list[str] = []
        self.refresh_index()

    # ------------------------------------------------------------------ open / create

    @classmethod
    def create(cls, path: str | Path, passphrase: str, cache_dir: Path) -> Repository:
        """Without a passphrase the key lies beside the backups, so whoever can read the folder can read them."""
        path = Path(path)
        if passphrase:
            check_passphrase(passphrase)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(p.name != "lost+found" for p in path.iterdir()):
            raise RepositoryError("Repository folder is not empty")
        (path / "packs").mkdir(mode=0o700)
        (path / "points").mkdir(mode=0o700)
        master = secrets.token_bytes(32)
        repo_id = secrets.token_hex(8)
        if passphrase:
            kdf = {"alg": "argon2id", "t": 3, "m": 262144, "p": 4, "salt": secrets.token_hex(16)}
            nonce = secrets.token_bytes(12)
            wrapped = AESGCM(_kek(passphrase, kdf)).encrypt(nonce, master, f"vmbackup-repo:{repo_id}".encode())
            cfg = {"format": 1, "id": repo_id, "kdf": kdf, "nonce": nonce.hex(), "key": wrapped.hex()}
        else:
            cfg = {"format": OPEN_FORMAT, "id": repo_id, "key": master.hex()}
        _write_atomic(path / "vmbackup-repo.json", json.dumps(cfg, indent=1).encode())
        return cls(path, master, repo_id, cache_dir, False, bool(passphrase))

    @classmethod
    def open(cls, path: str | Path, passphrase: str, cache_dir: Path, read_only: bool = False) -> Repository:
        path = Path(path)
        try:
            cfg = json.loads((path / "vmbackup-repo.json").read_text())
        except FileNotFoundError as e:
            raise RepositoryError(f"No repository at {path} (is the share mounted?)") from e
        if cfg.get("format") not in (1, OPEN_FORMAT) or not ID_RE.match(cfg.get("id", "")):
            raise RepositoryError("Unsupported repository format")
        if cfg["format"] == OPEN_FORMAT:
            if passphrase:
                # Someone may have swapped a protected repository for one they can read.
                raise RepositoryError("This repository has no passphrase. Leave the passphrase empty if you expected that.")
            master = bytes.fromhex(cfg["key"])
            if len(master) != 32:
                raise RepositoryError("The repository's key is damaged")
            return cls(path, master, cfg["id"], cache_dir, read_only, False)
        if not passphrase:
            raise RepositoryError("This repository needs its passphrase")
        try:
            master = AESGCM(_kek(passphrase, cfg["kdf"])).decrypt(
                bytes.fromhex(cfg["nonce"]), bytes.fromhex(cfg["key"]), f"vmbackup-repo:{cfg['id']}".encode()
            )
        except InvalidTag as e:
            raise RepositoryError("Wrong repository passphrase") from e
        return cls(path, master, cfg["id"], cache_dir, read_only)

    def close(self) -> None:
        with self._dblock:
            self._db.close()
        if self._lockfd is not None:
            os.close(self._lockfd)
            self._lockfd = None

    # ------------------------------------------------------------------ packs and index

    def _pack_path(self, pack: bytes) -> Path:
        h = pack.hex()
        return self.path / "packs" / h[:2] / h

    def _pack_cipher(self, pack: bytes) -> AESGCM:
        return AESGCM(_hkdf(self._pack_root, pack, b"vmbackup pack"))

    def chunk_id(self, data: bytes | memoryview) -> bytes:
        return blake2b(data, digest_size=32, key=self._id_key).digest()

    def _read_footer(self, pack: bytes) -> list[tuple]:
        p = self._pack_path(pack)
        size = p.stat().st_size
        with open(p, "rb") as f:
            if f.read(HEADER) != MAGIC + pack:
                raise IntegrityError(f"Pack {pack.hex()} has a bad header")
            f.seek(size - 4)
            n = struct.unpack(">I", f.read(4))[0]
            if n > size - HEADER - 4:
                raise IntegrityError(f"Pack {pack.hex()} is truncated")
            f.seek(size - 4 - n)
            try:
                raw = self._pack_cipher(pack).decrypt(FOOTER_NONCE, f.read(n), b"footer")
            except InvalidTag as e:
                raise IntegrityError(f"Pack {pack.hex()} footer failed authentication") from e
        return [(*ENTRY.unpack_from(raw, i), i // ENTRY.size) for i in range(0, len(raw), ENTRY.size)]

    def _index_pack(self, pack: bytes, entries: Iterable[tuple], size: int) -> None:
        with self._dblock, self._db:
            self._db.execute("INSERT OR REPLACE INTO pack VALUES(?,?)", (pack, size))
            self._db.executemany(
                "INSERT OR REPLACE INTO chunk VALUES(?,?,?,?,?,?,?)",
                [(i, pack, seq, off, clen, rlen, fl) for i, off, clen, rlen, fl, seq in entries],
            )

    def refresh_index(self) -> None:
        """Make the local index match the packs that really exist."""
        disk: dict[bytes, int] = {}
        for sub in (self.path / "packs").iterdir():
            if not sub.is_dir():
                continue
            for e in os.scandir(sub):
                if len(e.name) == 32 and all(c in "0123456789abcdef" for c in e.name):
                    disk[bytes.fromhex(e.name)] = e.stat().st_size
        with self._dblock:
            known = dict(self._db.execute("SELECT pack,size FROM pack"))
        gone = [p for p in known if disk.get(p) != known[p]]
        with self._dblock, self._db:
            for p in gone:
                self._db.execute("DELETE FROM chunk WHERE pack=?", (p,))
                self._db.execute("DELETE FROM pack WHERE pack=?", (p,))
        self.bad_packs = []
        for p, size in disk.items():
            if known.get(p) == size:
                continue
            try:
                self._index_pack(p, self._read_footer(p), size)
            except (IntegrityError, OSError, struct.error):
                self.bad_packs.append(p.hex())

    def has(self, cid: bytes) -> bool:
        with self._dblock:
            return self._db.execute("SELECT 1 FROM chunk WHERE id=? LIMIT 1", (cid,)).fetchone() is not None

    def get(self, cid: bytes) -> bytes:
        with self._dblock:
            rows = self._db.execute(
                "SELECT pack,seq,off,clen,rlen,flags FROM chunk WHERE id=?", (cid,)
            ).fetchall()
        if not rows:
            raise IntegrityError(f"Chunk {cid.hex()[:16]} is missing from the repository")
        err: Exception | None = None
        for pack, seq, off, clen, rlen, flags in rows:
            try:
                with open(self._pack_path(pack), "rb") as f:
                    f.seek(off)
                    blob = f.read(clen)
                data = blob if flags & PLAIN else self._pack_cipher(pack).decrypt(seq.to_bytes(12, "big"), blob, cid)
                if flags & PACKED:
                    data = zstandard.ZstdDecompressor().decompress(data, max_output_size=rlen)
                if len(data) != rlen or self.chunk_id(data) != cid:
                    raise IntegrityError("content hash mismatch")
                return data
            except (InvalidTag, IntegrityError, OSError, zstandard.ZstdError) as e:
                err = e
        if isinstance(err, OSError):
            raise IntegrityError(f"Chunk {cid.hex()[:16]} could not be read: {err}")
        raise DamagedChunk(f"Chunk {cid.hex()[:16]} is damaged: {err or 'authentication failed'}")

    def forget_chunk(self, cid: bytes) -> None:
        """Stop deduplicating against a damaged chunk so the next full read stores it again."""
        with self._dblock, self._db:
            self._db.execute("DELETE FROM chunk WHERE id=?", (cid,))

    # ------------------------------------------------------------------ restore points

    def _point_path(self, vm_key: str, point_id: str) -> Path:
        if not ID_RE.match(vm_key) or not ID_RE.match(point_id) or vm_key[0] == "." or point_id[0] == ".":
            raise RepositoryError("Invalid restore point id")
        return self.path / "points" / vm_key / f"{point_id}.vmbp"

    def save_point(self, point: dict) -> None:
        p = self._point_path(point["vm_key"], point["id"])
        nonce = secrets.token_bytes(12)
        body = zstandard.ZstdCompressor(level=6).compress(json.dumps(point).encode())
        aad = f"{point['vm_key']}/{point['id']}".encode()
        _write_atomic(p, nonce + self._meta.encrypt(nonce, body, aad))

    def load_point(self, vm_key: str, point_id: str) -> dict:
        try:
            raw = self._point_path(vm_key, point_id).read_bytes()
        except FileNotFoundError as e:
            raise RepositoryError("Restore point not found") from e
        return self.read_point(raw, vm_key, point_id)

    def add_point(self, raw: bytes, vm_key: str, point_id: str) -> None:
        """Take in a restore point as it was stored somewhere else."""
        self.read_point(raw, vm_key, point_id)
        _write_atomic(self._point_path(vm_key, point_id), raw)

    def complete(self, point: dict) -> bool:
        """Whether everything that a restore point needs is here."""
        try:
            return all(self.has(c) for c in self.point_chunks(point))
        except IntegrityError:
            return False

    def packs_of(self, points: Iterable[dict], check: Callable[[], None] | None = None) -> tuple[set[str], list[dict]]:
        """The data files that these restore points need, by their names below "packs", and the points that lack some."""
        seen: set[bytes] = set()
        packs: set[bytes] = set()
        bad = []
        for p in points:
            if check:
                check()
            try:
                need = list({c for c in self.point_chunks(p) if c not in seen})
                found: dict[bytes, bytes] = {}
                for i in range(0, len(need), 500):
                    some = need[i : i + 500]
                    with self._dblock:
                        found.update(self._db.execute(f"SELECT id,pack FROM chunk WHERE id IN ({','.join('?' * len(some))})", some))  # noqa: S608 # nosec B608 - only question marks are put in
                if len(found) < len(need):
                    raise IntegrityError("Some data is missing")
            except IntegrityError:
                bad.append(p)
                continue
            seen.update(need)
            packs.update(found.values())
        return {f"{(h := k.hex())[:2]}/{h}" for k in packs}, bad

    def read_point(self, raw: bytes, vm_key: str, point_id: str) -> dict:
        try:
            body = self._meta.decrypt(raw[:12], raw[12:], f"{vm_key}/{point_id}".encode())
        except InvalidTag as e:
            raise IntegrityError(f"Restore point {point_id} failed authentication") from e
        return json.loads(zstandard.ZstdDecompressor().decompress(body, max_output_size=1 << 30))

    def list_points(self, vm_key: str | None = None) -> list[dict]:
        root = self.path / "points"
        dirs = [root / vm_key] if vm_key else sorted(d for d in root.iterdir() if d.is_dir())
        out = []
        for d in dirs:
            if d.is_dir():
                out += [self.load_point(d.name, f.stem) for f in sorted(d.glob("*.vmbp")) if f.name[0] != "."]
        return sorted(out, key=lambda p: p["created"])

    def delete_point(self, vm_key: str, point_id: str) -> None:
        p = self.load_point(vm_key, point_id)
        if p.get("immutable_until", 0) > time.time():
            raise RepositoryError("Restore point is locked by its immutability period")
        self._point_path(vm_key, point_id).unlink()

    def point_chunks(self, point: dict) -> Iterator[bytes]:
        """Every chunk id a restore point depends on, metadata chunks included."""
        for disk in point.get("disks", []):
            for seg in disk["segments"]:
                if seg:
                    sid = bytes.fromhex(seg)
                    yield sid
                    raw = self.get(sid)
                    for i in range(0, len(raw), 32):
                        if raw[i : i + 32] != HOLE:
                            yield raw[i : i + 32]
            for seg in disk.get("sums", []):  # hash lists: the lists are chunks, their contents are not
                if seg:
                    yield bytes.fromhex(seg)
        for c in point.get("file_index", []):
            yield bytes.fromhex(c)
        if point.get("file_index"):
            for e in self.iter_files(point):
                for c in e.get("c", []):
                    yield bytes.fromhex(c)

    def iter_files(self, point: dict) -> Iterator[dict]:
        tail = b""
        for c in point.get("file_index", []):
            lines = (tail + self.get(bytes.fromhex(c))).split(b"\n")
            tail = lines.pop()
            for ln in lines:
                yield json.loads(ln)
        if tail:
            yield json.loads(tail)

    def verify_point(self, point: dict, progress: Callable[[int, int], None] | None = None) -> dict:
        """Read, decrypt and re-hash every chunk. Raises nothing of its own; returns the damage.

        progress is told how many stored bytes were checked, of how many.
        """
        seen: dict[bytes, int] = {}  # in the order of the disks, which is how they are stored
        errors: list[str] = []
        size = done = 0
        try:
            for cid in self.point_chunks(point):
                seen.setdefault(cid, 0)
        except (IntegrityError, ValueError) as e:
            errors.append(f"Block map unreadable: {e}")
        if progress:
            ids = list(seen)
            for i in range(0, len(ids), 500):
                part = ids[i : i + 500]
                with self._dblock:
                    marks = ",".join("?" * len(part))
                    seen.update(self._db.execute(f"SELECT id,clen FROM chunk WHERE id IN ({marks})", part))  # noqa: S608 # nosec B608
        total = sum(seen.values())
        for cid, stored in seen.items():
            try:
                size += len(self.get(cid))
            except IntegrityError as e:
                errors.append(str(e))
                if isinstance(e, DamagedChunk) and not self.read_only:
                    self.forget_chunk(cid)
            done += stored
            if progress:
                progress(done, total)
        return {"chunks": len(seen), "bytes": size, "errors": errors}

    # ------------------------------------------------------------------ garbage collection

    def collect_garbage(self, max_waste: float = 0.3, wait: float = 30, progress: Callable[..., None] | None = None,
                        tick: Callable[[int], None] | None = None, check: Callable[[], None] | None = None) -> dict:  # fmt: skip
        """Delete unreferenced packs and rewrite wasteful ones.

        Aborts before deleting anything if a single manifest or block map cannot be read:
        an unreadable reference must never look like an absent one.
        """
        if self.read_only:
            raise RepositoryError("Repository is read-only")
        look = check or (lambda: None)  # it can be stopped at any time before the first file is deleted
        with self.lock.exclusive(wait), Session(self, _locked=True) as session:
            say = progress or (lambda *a: None)
            say("Finding out which data the restore points use", 0, 1, 2)
            self.refresh_index()
            live: set[bytes] = set()
            for p in self.list_points():
                look()
                live.update(self.point_chunks(p))
            missing = [c for c in live if not self.has(c)]
            if missing:
                raise IntegrityError(f"{len(missing)} referenced chunks are missing; garbage collection refused")
            with self._dblock:
                packs = self._db.execute("SELECT pack,size FROM pack").fetchall()
            freed = removed = rewritten = 0
            owner: set[bytes] = set()  # chunks already kept by an earlier pack (duplicates are waste)
            obsolete: list[tuple[bytes, int]] = []
            # Every backup leaves a few part-filled packs. Merge them once there are enough to matter.
            merge_small = sum(size < PACK_SIZE // 4 for _, size in packs) > 64
            say(f"Checking {len(packs)} packs for data that nothing uses any more", sum(size for _, size in packs), 2, 2)
            for pack, size in packs:
                look()
                if tick:
                    tick(size)
                with self._dblock:
                    rows = self._db.execute("SELECT id,clen FROM chunk WHERE pack=?", (pack,)).fetchall()
                keep = [(i, n) for i, n in rows if i in live and i not in owner]
                kept = sum(n for _, n in keep)
                if not keep:
                    obsolete.append((pack, size))
                    removed += 1
                elif kept < sum(n for _, n in rows) * (1 - max_waste) or (merge_small and size < PACK_SIZE // 4):
                    for i, _ in keep:
                        session.add(self.get(i), force=True)
                    obsolete.append((pack, size))
                    rewritten += 1
                owner.update(i for i, _ in keep)
            session.flush()
            for pack, size in obsolete:
                self._pack_path(pack).unlink(missing_ok=True)
                freed += size
                with self._dblock, self._db:
                    self._db.execute("DELETE FROM chunk WHERE pack=?", (pack,))
                    self._db.execute("DELETE FROM pack WHERE pack=?", (pack,))
            for tmp in (self.path / "packs").glob("*/.*.tmp"):
                tmp.unlink(missing_ok=True)
            return {
                "freed": freed - session.stored,
                "packs_removed": removed,
                "packs_rewritten": rewritten,
                "live_chunks": len(live),
            }

    def usage(self) -> dict:
        with self._dblock:
            n, s = self._db.execute("SELECT COUNT(*),COALESCE(SUM(size),0) FROM pack").fetchone()
        st = os.statvfs(self.path)
        return {
            "packs": n,
            "used": s,
            "free": st.f_bavail * st.f_frsize,
            "total": st.f_blocks * st.f_frsize,
            "bad_packs": self.bad_packs,
        }


class _Pack:
    def __init__(self, repo: Repository):
        self.id = secrets.token_bytes(16)
        self.repo = repo
        self.cipher = repo._pack_cipher(self.id)
        self.final = repo._pack_path(self.id)
        self.final.parent.mkdir(exist_ok=True, mode=0o700)
        self.tmp = self.final.with_name(f".{self.id.hex()}.tmp")
        self.f = os.fdopen(os.open(self.tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
        self.f.write(MAGIC + self.id)
        self.off = HEADER
        self.gap = (0, 0)  # the largest hole that lining up a plain block left behind
        self.entries: list[tuple] = []

    def append(self, cid: bytes, body: bytes, rlen: int, flags: int) -> int:
        seq = len(self.entries)
        blob = body if flags & PLAIN else self.cipher.encrypt(seq.to_bytes(12, "big"), body, cid)
        at, n = self.off, len(blob)
        if flags & PLAIN and n == BLOCK_SIZE:
            at = -(-at // BLOCK_SIZE) * BLOCK_SIZE
            if at - self.off > self.gap[1] - self.gap[0]:
                self.gap = (self.off, at)
        elif n <= self.gap[1] - self.gap[0]:
            at = self.gap[0]
            self.gap = (at + n, self.gap[1])
        self.f.seek(at)
        self.f.write(blob)
        self.entries.append((cid, at, n, rlen, flags, seq))
        self.off = max(self.off, at + n)
        return n

    def finish(self) -> None:
        raw = b"".join(ENTRY.pack(*e[:5]) for e in self.entries)
        foot = self.cipher.encrypt(FOOTER_NONCE, raw, b"footer")
        self.f.seek(self.off)
        self.f.write(foot + struct.pack(">I", len(foot)))
        self.f.flush()
        os.fsync(self.f.fileno())
        self.f.close()
        os.rename(self.tmp, self.final)
        _fsync_dir(self.final.parent)
        self.repo._index_pack(self.id, self.entries, self.off + len(foot) + 4)

    def abort(self) -> None:
        self.f.close()
        self.tmp.unlink(missing_ok=True)


class Session:
    """Thread-safe chunk writer for one backup. Use as a context manager."""

    def __init__(self, repo: Repository, level: int = 3, writers: int = 4, _locked: bool = False):
        if repo.read_only:
            raise RepositoryError("Repository is read-only")
        self.repo = repo
        self.level = level
        self._shared = None if _locked else repo.lock.shared()
        self._free: list[_Pack] = []
        self._open: set[_Pack] = set()
        self._slots = threading.Semaphore(writers)
        self._m = threading.Lock()
        self._mine: set[bytes] = set()
        self._tls = threading.local()
        self.stored = 0  # bytes written to the repository
        self.new_chunks = 0

    def __enter__(self) -> Session:
        if self._shared:
            self._shared.__enter__()
        return self

    def __exit__(self, et, ev, tb) -> None:
        try:
            if et is None:
                self.flush()
            else:
                for p in self._open:
                    p.abort()
                self._open.clear()
                self._free.clear()
        finally:
            if self._shared:
                self._shared.__exit__(et, ev, tb)

    def add(self, data: bytes, force: bool = False) -> bytes:
        cid = self.repo.chunk_id(data)
        with self._m:
            if cid in self._mine:
                return cid
        if not force and self.repo.has(cid):
            return cid
        with self._m:
            if cid in self._mine:
                return cid
            self._mine.add(cid)
        if self.repo.plain:
            flags, body = PLAIN, bytes(data)
        else:
            c = getattr(self._tls, "z", None)
            if c is None:
                c = self._tls.z = zstandard.ZstdCompressor(level=self.level)
            packed = c.compress(data)
            flags = PACKED if len(packed) < len(data) * 0.97 else 0
            body = packed if flags else bytes(data)
        with self._slots:
            with self._m:
                pack = self._free.pop() if self._free else None
            if pack is None:
                pack = _Pack(self.repo)
                with self._m:
                    self._open.add(pack)
            n = pack.append(cid, body, len(data), flags)
            full = pack.off >= PACK_SIZE
            if full:
                pack.finish()
            with self._m:
                self.stored += n
                self.new_chunks += 1
                if full:
                    self._open.discard(pack)
                else:
                    self._free.append(pack)
        return cid

    def flush(self) -> None:
        with self._m:
            for p in list(self._open):
                if p.entries:
                    p.finish()
                else:
                    p.abort()
            self._open.clear()
            self._free.clear()


class BlockMap:
    """Block number -> chunk id for one disk, stored as deduplicated 4096-entry segments."""

    def __init__(self, capacity: int, ids: bytearray | None = None):
        self.capacity = capacity
        self.blocks = (capacity + BLOCK_SIZE - 1) // BLOCK_SIZE
        self.ids = ids if ids is not None else bytearray(32 * self.blocks)

    @classmethod
    def load(cls, repo: Repository, disk: dict) -> BlockMap:
        m = cls(disk["capacity"])
        span = 32 * SEGMENT_BLOCKS
        for i, seg in enumerate(disk["segments"]):
            if seg:
                raw = repo.get(bytes.fromhex(seg))
                m.ids[i * span : i * span + len(raw)] = raw
        if len(m.ids) != 32 * m.blocks:
            raise IntegrityError("Block map size does not match the disk")
        return m

    def __getitem__(self, i: int) -> bytes:
        return bytes(self.ids[32 * i : 32 * i + 32])

    def __setitem__(self, i: int, cid: bytes) -> None:
        self.ids[32 * i : 32 * i + 32] = cid

    def size_of(self, i: int) -> int:
        return min(BLOCK_SIZE, self.capacity - i * BLOCK_SIZE)

    def save(self, session: Session) -> list[str | None]:
        out: list[str | None] = []
        span = 32 * SEGMENT_BLOCKS
        for i in range(0, len(self.ids), span):
            raw = bytes(self.ids[i : i + span])
            out.append(session.add(raw).hex() if raw.strip(b"\0") else None)
        return out


class DiskReader:
    """Random-access, read-only view of a disk as it was at a restore point."""

    def __init__(self, repo: Repository, disk: dict, cache_blocks: int = 64, ahead: int = 0):
        """ahead: how many blocks to fetch in advance when somebody reads the disk from front to back."""
        self.repo = repo
        self._ahead = ahead
        self._pool = ThreadPoolExecutor(8, thread_name_prefix="ahead") if ahead else None
        self._last = self._run = self._upto = 0
        self._busy: dict[bytes, Future] = {}
        self.map = BlockMap.load(repo, disk)
        self.size = disk["capacity"]
        self._cache: OrderedDict[bytes, bytes] = OrderedDict()
        self._n = cache_blocks
        self._m = threading.Lock()

    def block(self, i: int) -> bytes | None:
        cid = self.map[i]
        if cid == HOLE:
            return None
        with self._m:
            if cid in self._cache:
                self._cache.move_to_end(cid)
                return self._cache[cid]
            wait = self._busy.get(cid)  # somebody is fetching it already, so do not fetch and decrypt it twice
            if not wait:
                mine = self._busy[cid] = Future()
        if wait:
            return wait.result()
        try:
            data = self.repo.get(cid)
        except BaseException as e:
            with self._m:
                self._busy.pop(cid, None)
            mine.set_exception(e)
            raise
        with self._m:
            self._cache[cid] = data
            self._busy.pop(cid, None)
            while len(self._cache) > self._n:
                self._cache.popitem(last=False)
        mine.set_result(data)
        return data

    def _look_ahead(self, i: int) -> None:
        with self._m:
            if i == self._last:
                return
            # Several requests are under way at once, so front to back arrives slightly out of order.
            self._run = self._run + 1 if -8 < i - self._last <= 8 else 0
            self._last = max(i, self._last) if self._run else i
            if self._run < 3:
                self._upto = i
                return
            end = min(self.map.blocks, self._last + 1 + self._ahead)
            want = [j for j in range(self._upto + 1, end) if self.map[j] != HOLE]
            self._upto = max(self._upto, end - 1)
        for j in want:
            with contextlib.suppress(RuntimeError):  # closed meanwhile
                self._pool.submit(self._fetch, j)

    def _fetch(self, i: int) -> None:
        with contextlib.suppress(Exception):  # whoever really needs the block gets the error
            self.block(i)

    def view(self, length: int, offset: int) -> memoryview | bytes:
        """Like pread, without copying when the range lies in one block."""
        n = min(self.size, offset + length) - offset
        i, o = divmod(offset, BLOCK_SIZE)
        if n <= 0:
            return b""
        if self._ahead:
            self._look_ahead(i)
        if o + n > BLOCK_SIZE:
            return self.pread(length, offset)
        b = self.block(i)
        return memoryview(ZEROS if b is None else b)[o : o + n]

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)

    def pread(self, length: int, offset: int) -> bytes:
        end = min(self.size, offset + length)
        out = bytearray()
        while offset < end:
            i, o = divmod(offset, BLOCK_SIZE)
            n = min(BLOCK_SIZE - o, end - offset)
            b = self.block(i)
            out += bytes(n) if b is None else b[o : o + n]
            offset += n
        return bytes(out)


def copy_point(src: Repository, dst: Repository, point: dict, immutable_until: float = 0) -> dict:
    """Copy one restore point to another repository, re-encrypting under its keys."""
    new = json.loads(json.dumps(point))
    new["immutable_until"] = immutable_until
    new["copied_from"] = src.id
    with src.lock.shared(), Session(dst) as s:
        for old, disk in zip(point.get("disks", []), new.get("disks", []), strict=True):
            m = BlockMap.load(src, old)
            for i in range(m.blocks):
                if m[i] != HOLE:
                    m[i] = s.add(src.get(m[i]))
            disk["segments"] = m.save(s)
            if old.get("sums"):
                disk["sums"] = [s.add(src.get(bytes.fromhex(c))).hex() if c else None for c in old["sums"]]
        if point.get("file_index"):
            w = FileIndexWriter(s)
            for e in src.iter_files(point):
                if e.get("c"):
                    e["c"] = [s.add(src.get(bytes.fromhex(c))).hex() for c in e["c"]]
                w.add(e)
            new["file_index"] = w.finish()
        s.flush()
        dst.save_point(new)
    return new


class FileIndexWriter:
    """Streams a file listing into the repository as JSON lines."""

    def __init__(self, session: Session):
        self.s = session
        self.buf = bytearray()
        self.ids: list[str] = []

    def add(self, entry: dict) -> None:
        self.buf += json.dumps(entry, separators=(",", ":")).encode() + b"\n"
        while len(self.buf) >= BLOCK_SIZE:
            self.ids.append(self.s.add(bytes(self.buf[:BLOCK_SIZE])).hex())
            del self.buf[:BLOCK_SIZE]

    def finish(self) -> list[str]:
        if self.buf:
            self.ids.append(self.s.add(bytes(self.buf)).hex())
            self.buf.clear()
        return self.ids
