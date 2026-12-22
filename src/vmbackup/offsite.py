"""Mirror a repository to S3-compatible storage, optionally with Object Lock.

Files are copied exactly as they are: already encrypted, and useless without the passphrase. To
recover, download the bucket to any folder and open that folder as a repository.
"""

from __future__ import annotations

import base64
import hashlib
import time
from datetime import UTC, datetime, timedelta

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


class OffsiteError(Exception):
    pass


def client(engine, cfg: dict):
    ep = cfg.get("endpoint") or None
    if ep and not ep.startswith("https://") and not cfg.get("allow_http"):
        raise OffsiteError("Use an https:// endpoint")
    return boto3.client(
        "s3", endpoint_url=ep, region_name=cfg.get("region") or "us-east-1",
        aws_access_key_id=cfg["key"], aws_secret_access_key=engine.db.unseal(bytes.fromhex(cfg["secret"]), "offsite"),
        config=Config(retries={"max_attempts": 8, "mode": "adaptive"}, s3={"addressing_style": "path"},
                      request_checksum_calculation="when_required", response_checksum_validation="when_required"),
    )  # fmt: skip


def mirror(engine, run, repo, cfg: dict) -> None:
    s3 = client(engine, cfg)
    bucket, prefix = cfg["bucket"], cfg.get("prefix", "").strip("/")
    prefix = f"{prefix}/{repo.id}/" if prefix else f"{repo.id}/"
    days = int(cfg.get("lock_days", 0))
    try:
        there: dict[str, tuple[int, datetime]] = {}
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            for o in page.get("Contents", []):
                there[o["Key"][len(prefix) :]] = (o["Size"], o["LastModified"])
        with repo.lock.shared():
            here = {}
            for p in repo.path.rglob("*"):
                rel = p.relative_to(repo.path).as_posix()
                if p.is_file() and not p.name.startswith(".") and rel != "lock":
                    here[rel] = p
            # Packs first, manifests last, so the copy never lists a restore point it cannot restore.
            order = sorted(here, key=lambda k: (k.startswith("points/"), k))
            todo = [k for k in order if there.get(k, (-1,))[0] != here[k].stat().st_size]
            run.bump(total=sum(here[k].stat().st_size for k in todo))
            until = datetime.now(UTC) + timedelta(days=days)
            for k in todo:
                run.check()
                data = here[k].read_bytes()
                extra = {}
                if days:
                    extra = {"ObjectLockMode": cfg.get("lock_mode", "COMPLIANCE"), "ObjectLockRetainUntilDate": until}
                md5 = base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()
                s3.put_object(Bucket=bucket, Key=prefix + k, Body=data, ContentMD5=md5, **extra)
                run.bump(done=len(data))
        # Locks expire while a pack is still needed, so renew the ones that are running out.
        renewed = 0
        if days:
            soon = datetime.now(UTC) + timedelta(days=days / 2)
            for k in here:
                if k in there and k not in todo and there[k][1] + timedelta(days=days) < soon + timedelta(days=days / 2):
                    r = s3.head_object(Bucket=bucket, Key=prefix + k).get("ObjectLockRetainUntilDate")
                    if r is None or r < soon:
                        s3.put_object_retention(
                            Bucket=bucket, Key=prefix + k,
                            Retention={"Mode": cfg.get("lock_mode", "COMPLIANCE"), "RetainUntilDate": until},
                        )  # fmt: skip
                        renewed += 1
        # Remove what the repository no longer has. A locked version survives this: in a versioned
        # bucket a delete only adds a marker, and the bucket's lifecycle rule clears it later.
        gone = [k for k in there if k not in here and k.split("/")[0] in ("packs", "points", "settings")]
        if here and len(gone) > 1000 and len(gone) > len(there) * 0.5:
            raise OffsiteError(f"Refusing to remove {len(gone)} of {len(there)} offsite files. Check the repository first.")
        for i in range(0, len(gone), 1000):
            s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": prefix + k} for k in gone[i : i + 1000]]})
        run.log(f"Offsite copy: {len(todo)} files sent, {len(gone)} removed, {renewed} locks renewed")
        engine.db.set_setting(f"offsite_done:{bucket}/{prefix}", time.time())
    except (ClientError, BotoCoreError) as e:
        raise OffsiteError(f"Offsite copy failed: {e}") from e
