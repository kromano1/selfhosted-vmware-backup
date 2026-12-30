"""HTTPS API and web console."""

from __future__ import annotations

import contextlib
import errno
import json
import re
import secrets
import shlex
import socket
import threading
import time
from pathlib import Path
from typing import Annotated, Literal

import segno
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pyVmomi import vmodl
from starlette.background import BackgroundTask

from . import (
    __version__,
    alerts,
    apps,
    clock,
    directory,
    goals,
    guestfs,
    instant,
    line,
    link,
    naspower,
    offsite,
    ports,
    report,
    reports,
    storage,
    update,
    vcenter_account,
    vcenter_role,
    viewer,
    watch,
)
from .agents import AgentError
from .auth import ROLES, Auth, AuthError
from .db import Database
from .engine import Engine, EngineError, RepositoryAway
from .guestfs import GuestFSError
from .line import MAIN, LineError
from .policy import next_run
from .repository import Repository, RepositoryError, check_passphrase
from .vsphere import LoginRejected, VSphereError, fetch_fingerprint, msg

STATIC = Path(__file__).with_name("static")
COOKIE = "__Host-vmbackup"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")  # fmt: skip
Name = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f<>]+$")]
Secret = Annotated[str, Field(max_length=1024)]


class M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Proof(M):
    password: Secret = ""
    code: Annotated[str, Field(max_length=32)] = ""


class Login(M):
    name: Annotated[str, Field(max_length=64)]
    password: Secret
    code: Annotated[str, Field(max_length=32)] = ""
    client: Literal["web", "desktop"] = "web"


class Setup(M):
    token: Annotated[str, Field(max_length=128)]
    name: Name
    password: Secret


class UserIn(M):
    name: Name
    role: Literal["viewer", "operator", "restorer", "admin"]
    password: Secret
    proof: Proof


class UserEdit(M):
    role: Literal["viewer", "operator", "restorer", "admin"] | None = None
    disabled: bool | None = None
    password: Secret | None = None
    reset_mfa: bool = False
    proof: Proof


class LdapIn(M):
    enabled: bool = True
    kind: Literal["ad", "ldap"] = "ad"
    servers: Annotated[list[Annotated[str, Field(max_length=260)]], Field(max_length=6)]
    security: Literal["ldaps", "starttls"] = "ldaps"
    ca: Annotated[str, Field(max_length=40000)] = ""
    fingerprints: Annotated[list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]], Field(max_length=6)] = []
    base: Annotated[str, Field(min_length=3, max_length=500, pattern=r"^[^\x00-\x1f]+$")]
    attribute: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9-]{0,63}$")] = "uid"
    user: Annotated[str, Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f]+$")]
    password: Secret = ""
    groups: dict[Literal["admin", "restorer", "operator", "viewer"], Annotated[str, Field(max_length=500)]]


class LdapSave(LdapIn):
    proof: Proof


class LdapTry(LdapIn):
    try_name: Annotated[str, Field(max_length=128)] = ""
    try_password: Secret = ""


class LdapLook(M):
    servers: Annotated[list[Annotated[str, Field(max_length=260)]], Field(max_length=6)]
    security: Literal["ldaps", "starttls"] = "ldaps"


class PasswordChange(M):
    old: Secret
    code: Annotated[str, Field(max_length=32)] = ""
    new: Secret


class VCenterIn(M):
    name: Name
    host: Annotated[str, Field(pattern=r"^[A-Za-z0-9.:-]{1,253}$")]
    port: Annotated[int, Field(ge=1, le=65535)] = 443
    user: Annotated[str, Field(min_length=1, max_length=200)]
    password: Secret = ""
    fingerprint: Annotated[str, Field(pattern=r"^([0-9A-Fa-f:]{64,95})?$")] = ""
    proxy_uuid: Annotated[str, Field(pattern=r"^[0-9A-Fa-f-]{32,36}$")]


class VCenterSetup(M):
    """Make the backup account with a vCenter administrator's sign-in, which is used once and not kept."""

    name: Name = "vCenter"
    host: Annotated[str, Field(pattern=r"^[A-Za-z0-9.:-]{1,253}$")] = ""
    port: Annotated[int, Field(ge=1, le=65535)] = 443
    fingerprint: Annotated[str, Field(pattern=r"^([0-9A-Fa-f:]{64,95})?$")] = ""
    proxy_uuid: Annotated[str, Field(pattern=r"^([0-9A-Fa-f-]{32,36})?$")] = ""
    admin: Annotated[str, Field(min_length=1, max_length=200)]
    admin_password: Annotated[str, Field(min_length=1, max_length=1024)]
    account: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}(@[A-Za-z0-9.-]{1,190})?$")] = vcenter_account.ACCOUNT
    reset: bool = False


class VCenterTest(VCenterIn):
    name: Annotated[str, Field(max_length=200)] = ""
    proxy_uuid: Annotated[str, Field(pattern=r"^([0-9A-Fa-f-]{32,36})?$")] = ""
    id: int | None = None


class Share(M):
    """A share on a NAS. deploy/storage.py checks every part again before it is used."""

    kind: Literal["nfs", "smb"]
    host: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")]
    share: Annotated[str, Field(max_length=512)] = ""
    folder: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")] = "vmbackup"
    user: Annotated[str, Field(max_length=256)] = ""
    password: Annotated[str, Field(max_length=512)] = ""


class ShareTest(Share):
    repo: int | None = None  # use this repository's saved password if none is typed


# What people call the place this server is in. It becomes part of the names of new backup folders.
Site = Annotated[str, Field(max_length=40, pattern=r"^[^\x00-\x1f/\\]*$")]


class RepoIn(M):
    site: Site | None = None  # None: leave it as it is
    name: Name
    path: Annotated[str, Field(pattern=r"^/[^\x00]{1,400}$")] | None = None
    share: Share | None = None
    passphrase: Secret = ""
    create: bool = True
    nas: bool = False


class NasIn(M):
    on: bool
    proof: Proof = Proof()


class CredIn(M):
    name: Name
    user: Annotated[str, Field(min_length=1, max_length=200)]
    password: Secret


class Guest(M):
    mode: Literal["require", "prefer", "off"] = "prefer"
    vss: Literal["copy", "full"] = "copy"
    creds: int | None = None
    pre: Annotated[str, Field(max_length=400)] = ""
    post: Annotated[str, Field(max_length=400)] = ""
    script_timeout: Annotated[int, Field(ge=10, le=7200)] = 300


class Retention(M):
    follow: bool = False  # use the general default, also when that changes later
    days: Annotated[int, Field(ge=0, le=3650)] = 0
    last: Annotated[int, Field(ge=1, le=1000)] = 7
    daily: Annotated[int, Field(ge=0, le=1000)] = 0
    weekly: Annotated[int, Field(ge=0, le=1000)] = 0
    monthly: Annotated[int, Field(ge=0, le=1000)] = 0
    yearly: Annotated[int, Field(ge=0, le=100)] = 0


class Schedule(M):
    type: Literal["manual", "daily", "interval"] = "manual"
    time: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] = "01:00"
    days: list[Annotated[int, Field(ge=0, le=6)]] = []
    hours: Annotated[int, Field(ge=1, le=720)] = 24


class BootTest(M):
    host: Annotated[str, Field(max_length=100)]
    minutes: Annotated[int, Field(ge=1, le=120)] = 10


class Replica(M):
    host: Annotated[str, Field(max_length=100)]
    datastore: Annotated[str, Field(max_length=100)]
    network: str | None = None
    vcenter: int | None = None
    suffix: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,20}$")] = "_replica"


class JobIn(M):
    name: Name
    enabled: bool = True
    vcenter: int
    repo: int
    copy_repo: int | None = None
    type: Literal["image", "files"] = "image"
    select: Literal["list", "all", "tag"] = "list"
    tag: Annotated[str, Field(max_length=300)] = ""
    vms: list[Annotated[str, Field(max_length=64)]] = []
    names: dict[str, str] = {}
    skip_words: Annotated[list[Annotated[str, Field(min_length=1, max_length=80)]], Field(max_length=50)] = []
    paths: list[Annotated[str, Field(min_length=1, max_length=1000)]] = []
    guest: Guest = Guest()
    retention: Retention = Retention()
    schedule: Schedule = Schedule()
    full_every_days: Annotated[int, Field(ge=0, le=365)] = 7
    immutable_days: Annotated[int, Field(ge=0, le=3650)] = 0
    parallel: Annotated[int, Field(ge=1, le=4)] = 1
    workers: Annotated[int, Field(ge=1, le=16)] = 4
    retries: Annotated[int, Field(ge=0, le=5)] = 0
    retry_minutes: Annotated[int, Field(ge=1, le=120)] = 10
    rpo_hours: Annotated[int, Field(ge=1, le=720)] | None = None  # None: the general goal
    rto_minutes: Annotated[int, Field(ge=1, le=43200)] | None = None
    boot_test: BootTest | None = None
    replica: Replica | None = None

    @field_validator("paths")
    @classmethod
    def no_parent(cls, v):
        if any(".." in re.split(r"[\\/]", p) for p in v):
            raise ValueError("Paths cannot contain ..")
        return v


class GoalsIn(M):
    rpo_hours: Annotated[int, Field(ge=1, le=720)]
    rto_minutes: Annotated[int, Field(ge=1, le=43200)]
    time: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] = "01:17"
    guest_mode: Literal["require", "prefer", "off"] = "prefer"
    retention: Retention
    remote_days: Annotated[int, Field(ge=1, le=3650)] = 30
    immutable_days: Annotated[int, Field(ge=0, le=3650)] = 7
    full_every_days: Annotated[int, Field(ge=0, le=365)] = 7
    retries: Annotated[int, Field(ge=0, le=5)] = 2
    retry_minutes: Annotated[int, Field(ge=1, le=120)] = 10
    boot_test: bool = False
    replica: bool = False
    proof: Proof


class FitJobs(M):
    jobs: Annotated[list[int], Field(min_length=1, max_length=1000)]
    parts: Annotated[list[Literal["schedule", "keep", "rest"]], Field(min_length=1)]


class PointRef(M):
    repo: int
    vm_key: str
    point: str


class ForgetVM(M):
    vm_key: Annotated[str, Field(min_length=1, max_length=100)]
    proof: Proof


class KeepVM(M):
    vm_key: Annotated[str, Field(min_length=1, max_length=100)]


class KeepPoint(PointRef):
    keep: bool
    note: Annotated[str, Field(max_length=200, pattern=r"^[^\x00-\x1f]*$")] = ""


class RestoreVM(PointRef):
    vcenter: int
    name: Name
    host: str
    datastore: str
    folder: str | None = None
    network: str | None = None
    networks: dict[Annotated[str, Field(pattern=r"^\d{1,2}$")], str | None] | None = None
    cpus: Annotated[int, Field(ge=1, le=768)] | None = None
    memory_mb: Annotated[int, Field(ge=4, le=25165824, multiple_of=4)] | None = None
    connect_nics: bool = False
    keep_mac: bool = False
    keep_uuid: bool = False
    thin: bool = True
    power_on: bool = False
    new_tpm: bool = False


class RestoreInPlace(PointRef):
    vcenter: int
    power_on: bool = True
    host: str | None = None  # only for a deleted VM whose old place is not known or gone
    datastore: str | None = None
    new_tpm: bool = False
    disconnect_nics: bool = False
    proof: Proof


class RestoreDisk(PointRef):
    vcenter: int
    vm: str
    disk: Annotated[int, Field(ge=0, le=255)]


class InstantIn(PointRef):
    vcenter: int
    name: Name
    host: str
    network: str | None = None
    connect_nics: bool = False
    power_on: bool = True
    move_to: str | None = None  # a datastore, to move the VM there in the background as soon as it runs
    thin: bool = True


class Files(M):
    volume: str
    paths: Annotated[list[str], Field(min_length=1, max_length=1000)]


class ToGuest(Files):
    vcenter: int
    vm: str
    vm_name: str = ""
    creds: int
    dest: Annotated[str, Field(min_length=1, max_length=1000)]
    overwrite: bool = False


class AppIn(Files):
    vcenter: int
    vm: str
    creds: int
    folder: str
    instance: str = ""
    database: str = ""
    target_database: str = ""
    tables: list[str] = []
    drop_after: bool = False
    mailbox: str = ""
    target: str = ""
    mail_folders: list[str] = []


class DeletePoint(PointRef):
    proof: Proof


class SettingsIn(M):
    require_mfa: bool = False
    four_eyes: bool = False
    maintenance_hour: Annotated[int, Field(ge=0, le=23)] = 12
    exclusions: list[str] = []
    nfs_address: Annotated[str, Field(pattern=r"^[0-9a-fA-F.:]{0,45}$")] = ""
    report: Literal["off", "daily", "weekly"] = "off"
    report_hour: Annotated[int, Field(ge=0, le=23)] = 8
    speed_mb: Annotated[int, Field(ge=0, le=100000)] = 0
    speed_from: Annotated[int, Field(ge=0, le=23)] = 0
    speed_to: Annotated[int, Field(ge=0, le=23)] = 0
    syslog_host: Annotated[str, Field(max_length=253)] = ""
    syslog_port: Annotated[int, Field(ge=1, le=65535)] = 514
    syslog_proto: Literal["udp", "tcp"] = "udp"
    old_port: bool | None = None
    site: Site | None = None
    nas_wait: Annotated[int, Field(ge=0, le=1440)] = 120
    proof: Proof


class ZoneIn(M):
    zone: Annotated[str, Field(max_length=64)]  # empty: the machine's own
    proof: Proof


class HelperIn(M):
    name: Annotated[str, Field(min_length=1, max_length=60)]
    places: Annotated[list[Annotated[str, Field(max_length=300)]], Field(min_length=1, max_length=100)]
    proof: Proof


class NasSays(M):
    nas: Literal["off", "on"]


class AlertDraft(M):
    id: Annotated[str, Field(pattern=r"^[0-9a-f]{12}$")] | None = None
    kind: Literal["discord", "slack", "teams", "googlechat", "mattermost", "telegram", "ntfy", "pushover", "gotify", "matrix",
                  "pagerduty", "email", "webhook"]  # fmt: skip
    name: Name
    enabled: bool = True
    level: Literal["failures", "problems", "all"] = "problems"
    summary: bool = True
    brief: bool = False
    mention: Literal["", "here", "everyone"] = ""
    fields: dict[Annotated[str, Field(max_length=20)], bool | int | Annotated[str, Field(max_length=2000)]] = {}


class AlertIn(AlertDraft):
    proof: Proof


class ProofOnly(M):
    proof: Proof


class TelegramIn(M):
    token: Secret = ""
    id: Annotated[str, Field(pattern=r"^[0-9a-f]{12}$")] | None = None


class OffsiteIn(M):
    site: Site | None = None
    enabled: bool = True
    kind: Literal["link", "ssh", "share", "folder"] = "ssh"
    side: Literal["here", "there", "tail"] = "here"  # for a link: where the port is open, or that Tailscale finds the way
    tail_key: Annotated[str, Field(max_length=300)] = ""
    share: Share | None = None
    host: Annotated[str, Field(max_length=253)] = ""
    port: Annotated[int, Field(ge=1, le=65535)] = 22
    user: Annotated[str, Field(max_length=32)] = ""
    host_key: Annotated[str, Field(max_length=2000)] = ""
    path: Annotated[str, Field(max_length=300)] = ""
    vms: Literal["all", "only", "except"] = "all"
    vm_keys: Annotated[list[Annotated[str, Field(max_length=100)]], Field(max_length=10000)] = []
    every: Literal["all", "day", "week", "month"] = "all"  # the first backup of each, or all of them
    when: Literal["after", "daily", "manual"] = "after"
    time: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] = "03:00"
    days: list[Annotated[int, Field(ge=0, le=6)]] = []
    mbit: Annotated[int, Field(ge=0, le=100000)] = 0
    from_: Annotated[str, Field(alias="from", pattern=r"^(([01]\d|2[0-3]):[0-5]\d)?$")] = ""  # copy only between these times
    until: Annotated[str, Field(pattern=r"^(([01]\d|2[0-3]):[0-5]\d)?$")] = ""
    outside: Literal["wait", "slow"] = "wait"  # for the rest of the day
    slow_mbit: Annotated[int, Field(ge=1, le=100000)] = 50
    check_days: Annotated[int, Field(ge=0, le=365)] = 30
    keep_days: Annotated[int, Field(ge=1, le=3650)] | None = None  # None: the general default
    line: Literal["any", "stop", "slow"] = "any"  # while the internet runs over another line than the main one
    line_mbit: Annotated[int, Field(ge=1, le=100000)] = 10
    proof: Proof


class LineOf(M):
    repo: int
    n: Annotated[int, Field(ge=1, le=99)] = 1
    line: Literal["any", "stop", "slow"]
    line_mbit: Annotated[int, Field(ge=1, le=100000)] = 10


class LineIn(M):
    by: Literal["provider", "name", "second", "address"] = "provider"
    host: Annotated[str, Field(max_length=253)] = ""
    second: Annotated[str, Field(max_length=60)] = ""
    now_main: bool = False  # the line in use now is the main one
    busy: Annotated[int, Field(ge=10, le=600)] = line.BUSY  # seconds between two looks while a copy runs
    idle: Annotated[int, Field(ge=30, le=3600)] = line.IDLE
    steady: Annotated[int, Field(ge=0, le=7200)] = line.STEADY  # seconds that the main line has to be back
    lost: Literal["stop", "go"] = "stop"  # while it cannot be told
    alert: bool = False
    token: Annotated[str, Field(max_length=200, pattern=r"^[\w.-]*$")] = ""
    forget: bool = False
    copies: Annotated[list[LineOf], Field(max_length=200)] = []
    proof: Proof


class FarPoint(M):
    vm_key: Annotated[str, Field(max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]
    point: Annotated[str, Field(max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]


class Override(M):
    ignore: Literal["no", "run", "hours", "always"]
    hours: Annotated[int, Field(ge=1, le=168)] = 4
    mbit: Annotated[int, Field(ge=0, le=100_000)] = 0  # the speed until then. 0 is as fast as it goes
    past: bool = False  # also outside the hours for copying
    line: bool = False  # also over another internet line than the main one


class Bring(M):
    points: Annotated[list[FarPoint], Field(min_length=1, max_length=500)]


class AgentIn(M):
    name: Name
    repo: int
    volumes: list[str] = []
    schedule: Schedule = Schedule()
    retention: Retention = Retention(last=14)
    immutable_days: Annotated[int, Field(ge=0, le=3650)] = 0


class Only(M):
    proof: Proof


class UpdateIn(M):
    version: Annotated[str, Field(pattern=r"^\d{1,6}\.\d{1,6}\.\d{1,6}$")]
    proof: Proof


def _hex(fingerprint: str) -> str:
    return re.sub("[^0-9a-f]", "", fingerprint.lower())


def create_app(db: Database, engine: Engine, setup_token: Path, fingerprint: str = "") -> FastAPI:  # noqa: C901
    app = FastAPI(title="Selfhosted VMware Backup", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    auth = Auth(db)

    def ip(req: Request) -> str:
        return req.client.host if req.client else "?"

    # ------------------------------------------------------------------ guards

    @app.middleware("http")
    async def headers(req: Request, call_next):
        limit = 80 << 20 if req.url.path.startswith("/agent/") else 4 << 20
        try:
            if int(req.headers.get("content-length", 0)) > limit or "chunked" in req.headers.get("transfer-encoding", ""):
                return JSONResponse({"error": "Request is too large"}, 413)
        except ValueError:
            return JSONResponse({"error": "Bad request"}, 400)
        if ports.OLD in engine.ports[1:] and req.scope["server"][1] == ports.OLD and not db.setting("old_port"):
            return JSONResponse({"error": "This server no longer answers on this port. Use its address without a port."}, 421)
        r: Response = await call_next(req)
        r.headers["Content-Security-Policy"] = CSP
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        r.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        r.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        r.headers["Strict-Transport-Security"] = "max-age=31536000"
        r.headers.setdefault("Cache-Control", "no-store" if req.url.path.startswith(("/api", "/agent")) else "no-cache")
        return r

    for err, status in ((EngineError, 409), (reports.ReportError, 400), (RepositoryError, 409), (VSphereError, 502), (GuestFSError, 409),
                        (instant.InstantError, 409), (offsite.OffsiteError, 409), (directory.DirectoryError, 409), (link.LinkError, 409),
                        (LineError, 409),
                        (update.UpdateError, 409), (alerts.AlertError, 409),
                        (storage.StorageError, 409), (apps.AppError, 400), (AgentError, 400)):  # fmt: skip

        def handler(_req, e, status=status):
            return JSONResponse({"error": str(e)}, status)

        app.add_exception_handler(err, handler)

    @app.exception_handler(AuthError)
    async def auth_error(_req, e: AuthError):
        return JSONResponse({"error": str(e), "code": e.code}, e.status)

    @app.exception_handler(Exception)
    async def crash(_req, e: Exception):
        ref = secrets.token_hex(4)
        print(f"Unexpected error {ref}: {type(e).__name__}: {e}", flush=True)
        return JSONResponse({"error": f"Something went wrong. The server log has details under {ref}."}, 500)

    def session(req: Request, partial: bool = False) -> dict:
        bearer = req.headers.get("authorization", "")
        if bearer.startswith("Bearer "):
            token = bearer[7:]
        else:
            token = req.cookies.get(COOKIE, "")
            # Browsers attach cookies by themselves, so changes also need a header no other site can add.
            if req.method not in ("GET", "HEAD") and req.headers.get("x-requested-with") != "vmbackup":
                raise AuthError("Request blocked", 403)
        u = auth.session(token, present="x-unattended" not in req.headers) if token else None
        if not u:
            raise AuthError("Sign in to continue")
        u["token"] = token
        if not partial:
            if u["must_change"]:
                raise AuthError("Choose a new password first", 403, "must_change")
            if not u["mfa"] and db.setting("require_mfa", False):
                raise AuthError("Set up two-factor sign-in first", 403, "need_mfa")
        return u

    def partial(req: Request) -> dict:
        return session(req, True)

    def need(perm: str):
        def check(req: Request) -> dict:
            u = session(req)
            if perm not in ROLES[u["role"]]:
                raise AuthError("Your role does not allow this", 403)
            return u

        return Depends(check)

    View, Run, Restore, Admin = need("view"), need("run"), need("restore"), need("admin")

    def log(req: Request, u: dict, action: str, detail: str = "") -> None:
        db.audit(u["name"], ip(req), action, detail)
        watch.syslog(db, f"user={u['name']} ip={ip(req)} action={action} {detail}", 5)

    def prove(req: Request, u: dict, p: Proof, what: str) -> None:
        try:
            auth.reauthenticate(u["id"], p.password, p.code)
        except AuthError:
            log(req, u, "reauth failed", what)
            raise

    # ------------------------------------------------------------------ approvals

    def _delete_point(a: dict) -> None:
        engine.repo(a["repo"]).delete_point(a["vm_key"], a["point"])

    def _delete_vm(a: dict) -> dict:
        return engine.forget_vm(a["vm_key"], a["name"], a["by"])

    def _delete_repo(a: dict) -> None:
        engine.close_repo(a["id"])
        db.x("DELETE FROM repos WHERE id=?", a["id"])
        if s := db.setting(f"share:{a['id']}"):
            storage.ask("remove", name=s["name"])
        for at in offsite.slots(db, a["id"]):
            _forget(at, db.setting(f"offsite:{at}") or {})
            for k in ("offsite", "offsite_next", "offsite_state"):
                db.x("DELETE FROM settings WHERE k=?", f"{k}:{at}")
        for k in ("share", "nas", "newest"):
            db.x("DELETE FROM settings WHERE k=?", f"{k}:{a['id']}")

    def _delete_job(a: dict) -> None:
        db.x("DELETE FROM jobs WHERE id=?", a["id"])
        db.x("DELETE FROM settings WHERE k=?", f"seen:{a['id']}")

    def _offsite_off(a: dict) -> None:
        at = offsite.slot(a["id"], a.get("n", 1))
        cfg = db.setting(f"offsite:{at}") or {}
        _forget(at, cfg)  # no open port and no mounted share for something that is off
        db.set_setting(f"offsite:{at}", {k: v for k, v in cfg.items() if k not in ("mount", "linked")} | {"enabled": False})

    def _four_eyes_off(_a: dict) -> None:
        db.set_setting("four_eyes", False)

    ACTIONS = {"delete restore point": _delete_point, "delete all backups of a VM": _delete_vm, "remove repository": _delete_repo,
               "delete job": _delete_job,
               "turn off offsite copy": _offsite_off, "turn off approvals": _four_eyes_off}  # fmt: skip

    def guarded(req: Request, u: dict, action: str, title: str, args: dict) -> dict:
        """Do it now, or park it until a different administrator agrees."""
        if db.setting("four_eyes", False):
            aid = db.x("INSERT INTO approvals(ts,user,action,title,args) VALUES(?,?,?,?,?)",
                       time.time(), u["name"], action, title, json.dumps(args))  # fmt: skip
            log(req, u, "approval requested", f"{action}: {title}")
            return {"waiting": aid, "message": "Another administrator must approve this"}
        did = ACTIONS[action](args) or {}
        log(req, u, action, title)
        return {"ok": True, **did}

    @app.get("/api/approvals")
    def approvals(u=Admin):
        return db.q("SELECT id,ts,user,action,title,status,decided_by,decided FROM approvals ORDER BY id DESC LIMIT 100")

    @app.post("/api/approvals/{aid}/{decision}")
    def decide(aid: int, decision: Literal["approve", "reject"], b: Only, req: Request, u=Admin):
        prove(req, u, b.proof, f"approval {aid}")
        with db.lock:
            a = db.one("SELECT * FROM approvals WHERE id=? AND status='waiting' AND ts>?", aid, time.time() - 7 * 86400)
            if not a:
                raise HTTPException(404, "That request is no longer waiting")
            if decision == "approve" and a["user"].lower() == u["name"].lower():
                raise AuthError("Someone other than the person who asked must approve it", 403)
            db.x("UPDATE approvals SET status=?, decided_by=?, decided=? WHERE id=?",
                 "approved" if decision == "approve" else "rejected", u["name"], time.time(), aid)  # fmt: skip
        if decision == "approve":
            ACTIONS[a["action"]](json.loads(a["args"]))
        log(req, u, f"approval {decision}", f"{a['action']}: {a['title']} (asked by {a['user']})")
        return {"ok": True}

    # ------------------------------------------------------------------ sign-in

    @app.get("/api/status")
    def status():
        return {"setup": db.one("SELECT 1 FROM users") is None, "product": "Selfhosted VMware Backup"}

    @app.post("/api/setup")
    def setup(b: Setup, req: Request):
        auth._check_throttle("setup")
        with db.lock:
            if db.one("SELECT 1 FROM users"):
                raise AuthError("This server is already set up", 409)
            want = setup_token.read_text().strip() if setup_token.exists() else ""
            if not want or not secrets.compare_digest(want.encode(), b.token.strip().encode()):
                auth._fail("setup")
                raise AuthError("That setup code is not right. Copy it again from the server.", 403)
            auth.create_user(b.name, b.password, "admin")
        setup_token.unlink(missing_ok=True)
        db.audit(b.name, ip(req), "server set up")
        return {"ok": True}

    @app.post("/api/login")
    def login(b: Login, req: Request, res: Response):
        try:
            token, u = auth.login(b.name, b.password, b.code, ip(req), req.headers.get("user-agent", ""))
        except AuthError as e:
            if e.code != "need_code":
                db.audit(b.name[:64], ip(req), "sign-in failed")
                watch.syslog(db, f"user={b.name[:64]} ip={ip(req)} action=sign-in failed", 4)
            raise
        log(req, u, "signed in", b.client)
        if b.client == "desktop":
            return {"token": token}
        res.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="strict", path="/", max_age=12 * 3600)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(req: Request, res: Response, u: dict = Depends(partial)):
        auth.logout(u["token"])
        res.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return {"ok": True}

    @app.get("/api/me")
    def me(u: dict = Depends(partial)):
        required = bool(db.setting("require_mfa", False))
        return {"name": u["name"], "role": u["role"], "mfa": bool(u["mfa"]), "source": u["source"], "must_change": bool(u["must_change"]),
                "mfa_required": required, "need_mfa": required and not u["mfa"], "can": sorted(ROLES[u["role"]]),
                "version": __version__, "server": socket.gethostname(), "fingerprint": fingerprint, "clock": clock.status(db),
                "news": bool(update.news(db, u["id"])), "update": update.available() if u["role"] == "admin" else ""}  # fmt: skip

    @app.get("/api/news")
    def news(u=View, every: bool = False):
        return {"version": __version__, "parts": update.changes()[:20] if every else update.news(db, u["id"])}

    @app.post("/api/news/seen")
    def news_seen(u=View):
        update.saw(db, u["id"])
        return {"ok": True}

    @app.get("/api/server")
    def server(u=View, span: Literal["live", "hour", "day", "week", "month"] = "live"):
        return {**engine.machine.report(span), "version": __version__, "name": socket.gethostname()}

    @app.post("/api/me/password")
    def change_password(b: PasswordChange, req: Request, u: dict = Depends(partial)):
        auth.reauthenticate(u["id"], b.old, b.code)
        if b.old == b.new:
            raise AuthError("Choose a different password", 400)
        auth.set_password(u["id"], b.new, keep=u["key"])
        log(req, u, "password changed")
        return {"ok": True}

    @app.post("/api/me/mfa/begin")
    def mfa_begin(b: Only, u: dict = Depends(partial)):
        auth.reauthenticate(u["id"], b.proof.password, "")
        secret, uri = auth.begin_totp(u["id"])
        return {"secret": secret, "qr": segno.make(uri).svg_data_uri(scale=5, dark="#111", light="#fff")}

    @app.post("/api/me/mfa/finish")
    def mfa_finish(req: Request, code: str = Body(embed=True, max_length=8), u: dict = Depends(partial)):
        codes = auth.finish_totp(u["id"], code)
        log(req, u, "two-factor turned on")
        return {"recovery": codes}

    @app.post("/api/me/mfa/off")
    def mfa_off(b: Only, req: Request, u: dict = Depends(partial)):
        prove(req, u, b.proof, "two-factor off")
        if db.setting("require_mfa", False):
            raise AuthError("This server requires two-factor sign-in. An administrator can change that in Settings.", 409)
        auth.stop_totp(u["id"])
        log(req, u, "two-factor turned off")
        return {"ok": True}

    # ------------------------------------------------------------------ users

    @app.get("/api/users")
    def users(u=Admin):
        return db.q("SELECT id,name,role,mfa,disabled,created,source FROM users ORDER BY name")

    @app.post("/api/users")
    def add_user(b: UserIn, req: Request, u=Admin):
        prove(req, u, b.proof, "add user")
        if db.one("SELECT 1 FROM users WHERE name=?", b.name):
            raise AuthError("That name is taken", 409)
        uid = auth.create_user(b.name, b.password, b.role, must_change=True)
        log(req, u, "user added", f"{b.name} as {b.role}")
        return {"id": uid}

    def _last_admin(uid: int) -> bool:
        """Whether this is the only administrator that works without the directory. One such account always stays."""
        return not db.one("SELECT 1 FROM users WHERE role='admin' AND source='local' AND disabled=0 AND id<>?", uid)

    @app.patch("/api/users/{uid}")
    def edit_user(uid: int, b: UserEdit, req: Request, u=Admin):
        prove(req, u, b.proof, "edit user")
        t = db.one("SELECT * FROM users WHERE id=?", uid)
        if not t:
            raise HTTPException(404, "User not found")
        if t["source"] == "ldap" and (b.password or (b.role and b.role != t["role"])):
            raise AuthError("The directory decides this account's password and role. Change it there.", 409)
        if t["role"] == "admin" and t["source"] == "local" and (b.disabled or (b.role and b.role != "admin")) and _last_admin(uid):
            raise AuthError("At least one administrator must remain", 409)
        if b.role:
            db.x("UPDATE users SET role=? WHERE id=?", b.role, uid)
        if b.disabled is not None:
            db.x("UPDATE users SET disabled=? WHERE id=?", int(b.disabled), uid)
        if b.password:
            auth.set_password(uid, b.password, must_change=True)
        if b.reset_mfa:
            auth.stop_totp(uid)
        db.x("DELETE FROM sessions WHERE user=? AND token<>?", uid, u["key"])
        done = [k for k in ("role", "disabled", "password", "reset_mfa") if getattr(b, k) not in (None, False)]
        log(req, u, "user changed", f"{t['name']}: {', '.join(done)}")
        return {"ok": True}

    @app.post("/api/users/{uid}/delete")
    def delete_user(uid: int, b: Only, req: Request, u=Admin):
        prove(req, u, b.proof, "delete user")
        t = db.one("SELECT name,source FROM users WHERE id=?", uid)
        if uid == u["id"] or (t and t["source"] == "local" and _last_admin(uid)):
            raise AuthError("You cannot delete this account", 409)
        db.x("DELETE FROM users WHERE id=?", uid)
        log(req, u, "user deleted", t["name"] if t else str(uid))
        return {"ok": True}

    # ------------------------------------------------------------------ directory sign-in

    @app.get("/api/ldap")
    def ldap(u=Admin):
        return directory.public(db)

    @app.post("/api/ldap/certificates")
    def ldap_certificates(b: LdapLook, u=Admin):
        return directory.certificates(directory.names(b.model_dump()))

    @app.post("/api/ldap/try")
    def ldap_try(b: LdapTry, req: Request, u=Admin):
        auth._check_throttle("ldap-try")
        d = b.model_dump()
        name, password = d.pop("try_name").strip(), d.pop("try_password")
        r = directory.check(db, directory.draft(db, d), name, password)
        if r.get("password") is False:
            auth._fail("ldap-try")  # not a place to guess passwords either
        log(req, u, "directory sign-in tested", name)
        return r

    @app.put("/api/ldap")
    def ldap_save(b: LdapSave, req: Request, u=Admin):
        prove(req, u, b.proof, "directory sign-in")
        if not b.enabled:
            if c := directory.load(db):
                db.set_setting("ldap", {**c, "enabled": False})
            db.x("DELETE FROM sessions WHERE user IN (SELECT id FROM users WHERE source='ldap')")
            log(req, u, "directory sign-in turned off")
            return {"ok": True}
        c = directory.draft(db, b.model_dump())
        c["groups"] = directory.check(db, c)["groups"]
        directory.save(db, c)
        # Whoever was let in under the old rules signs in again under the new ones.
        db.x("DELETE FROM sessions WHERE token<>? AND user IN (SELECT id FROM users WHERE source='ldap')", u["key"])
        log(req, u, "directory sign-in changed", f"{', '.join(c['servers'])}: " + "; ".join(f"{r} {g}" for r, g in c["groups"].items()))
        return {"ok": True}

    # ------------------------------------------------------------------ vCenter

    @app.get("/api/vcenters")
    def vcenters(u=View):
        rows = db.q("SELECT id,name,host,port,user,fingerprint,proxy_uuid FROM vcenters ORDER BY name")
        for r in rows:
            s = db.setting(vcenter_account.key(r["id"]))
            r["account"] = s and {"changed": s["changed"], "next": vcenter_account.due(s), "error": s.get("error", ""),
                                  "ends": s["changed"] + s["days"] * vcenter_account.DAY if s["days"] else None}  # fmt: skip
        return rows

    @app.get("/api/self")
    def own_uuid(u=Admin):
        return {"uuid": vcenter_account.own_uuid()}

    @app.post("/api/vcenters/fingerprint")
    def probe(req: Request, u=Admin, host: str = Body(pattern=r"^[A-Za-z0-9.:-]{1,253}$"), port: int = Body(443)):
        try:
            return {"fingerprint": fetch_fingerprint(host, port)}
        except OSError as e:
            raise VSphereError(f"Cannot reach {host}: {e}") from e

    def _vcenter_password(b: VCenterIn, vid: int | None) -> str:
        """The typed password, or the saved one if it would go to the same place as before."""
        if b.password:
            return b.password
        old = db.one("SELECT * FROM vcenters WHERE id=?", vid) if vid else None
        if not old or (old["host"], old["port"], old["user"]) != (b.host, b.port, b.user):
            raise HTTPException(400, "Enter the vCenter password")
        return db.unseal(old["password"], f"vcenter:{old['host']}")

    def _test_vcenter(host: str, user: str, pw: str, fp: str, port: int, uuid: str) -> dict:
        """Everything a backup needs from vCenter, tried without changing anything."""
        steps: list[dict] = []

        def step(name: str, ok: bool, detail: str = "", optional: bool = False) -> None:
            steps.append({"name": name, "ok": ok, "detail": detail, "optional": optional})

        vc = engine.vcenter_factory(host, user, pw, _hex(fp), port)
        try:
            step("Sign in", True, vc.about()["name"])
            vm = vc.find_vm_by_uuid(uuid) if uuid else None
            step("Find this backup server", bool(vm), vm.name if vm else "This vCenter shows no VM with that UUID to this account.")
            if vm:
                on = any(o.key.lower() == "disk.enableuuid" and str(o.value).lower() == "true" for o in vm.config.extraConfig or [])
                step("Unique disk IDs", on, "On" if on else "Set disk.EnableUUID to TRUE on this VM. The installer can do it.")
            for m in vcenter_role.missing(vc):
                step(m["use"], not m["missing"], "; ".join(m["missing"]) or "Allowed", m["optional"])
        except LoginRejected as e:
            why = vcenter_account.why_not(host, port, _hex(fp), user, pw)
            step("Sign in", False, f"{e}. {why}".strip())
        except (VSphereError, vmodl.MethodFault, OSError) as e:
            step("Check permissions" if steps else "Sign in", False, msg(e))
        finally:
            vc.close()
        return {"ok": all(s["ok"] or s["optional"] for s in steps), "steps": steps}

    @app.get("/api/vcenter-role")
    def role_list(u=Admin):
        return [{"use": use, "group": group, "names": list(items.values()), "optional": use in vcenter_role.OPTIONAL}
                for use, group, items in vcenter_role.ROLE]  # fmt: skip

    @app.post("/api/vcenters/test")
    def test_vcenter(b: VCenterTest, req: Request, u=Admin):
        r = _test_vcenter(b.host, b.user, _vcenter_password(b, b.id), b.fingerprint, b.port, b.proxy_uuid)
        log(req, u, "vCenter tested", f"{b.host} as {b.user}: {'ok' if r['ok'] else 'problems found'}")
        return r

    @app.post("/api/vcenters/{vid}/test")
    def test_saved_vcenter(vid: int, req: Request, u=Admin):
        v = db.one("SELECT * FROM vcenters WHERE id=?", vid)
        if not v:
            raise HTTPException(404, "That vCenter is no longer here")
        pw = db.unseal(v["password"], f"vcenter:{v['host']}")
        r = _test_vcenter(v["host"], v["user"], pw, v["fingerprint"] or "", v["port"], v["proxy_uuid"])
        log(req, u, "vCenter tested", f"{v['host']} as {v['user']}: {'ok' if r['ok'] else 'problems found'}")
        return r

    def _save_vcenter(b: VCenterIn, vid: int | None) -> int:
        old = db.one("SELECT host,user FROM vcenters WHERE id=?", vid) if vid else None
        if vid and not old:
            raise HTTPException(404, "That vCenter is no longer here")
        row = b.model_dump() | {"password": _vcenter_password(b, vid), "fingerprint": _hex(b.fingerprint)}
        got = vcenter_account.store(db, engine.vcenter_factory, **row, vid=vid)
        if old:
            engine.forget_vcenter(vid)
            if b.password or (old["host"], old["user"]) != (b.host, b.user):
                vcenter_account.leave(db, vid)  # somebody looks after this password now
        return got

    @app.post("/api/vcenters/setup")
    def make_account(b: VCenterSetup, req: Request, u=Admin):
        """Make the account, its role and its permissions, and add the vCenter with it."""
        if not b.host or not b.proxy_uuid:
            raise HTTPException(400, "Enter the vCenter's address and this server's VM UUID")
        fp, same = _hex(b.fingerprint), {"host": b.host, "port": b.port, "proxy_uuid": b.proxy_uuid}
        r = vcenter_account.setup(engine.vcenter_factory, **same, fingerprint=fp, admin=b.admin, admin_password=b.admin_password,
                                  account=b.account, mode="reset" if b.reset else "make")  # fmt: skip
        if r["exists"]:
            return {"exists": True, "user": r["user"]}
        log(req, u, "vCenter account set up", f"{r['user']} on {b.host}, by {b.admin}{', new password' if b.reset else ''}")
        vid = vcenter_account.store(db, engine.vcenter_factory, **same, name=b.name, user=r["user"], password=r["password"],
                                    fingerprint=fp, fresh=True)  # fmt: skip
        vcenter_account.manage(db, vid, r["days"])
        log(req, u, "vCenter added", b.host)
        test = _test_vcenter(b.host, r["user"], r["password"], fp, b.port, b.proxy_uuid)
        return {"exists": False, "id": vid, "user": r["user"], "days": r["days"], "test": test}

    @app.post("/api/vcenters/{vid}/setup")
    def repair_account(vid: int, b: VCenterSetup, req: Request, u=Admin):
        """Put the role and the permissions of a connected vCenter's account right, and give it a new password if asked."""
        v = db.one("SELECT * FROM vcenters WHERE id=?", vid)
        if not v:
            raise HTTPException(404, "That vCenter is no longer here")
        same = {k: v[k] for k in ("host", "port", "fingerprint", "proxy_uuid")}
        r = vcenter_account.setup(engine.vcenter_factory, **same, admin=b.admin, admin_password=b.admin_password, account=v["user"],
                                  mode="reset" if b.reset else "keep")  # fmt: skip
        log(req, u, "vCenter account set up", f"{v['user']} on {v['host']}, by {b.admin}{', new password' if b.reset else ''}")
        pw = r["password"] or db.unseal(v["password"], f"vcenter:{v['host']}")
        if b.reset:
            vcenter_account.store(db, engine.vcenter_factory, **same, name=v["name"], user=r["user"], password=pw, vid=vid, fresh=True)
            vcenter_account.manage(db, vid, r["days"])
            engine.vcenter(vid)
        test = _test_vcenter(v["host"], r["user"], pw, v["fingerprint"] or "", v["port"], v["proxy_uuid"])
        return {"exists": False, "id": vid, "user": r["user"], "days": r["days"], "test": test}

    @app.post("/api/vcenters")
    def add_vcenter(b: VCenterIn, req: Request, u=Admin):
        vid = _save_vcenter(b, None)
        log(req, u, "vCenter added", b.host)
        return {"id": vid}

    @app.put("/api/vcenters/{vid}")
    def edit_vcenter(vid: int, b: VCenterIn, req: Request, u=Admin):
        _save_vcenter(b, vid)
        log(req, u, "vCenter changed", b.host)
        return {"id": vid}

    @app.post("/api/vcenters/{vid}/delete")
    def del_vcenter(vid: int, b: Only, req: Request, u=Admin):
        prove(req, u, b.proof, "remove vCenter")
        if any(json.loads(j["spec"])["vcenter"] == vid for j in db.q("SELECT spec FROM jobs")):
            raise EngineError("Delete the jobs that use this vCenter first")
        db.x("DELETE FROM vcenters WHERE id=?", vid)
        vcenter_account.leave(db, vid)
        engine.forget_vcenter(vid)
        log(req, u, "vCenter removed", str(vid))
        return {"ok": True}

    @app.get("/api/vcenters/{vid}/targets")
    def targets(vid: int, u=View):
        return engine.vcenter(vid).list_targets()

    @app.get("/api/vcenters/{vid}/tags")
    def tags(vid: int, u=View):
        keys = {v.moref: v.instance_uuid for v in engine.vcenter(vid).list_vms()}
        return {k: [keys[m] for m in v if m in keys] for k, v in engine.vcenter(vid).tagged().items()}

    @app.get("/api/vms")
    def vms(u=View):
        return watch.coverage(engine)

    @app.get("/api/snapshots")
    def snapshots(u=View, days: float = 3):
        return [{**s, "vcenter": v["name"]} for v in db.q("SELECT id,name FROM vcenters")
                for s in engine.vcenter(v["id"]).old_snapshots(days)]  # fmt: skip

    # ------------------------------------------------------------------ repositories

    @app.get("/api/repos")
    def repos(u=View):
        out = []
        rows = db.q("SELECT id,name,path FROM repos ORDER BY name")
        shares = {r["id"]: db.setting(f"share:{r['id']}") for r in rows}
        up = storage.connected() if any(shares.values()) else {}
        for r in rows:
            r["offsite"] = offsite.status(engine, r["id"])
            r["off"] = naspower.repo_off(db, r["id"])
            r["copies"] = [c for at in offsite.slots(db, r["id"]) if (c := offsite.status(engine, at)).get("enabled")]
            if s := shares[r["id"]]:
                r["share"] = {**s, "connected": up.get(s["name"], False)}
                if not r["share"]["connected"]:
                    engine.close_repo(r["id"])
                    out.append({**r, "error": f"{s['host']} is not connected. This server tries again every minute."})
                    continue
            try:
                usage = engine.usage(r["id"])  # first, because it does not hang when the NAS is off
                own = Path(r["path"]).stat().st_dev == Path("/").stat().st_dev
                out.append({**r, **usage, "points": len(engine.points(r["id"])), "system_disk": own,
                            "protected": engine.repo(r["id"]).protected, "nas": engine.repo(r["id"]).plain,
                            "days_left": report.days_left(db.setting(f"space:{r['id']}", []), time.time())})  # fmt: skip
            except (EngineError, RepositoryError, OSError) as e:
                if isinstance(e, RepositoryAway) and s:
                    r["share"]["connected"] = False
                    e = f"{e}. This server tries again every minute."
                out.append({**r, "error": str(e)})
        return out

    @app.post("/api/repos")
    def add_repo(b: RepoIn, req: Request, u=Admin):
        if bool(b.path) == bool(b.share):
            raise HTTPException(400, "Choose either a share or a folder")
        if db.one("SELECT 1 FROM repos WHERE name=?", b.name):
            raise EngineError("There is already a repository with that name")
        if b.create and b.passphrase:
            check_passphrase(b.passphrase)
        if not b.share:
            return {"id": _add_repo(b, b.path, req, u)}
        for r in db.q("SELECT id FROM repos"):
            s = db.setting(f"share:{r['id']}")
            if s and all(s[k] == getattr(b.share, k) for k in ("kind", "host", "share", "folder")):
                raise EngineError("That folder is already added as a repository")
        name = storage.new_name(b.name)
        got = storage.ask("connect", name=name, found="empty" if b.create else "repository", **b.share.model_dump())
        try:
            rid = _add_repo(b, got["path"], req, u)
        except Exception:
            with contextlib.suppress(storage.StorageError):
                storage.ask("remove", name=name)
            raise
        db.set_setting(f"share:{rid}", {"name": name, "id": engine.repo(rid).id, **b.share.model_dump(exclude={"password"})})
        _site(b.site)
        return {"id": rid}

    @app.post("/api/shares/find")
    def find_shares(b: ShareTest, req: Request, u=Admin):
        return {"shares": storage.ask("find", **_share_args(b))["shares"]}

    @app.post("/api/shares/test")
    def test_share(b: ShareTest, req: Request, u=Admin):
        r = storage.ask("test", **_share_args(b))
        return {k: r[k] for k in ("found", "free", "total", "protected")}

    def _share_args(b: ShareTest) -> dict:
        s = db.setting(f"share:{b.repo}") if b.repo else None
        return {**b.model_dump(exclude={"repo"}), **({"name": s["name"]} if s else {})}

    @app.post("/api/repos/{rid}/share")
    def change_share(rid: int, b: Share, req: Request, u=Admin):
        """The same repository at a new address, or with a new password."""
        s = db.setting(f"share:{rid}")
        if not s:
            raise EngineError("That repository is not on a share this server connects")
        if busy := engine.busy():
            raise EngineError(f"Wait until this finishes: {', '.join(busy[:3])}")
        engine.close_repo(rid)
        storage.ask("connect", name=s["name"], found="repository", id=s["id"], **b.model_dump())
        db.set_setting(f"share:{rid}", {**s, **b.model_dump(exclude={"password"})})
        log(req, u, "repository share changed", f"{b.host} {b.share}")
        return {"ok": True}

    @app.post("/api/repos/{rid}/reconnect")
    def reconnect_share(rid: int, u=Run):
        s = db.setting(f"share:{rid}")
        if s:
            storage.ask("again", name=s["name"], folder=s["folder"])
        return {"ok": True}

    def _add_repo(b: RepoIn, where: str, req: Request, u: dict) -> int:
        path = str(Path(where).resolve())
        if db.one("SELECT 1 FROM repos WHERE path=?", path):
            raise EngineError("That repository is already added")
        if path == "/" or path.startswith(("/etc", "/usr", "/proc", "/sys", "/dev", "/boot", "/bin", "/lib", "/var/lib/vmbackup")):
            raise EngineError("Choose a folder made for backups")
        try:
            fn = Repository.create if b.create else Repository.open
            fn(path, b.passphrase, engine.state / "cache").close()
        except OSError as e:
            why = f"Cannot use {path}: {e.strerror}."
            if e.errno == errno.EROFS:
                why = "This server may only write under /mnt and /srv. Choose a folder there."
            elif e.errno in (errno.EACCES, errno.EPERM):
                why = (f"The backup service may not write to {path}. On the server, run: "
                       f"sudo install -d -o vmbackup -g vmbackup -m 700 {shlex.quote(path)}. "
                       "If that fails on a NAS share, give the share to one account on the NAS.")  # fmt: skip
            raise EngineError(why) from e
        rid = db.x("INSERT INTO repos(name,path,passphrase) VALUES(?,?,?)", b.name, path, db.seal(b.passphrase, f"repo:{path}"))
        if b.nas and b.create:
            engine.let_nas(rid, True)
            log(req, u, "repository leaves encryption to the NAS", b.name)
        log(req, u, "repository added", f"{path} on {b.share.host} {b.share.share}" if b.share else path)
        return rid

    @app.post("/api/repos/{rid}/delete")
    def del_repo(rid: int, b: Only, req: Request, u=Admin):
        prove(req, u, b.proof, "remove repository")
        if any(rid in (json.loads(j["spec"])["repo"], json.loads(j["spec"]).get("copy_repo")) for j in db.q("SELECT spec FROM jobs")):
            raise EngineError("Delete the jobs that use this repository first")
        r = db.one("SELECT name FROM repos WHERE id=?", rid)
        return guarded(req, u, "remove repository", r["name"] if r else str(rid), {"id": rid})

    @app.put("/api/repos/{rid}/nas")
    def set_nas(rid: int, b: NasIn, req: Request, u=Admin):
        r = db.one("SELECT name FROM repos WHERE id=?", rid)
        if not r:
            raise EngineError("Repository not found")
        if b.on:
            prove(req, u, b.proof, "turn off encryption")
        engine.let_nas(rid, b.on)
        log(req, u, "repository leaves encryption to the NAS" if b.on else "repository encrypts again", r["name"])
        return {"ok": True}

    @app.post("/api/repos/{rid}/maintain")
    def maintain(rid: int, req: Request, u=Admin):
        log(req, u, "cleanup started", str(rid))
        return {"run": engine.maintain(rid, u["name"])}

    @app.post("/api/repos/{rid}/verify")
    def verify(rid: int, req: Request, u=Run):
        log(req, u, "verification started", str(rid))
        return {"run": engine.verify(rid, None, None, u["name"])}

    @app.get("/api/offsite/key")
    def offsite_key(u=Admin):
        return {"public_key": offsite.public_key(engine)}

    @app.post("/api/offsite/host-key")
    def offsite_host_key(u=Admin, host: str = Body(max_length=253), port: int = Body(22, ge=1, le=65535)):
        return offsite.scan_host_key(host, port)

    Nth = Query(1, ge=1, le=99)  # which of the copies of a repository

    @app.put("/api/repos/{rid}/offsite")
    def set_offsite(rid: int, b: OffsiteIn, req: Request, u=Admin, n: int = Query(1, ge=0, le=99)):
        """Change one copy of a repository, or with n=0 add another."""
        prove(req, u, b.proof, "offsite copy")
        if not n:
            n = next(i for i in range(1, 100) if not (db.setting(f"offsite:{offsite.slot(rid, i)}") or {}).get("enabled"))
        at = offsite.slot(rid, n)
        old = db.setting(f"offsite:{rid}") or {}
        if not b.enabled:
            return guarded(req, u, "turn off offsite copy", str(rid), {"id": rid, "n": n}) if old.get("enabled") else {"ok": True}
        apart = {"proof", "share", "tail_key", "site"}
        cfg = {**b.model_dump(exclude=apart, by_alias=True), "repo": rid, "slot": at}
        if bool(b.from_) != bool(b.until):
            raise HTTPException(400, "Enter both times, from and until")
        if b.vms == "all":
            cfg["vm_keys"] = []
        elif not b.vm_keys:
            raise HTTPException(400, "Choose at least one VM")
        if b.line != "any":
            _first_line(req, u)
        if b.kind == "link":
            r = _link(at, cfg, old, req, u, tail_key=b.tail_key)
            _forget(at, {**old, "kind": "" if old.get("kind") == "link" else old.get("kind")})
            return {**r, "n": n}
        if b.kind == "share":
            _share(rid, cfg, old, b.share)
        _only_one(at, cfg)
        offsite.prepare(engine, engine.repo(rid), cfg)
        if old.get("kind") != b.kind:
            _forget(at, old)
        if any(old.get(k) != cfg.get(k) for k in ("kind", "host", "path", "share")):
            _new_place(at)
        db.set_setting(f"offsite:{at}", cfg)
        db.set_setting(f"offsite_next:{at}", offsite.first(cfg, time.time()))
        _site(b.site)
        log(req, u, "offsite copy changed", f"{b.user + '@' + b.host + ':' if b.kind == 'ssh' else ''}{b.path}")
        return {"ok": True, "n": n}

    def _only_one(at: str, cfg: dict) -> None:
        """Two copies in one folder would each remove what the other still keeps."""
        for x in offsite.slots(db, cfg["repo"]):
            other = db.setting(f"offsite:{x}") or {}
            if x != at and other.get("enabled") and offsite.place(other) == offsite.place(cfg) and cfg["kind"] != "link":
                raise EngineError("Another copy of this repository goes to that folder already. Choose another one.")

    def _share(rid: int, cfg: dict, old: dict, share: Share | None) -> None:
        """Connect a share for the copy, the same way as for a repository."""
        if not share:
            raise EngineError("Enter the NAS and the share")
        about = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM repos")}
        name = old.get("mount") or storage.new_name(f"offsite {about[rid]}")
        for i in about:
            s = db.setting(f"share:{i}") or {}
            if all(s.get(k) == getattr(share, k) for k in ("kind", "host", "share", "folder")):
                raise EngineError("A repository of this server is in that folder. Choose another NAS, or at least another folder.")
        got = storage.ask("connect", name=name, **share.model_dump())
        cfg |= {"mount": name, "path": got["path"], "share": share.model_dump(exclude={"password"})}

    def _new_place(at: str) -> None:
        """What is known about the old copy says nothing about the new one."""
        for k in ("offsite_state", "offsite_next"):
            db.x("DELETE FROM settings WHERE k=?", f"{k}:{at}")

    def _forget(at: int | str, old: dict) -> None:
        """Undo the connection of a copy that is made in another way from now on. What was copied stays where it is."""
        with contextlib.suppress(link.LinkError, storage.StorageError):
            if old.get("kind") == "link":
                link.ask("remove", name=link.name(at))
            elif old.get("kind") == "share" and old.get("mount"):
                storage.ask("remove", name=old["mount"])

    def _link(at: str, cfg: dict, old: dict, req: Request, u: dict, fresh: bool = False, tail_key: str = "") -> dict:
        """Save a copy over a private link. The other NAS is asked nothing yet: it first has to be set up with this text."""
        offsite.check_config(cfg)
        engine.repo(cfg["repo"])
        if offsite.running(engine, at):
            raise EngineError("A copy is being made now. Wait for it, or cancel it under Activity.")
        before = _paste(at, old) if old.get("kind") == "link" and old.get("linked") else None
        link.ask("set", name=link.name(at), side=cfg["side"], host=cfg["host"], port=cfg["port"], fresh=fresh, tail_key=tail_key)
        text = _paste(at, cfg)
        cfg["linked"] = text == before
        if not cfg["linked"] and (old.get("kind") != "link" or old.get("path") != cfg["path"] or old.get("side") != cfg["side"]):
            _new_place(at)
        db.set_setting(f"offsite:{at}", cfg)
        db.set_setting(f"offsite_next:{at}", offsite.first(cfg, time.time()))
        open_at = {"here": f"port {cfg['port']} open at this place", "there": f"port {cfg['port']} open at the other place"}
        where = f"private link, {open_at.get(cfg['side'], 'through Tailscale')}"
        log(req, u, "offsite copy changed", f"{cfg['path']}, {where}")
        return {"ok": True, "setup": None if cfg["linked"] else {"text": text, "lan": storage.own_address()}}

    def _paste(at: str, cfg: dict) -> str:
        return link.text(link.ask("show", name=link.name(at))["receiver"], cfg["path"])

    @app.post("/api/repos/{rid}/offsite/setup")
    def offsite_setup(rid: int, b: Only, req: Request, u=Admin, fresh: bool = False, n: int = Nth):
        """The text for the other NAS once more, or with new keys, which lock out whoever has the old ones."""
        prove(req, u, b.proof, "offsite keys")
        at = offsite.slot(rid, n)
        cfg = db.setting(f"offsite:{at}") or {}
        if cfg.get("kind") != "link" or not cfg.get("enabled"):
            raise EngineError("This repository has no private link")
        if fresh:
            return _link(at, cfg, cfg, req, u, fresh=True)
        log(req, u, "offsite keys shown", str(rid))
        return {"ok": True, "setup": {"text": _paste(at, cfg), "lan": storage.own_address()}}

    def _first_line(req: Request, u: dict) -> None:
        """Whoever turns this on without having chosen the main line means the one that is in use."""
        if not db.setting(MAIN):
            engine.line.learn("provider")
            log(req, u, "main internet line", f"{engine.line.name}, {engine.line.ip}")

    @app.get("/api/line")
    def internet_line(u=Admin, look: bool = False):
        """Looks only when somebody is choosing: it makes this server ask others for its address."""
        if look:
            engine.line.fresh()
        x = engine.line
        main, copies = x.main(), []
        for r in db.q("SELECT id,name FROM repos ORDER BY name"):
            for at in offsite.slots(db, r["id"]):
                c = db.setting(f"offsite:{at}") or {}
                if c.get("enabled"):
                    copies.append({"repo": r["id"], "n": offsite.number(at), "name": f"{r['name']}, copy on {offsite.machine(c)}",
                                   "line": c.get("line", "any"), "line_mbit": c.get("line_mbit", 10)})  # fmt: skip
        shown = {k: main.get(k, "") for k in ("by", "host", "second", "second_name", "lost")}
        return {**x.about(), **{f"set_{k}": v for k, v in shown.items()}, "chosen": bool(db.setting(MAIN)), "ip": x.ip, "asn": x.asn,
                "main_ip": main["ip"], "main_name": main["name"], "main_asn": main["asn"], "busy": x.every(True), "idle": x.every(False),
                "steady_for": main.get("steady", line.STEADY), "alert": bool(main.get("alert")), "token": bool(main.get("token")),
                "used": offsite.line_used(engine) is not None, "copies": copies}  # fmt: skip

    @app.put("/api/line")
    def set_line(b: LineIn, req: Request, u=Admin):
        prove(req, u, b.proof, "internet line")
        engine.line.configure(b.model_dump(), b.now_main)
        for c in b.copies:
            at = offsite.slot(c.repo, c.n)
            cfg = db.setting(f"offsite:{at}") or {}
            if cfg.get("enabled"):
                db.set_setting(f"offsite:{at}", {**cfg, "line": c.line, "line_mbit": c.line_mbit})
                offsite.forget(at)
        log(req, u, "internet line", f"recognized by {b.by}, main line {engine.line.about()['main']}")
        return engine.line.about()

    @app.get("/api/repos/{rid}/offsite")
    def offsite_status(rid: int, u=View, n: int = Nth):
        return offsite.status(engine, offsite.slot(rid, n))

    @app.get("/api/repos/{rid}/offsite/points")
    def offsite_points(rid: int, u=Restore, n: int = Nth):
        """What can be brought back: the restore points that are only on the other side."""
        return offsite.there(engine, offsite.slot(rid, n), every=False)

    @app.get("/api/repos/{rid}/offsite/there")
    def offsite_there(rid: int, u=View, n: int = Nth):
        """Everything that is on the other side, and whether it is here too."""
        return offsite.there(engine, offsite.slot(rid, n))

    @app.post("/api/repos/{rid}/offsite/bring")
    def offsite_bring(rid: int, b: Bring, req: Request, u=Restore, n: int = Nth):
        run = offsite.start(engine, offsite.slot(rid, n), u["name"], "bring", [p.model_dump() for p in b.points])
        log(req, u, "backups brought back", f"{len(b.points)} to repository {rid}")
        return {"run": run}

    @app.post("/api/offsite/my-address")
    def my_address(u=Admin):
        return {"address": link.my_address()}

    @app.post("/api/repos/{rid}/offsite/limit")
    def override_limit(rid: int, b: Override, req: Request, u=Run, n: int = Nth):
        """Let copies go at another speed until this one is finished, for some hours, or until the limit is wanted again."""
        at = offsite.slot(rid, n)
        cfg = db.setting(f"offsite:{at}") or {}
        if not cfg.get("enabled"):
            raise EngineError("The offsite copy is turned off")
        st = db.setting(f"offsite_state:{at}") or {}
        run = engine.active.get(st.get("run"))
        if b.ignore == "always" and "admin" not in ROLES[u["role"]]:
            raise HTTPException(403, "Only an administrator can override the limit for good. You can do it for some hours.")
        until = {"run": offsite.ONCE, "hours": time.time() + b.hours * 3600, "always": offsite.ALWAYS}.get(b.ignore, 0)
        cfg.update(free=until, free_mbit=b.mbit, free_past=b.past, free_line=b.line)
        db.set_setting(f"offsite:{at}", cfg)
        offsite.forget(at)
        speed = f"at most {b.mbit} Mbit/s" if b.mbit else "full speed"
        words = {"no": "The speed limit counts again", "run": f"Speed limit overridden until this copy is finished: {speed}",
                 "hours": f"Speed limit overridden for {b.hours} hours: {speed}",
                 "always": f"Speed limit overridden from now on: {speed}"}[b.ignore]  # fmt: skip
        if run:
            with run._m:
                run.stats.update(offsite.rules({**cfg, "second": engine.line.second()}, time.time()))
            run.log(f"{words}, chosen by {u['name']}")
        elif (b.past or b.line) and until and st.get("waiting"):
            db.set_setting(f"offsite_next:{at}", time.time())  # what the hours cut off goes on now
        log(req, u, "offsite speed limit", f"repository {rid}: {words}")
        return {"ok": True}

    @app.post("/api/repos/{rid}/offsite/{what}")
    def run_offsite(rid: int, what: Literal["copy", "check", "speed"], req: Request, u=Run, n: int = Nth):
        run = offsite.start(engine, offsite.slot(rid, n), u["name"], what)
        log(req, u, f"offsite {what} started", str(rid))
        return {"run": run}

    # ------------------------------------------------------------------ guest credentials

    @app.get("/api/creds")
    def creds(u=View):
        return db.q("SELECT id,name,user FROM creds ORDER BY name")

    @app.post("/api/creds")
    def add_cred(b: CredIn, req: Request, u=Admin):
        if db.one("SELECT 1 FROM creds WHERE name=?", b.name):
            raise EngineError("That name is taken")
        cid = db.x("INSERT INTO creds(name,user,password) VALUES(?,?,?)", b.name, b.user, b"")
        db.x("UPDATE creds SET password=? WHERE id=?", db.seal(b.password, f"cred:{cid}"), cid)
        log(req, u, "guest credential added", b.name)
        return {"id": cid}

    @app.delete("/api/creds/{cid}")
    def del_cred(cid: int, req: Request, u=Admin):
        if any((json.loads(j["spec"]).get("guest") or {}).get("creds") == cid for j in db.q("SELECT spec FROM jobs")):
            raise EngineError("A job still uses this credential")
        db.x("DELETE FROM creds WHERE id=?", cid)
        log(req, u, "guest credential removed", str(cid))
        return {"ok": True}

    # ------------------------------------------------------------------ jobs and runs

    @app.get("/api/jobs")
    def jobs(u=View):
        out = []
        for j in db.q("SELECT * FROM jobs ORDER BY name"):
            last = db.one("SELECT id,status,started,ended,error FROM runs WHERE job=? ORDER BY id DESC LIMIT 1", j["id"])
            out.append({"id": j["id"], "name": j["name"], "enabled": bool(j["enabled"]), "next_run": j["next_run"],
                        "last": last, **json.loads(j["spec"])})  # fmt: skip
        return out

    @app.get("/api/goals")
    def goal_settings(u=View):
        return goals.load(db)

    @app.get("/api/goals/status")
    def goal_status(u=View):
        return goals.status(engine)

    @app.put("/api/goals")
    def save_goals(b: GoalsIn, req: Request, u=Admin):
        prove(req, u, b.proof, "goals")
        db.set_setting("goals", b.model_dump(exclude={"proof": True, "retention": {"follow"}}))
        try:
            db.set_setting("goals_told", sorted(goals.behind(engine)))  # the page shows these; an alert is for what changes
        except Exception as e:  # noqa: BLE001 - vCenter may be away, and the goals are saved all the same
            print(f"Recovery goals were not checked yet: {msg(e)}", flush=True)
        log(req, u, "goals changed", f"RPO {goals.words(b.rpo_hours)}, RTO {b.rto_minutes} min, "
            f"kept {b.retention.days} days here and {b.remote_days} remotely")
        return goals.load(db)

    @app.post("/api/goals/apply")
    def fit_jobs(b: FitJobs, req: Request, u=Admin):
        changed = goals.apply(engine, b.jobs, b.parts)
        log(req, u, "jobs fitted to the goals", f"{', '.join(changed) or 'none'}: {', '.join(b.parts)}")
        return {"changed": changed}

    def _save_job(b: JobIn, jid: int | None) -> int:
        if b.select == "list" and not b.vms:
            raise HTTPException(400, "Choose at least one VM")
        if b.select == "tag" and not b.tag:
            raise HTTPException(400, "Choose a tag")
        if b.type == "files" and not b.paths:
            raise HTTPException(400, "Enter at least one folder or file to back up")
        if b.copy_repo == b.repo:
            raise HTTPException(400, "The second copy needs a different repository")
        for table, i in (("vcenters", b.vcenter), ("repos", b.repo), ("repos", b.copy_repo), ("creds", b.guest.creds)):
            if i and not db.one(f"SELECT 1 FROM {table} WHERE id=?", i):  # noqa: S608 # nosec B608 - fixed names
                raise HTTPException(400, "Something this job refers to no longer exists")
        spec = b.model_dump(exclude={"name", "enabled"})
        nxt = next_run(spec["schedule"], time.time()) if b.enabled else None
        if db.one("SELECT 1 FROM jobs WHERE name=? AND id<>?", b.name, jid or 0):
            raise HTTPException(409, "Another job has that name")
        if jid:
            db.x("UPDATE jobs SET name=?,enabled=?,spec=?,next_run=? WHERE id=?", b.name, int(b.enabled), json.dumps(spec), nxt, jid)
            return jid
        return db.x("INSERT INTO jobs(name,enabled,spec,next_run) VALUES(?,?,?,?)", b.name, int(b.enabled), json.dumps(spec), nxt)

    @app.post("/api/jobs")
    def add_job(b: JobIn, req: Request, u=Admin):
        jid = _save_job(b, None)
        log(req, u, "job added", b.name)
        return {"id": jid}

    @app.put("/api/jobs/{jid}")
    def edit_job(jid: int, b: JobIn, req: Request, u=Admin):
        _save_job(b, jid)
        log(req, u, "job changed", b.name)
        return {"id": jid}

    @app.post("/api/jobs/{jid}/delete")
    def del_job(jid: int, b: Only, req: Request, u=Admin):
        prove(req, u, b.proof, "delete job")
        j = db.one("SELECT name FROM jobs WHERE id=?", jid)
        return guarded(req, u, "delete job", j["name"] if j else str(jid), {"id": jid})

    @app.post("/api/jobs/{jid}/run")
    def run_job(jid: int, req: Request, u=Run, vm: Annotated[str | None, Field(max_length=64)] = None):
        rid = engine.run_job(jid, u["name"], vm)
        log(req, u, "job started", f"{jid} {vm or ''}".strip())
        return {"run": rid}

    def live_stats(r: dict) -> dict:
        run = engine.active.get(r["id"])
        if not run:
            return json.loads(r["stats"])
        with run._m:
            s = json.loads(json.dumps(run.stats))  # it changes while it is read
        return {**s, **run.pace(), "percent": run.percent(), "elapsed": round(time.time() - r["started"])}

    @app.get("/api/runs")
    def runs(u=View, limit: int = 100, job: int | None = None, since: float = 0, until: float = 1e12):
        rows = db.q("SELECT * FROM runs WHERE (? IS NULL OR job=?) AND started>=? AND started<? ORDER BY id DESC LIMIT ?",
                    job, job, since, until, max(1, min(5000, limit)))  # fmt: skip
        names = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM repos")}
        where = {j["id"]: names.get(json.loads(j["spec"]).get("repo"), "") for j in db.q("SELECT id,spec FROM jobs")}
        out = []
        for r in rows:
            s = json.loads(r["stats"])
            if r["id"] in engine.active:
                s = live_stats(r)
            out.append({**r, "stats": s, "repo": s.get("repo") or where.get(r["job"], "")})
        return out

    @app.get("/api/runs/{rid}")
    def run(rid: int, u=View, after: int = 0):
        """One run. With ``after``, only the lines of its log that are newer than that one."""
        r = db.one("SELECT * FROM runs WHERE id=?", rid)
        if not r:
            raise HTTPException(404, "Run not found")
        if rid in engine.active:
            r["stats"] = json.dumps(live_stats(r))
        r["stats"] = json.loads(r["stats"])
        lines = db.q("SELECT rowid AS n,ts,level,msg FROM runlog WHERE run=? AND rowid>? ORDER BY rowid DESC LIMIT 5000", rid, after)
        r["log"] = lines[::-1]
        r["download"] = r["kind"] == "files" and r["user"] == u["name"] and (engine.spool / f"{rid}.zip").exists()
        return r

    @app.get("/api/runs/{rid}/log")
    def run_log(rid: int, u=View):
        """The whole log as a text file, to keep or to send to somebody."""
        r = db.one("SELECT * FROM runs WHERE id=?", rid)
        if not r:
            raise HTTPException(404, "Run not found")
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", r["title"]).strip("-")[:60] or "run"
        at = time.strftime("%Y-%m-%d-%H%M", time.localtime(r["started"]))
        return Response(report.log_text(engine, r), media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}-{at}.log"'})  # fmt: skip

    @app.post("/api/runs/{rid}/cancel")
    def cancel(rid: int, req: Request, u=Run):
        if run := engine.active.get(rid):
            if run.stats.get("no_cancel"):
                raise EngineError("This takes only a moment, or runs inside a VM, so it cannot be stopped halfway")
            run.stop(u["name"])
            log(req, u, "run cancelled", str(rid))
        return {"ok": True}

    @app.post("/api/runs/{rid}/pause")
    def pause(rid: int, req: Request, u=Run):
        run = engine.active.get(rid)
        if not run or not run.stats.get("can_pause"):
            raise EngineError("Only work that is running, and that this server does by itself, can be paused")
        run.pause(u["name"])
        log(req, u, "run paused", str(rid))
        return {"until": run.until}

    @app.post("/api/runs/{rid}/resume")
    def resume(rid: int, req: Request, u=Run):
        if run := engine.active.get(rid):
            run.resume(f"Continued by {u['name']}")
            log(req, u, "run continued", str(rid))
        return {"ok": True}

    @app.get("/api/runs/{rid}/download")
    def download(rid: int, req: Request, u=Restore):
        r = db.one("SELECT * FROM runs WHERE id=? AND kind='files' AND user=? AND status='success'", rid, u["name"])
        f = engine.spool / f"{rid}.zip"
        if not r or not f.exists():
            raise HTTPException(404, "That download has expired")
        log(req, u, "files downloaded", r["title"])
        return FileResponse(f, filename=f"restored-files-{rid}.zip", media_type="application/zip")

    # ------------------------------------------------------------------ restore points

    keeping = threading.Lock()

    @app.get("/api/points")
    def points(u=View):
        out, kept, leaving = [], db.setting("kept", {}), db.setting("leaving", {})
        for r in db.q("SELECT id,name FROM repos"):
            try:
                out += [{**p, "repo_name": r["name"], "leaving": p["created"] <= leaving.get(p["vm_key"], {}).get("ts", -1),
                         "kept": kept.get(f"{r['id']}/{p['vm_key']}/{p['id']}")}
                        for p in engine.points(r["id"])]  # fmt: skip
            except (EngineError, RepositoryError, OSError):
                continue
        return sorted(out, key=lambda p: -p["created"])

    @app.post("/api/points/verify")
    def verify_point(b: PointRef, req: Request, u=Run):
        return {"run": engine.verify(b.repo, b.vm_key, b.point, u["name"])}

    @app.post("/api/points/keep")
    def keep_point(b: KeepPoint, req: Request, u=Run):
        p = engine.repo(b.repo).load_point(b.vm_key, b.point)
        with keeping:
            kept, k = db.setting("kept", {}), f"{b.repo}/{b.vm_key}/{b.point}"
            kept.pop(k, None)
            if b.keep:
                kept[k] = b.note
            db.set_setting("kept", kept)
        log(req, u, "restore point kept" if b.keep else "restore point may expire", f"{p['vm_name']} {b.point}")
        return {"ok": True}

    @app.post("/api/points/delete")
    def delete_point(b: DeletePoint, req: Request, u=Admin):
        prove(req, u, b.proof, f"delete {b.point}")
        p = engine.repo(b.repo).load_point(b.vm_key, b.point)
        if p.get("immutable_until", 0) > time.time():
            raise EngineError("This restore point is locked until its immutability period ends")
        if f"{b.repo}/{b.vm_key}/{b.point}" in db.setting("kept", {}):
            raise EngineError("This restore point is marked to be kept. Let it expire first, then delete it.")
        return guarded(req, u, "delete restore point", f"{p['vm_name']} {b.point}", b.model_dump(exclude={"proof"}))

    @app.post("/api/points/delete-vm")
    def delete_vm(b: ForgetVM, req: Request, u=Admin):
        """All backups of one VM, in every repository. What is locked goes when its lock ends."""
        name = next((p["vm_name"] for p in points(u) if p["vm_key"] == b.vm_key and p["kind"] != "damaged"), b.vm_key)
        prove(req, u, b.proof, f"delete all backups of {name}")
        return guarded(req, u, "delete all backups of a VM", name, {"vm_key": b.vm_key, "name": name, "by": u["name"]})

    @app.post("/api/points/keep-vm")
    def keep_vm(b: KeepVM, req: Request, u=Admin):
        engine.keep_vm(b.vm_key)
        log(req, u, "backups of a VM are kept after all", b.vm_key)
        return {"ok": True}

    @app.post("/api/points/origin")
    def origin(b: PointRef, u=Restore, vcenter: int | None = None):
        return engine.origin(b.repo, b.vm_key, b.point, vcenter)

    @app.post("/api/restore/vm")
    def restore_vm(b: RestoreVM, req: Request, u=Restore):
        t = b.model_dump(exclude={"repo", "vm_key", "point", "vcenter"})
        rid = engine.restore_vm(b.repo, b.vm_key, b.point, b.vcenter, t, u["name"])
        log(req, u, "VM restore", f"{b.point} as {b.name}")
        return {"run": rid}

    @app.post("/api/restore/in-place")
    def in_place(b: RestoreInPlace, req: Request, u=Restore):
        prove(req, u, b.proof, f"restore {b.vm_key} in place")
        rid = engine.restore_in_place(b.repo, b.vm_key, b.point, b.vcenter, b.power_on, u["name"], b.host, b.datastore, b.new_tpm,
                                      b.disconnect_nics)  # fmt: skip
        log(req, u, "VM restore in place", f"{b.vm_key} to {b.point}")
        return {"run": rid}

    @app.post("/api/restore/disk")
    def disk(b: RestoreDisk, req: Request, u=Restore):
        rid = engine.restore_disk(b.repo, b.vm_key, b.point, b.disk, b.vcenter, b.vm, u["name"])
        log(req, u, "disk restore", f"{b.point} disk {b.disk} to {b.vm}")
        return {"run": rid}

    # ------------------------------------------------------------------ instant recovery and replicas

    @app.get("/api/instant")
    def instants(u=View):
        return [{k: v for k, v in s.items() if k[0] != "_"} for s in instant.live.values()]

    @app.post("/api/instant")
    def start_instant(b: InstantIn, req: Request, u=Restore):
        if any(v.name == b.name for v in engine.vcenter(b.vcenter).list_vms()):
            raise EngineError("A VM with that name already exists")
        t = {**b.model_dump(exclude={"repo", "vm_key", "point", "vcenter"}), "user": u["name"]}
        log(req, u, "instant recovery", f"{b.point} as {b.name}")
        return {"run": engine.start("restore", f"Start {b.name} from backup", u["name"],
                                    lambda r: instant.begin(engine, r, b.repo, b.vm_key, b.point, b.vcenter, t) and None,
                                    stop="no")}  # fmt: skip

    def _live(name: str) -> dict:
        if name not in instant.live:
            raise HTTPException(404, "That VM is no longer running from backup")
        return instant.live[name]

    @app.post("/api/instant/{name}/finalize")
    def finalize(name: str, req: Request, u=Restore, datastore: str = Body(embed=True), thin: bool = Body(True, embed=True)):
        s = _live(name)
        log(req, u, "instant recovery moved to storage", s["vm_name"])
        s["thin"] = thin
        return {"run": instant.move(engine, name, datastore, u["name"])}

    @app.post("/api/instant/{name}/discard")
    def discard(name: str, b: Only, req: Request, u=Restore):
        prove(req, u, b.proof, "discard instant VM")
        s = _live(name)
        if s["state"] == "moving":
            raise EngineError("It is being moved to storage. Cancel that first, under Activity.")
        log(req, u, "instant recovery discarded", s["vm_name"])
        return {"run": engine.start("restore", f"Discard {s['vm_name']}", u["name"], lambda r: instant.end(engine, name), stop="no")}

    @app.get("/api/replicas")
    def replicas(u=View):
        return instant.replicas(engine)

    @app.post("/api/replicas/failover")
    def failover(b: Only, req: Request, key: str, u=Restore, connect: bool = False):
        prove(req, u, b.proof, "replica failover")
        if not key.startswith("replica:"):
            raise HTTPException(404, "Replica not found")
        log(req, u, "replica started", key)
        return {"run": engine.start("restore", "Start replica", u["name"], lambda r: instant.failover(engine, r, key, connect), stop="no")}

    # ------------------------------------------------------------------ files

    @app.post("/api/browse")
    def browse(b: PointRef, req: Request, u=Restore):
        log(req, u, "restore point opened", b.point)
        return {"id": engine.browse(b.repo, b.vm_key, b.point, u["name"])}

    @app.get("/api/browse/{sid}")
    def browse_state(sid: str, u=Restore):
        b = engine.browser(sid, u["name"])
        fs = b["fs"]
        return {"state": b["state"], "error": b["error"], "vm": b["vm"], "point": b["point"],
                "seconds": round(time.monotonic() - b["at"]), "slow": not guestfs.fast(), "usual": b["usual"],
                "os": fs.os if fs else "", "volumes": fs.volumes if fs else []}  # fmt: skip

    def _fs(sid: str, u: dict):
        fs = engine.browser(sid, u["name"])["fs"]
        if not fs:
            raise EngineError("The restore point is still opening")
        return fs

    @app.get("/api/browse/{sid}/ls")
    def ls(sid: str, volume: str, path: str = "/", u=Restore):
        return _fs(sid, u).ls(volume, path)[:20000]

    @app.get("/api/browse/{sid}/file")
    def one_file(sid: str, volume: str, path: str, req: Request, u=Restore):
        fs = _fs(sid, u)
        tmp = engine.spool / f"part-{secrets.token_hex(8)}"
        try:
            fs.download(volume, path, tmp)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        log(req, u, "file downloaded", path)
        return FileResponse(tmp, filename=path.rsplit("/", 1)[-1], media_type="application/octet-stream",
                            background=BackgroundTask(lambda: tmp.unlink(missing_ok=True)))  # fmt: skip

    def _part(sid: str, u: dict, volume: str, path: str, limit: int, tail: bool) -> tuple[bytes, int]:
        tmp = engine.spool / f"part-{secrets.token_hex(8)}"
        try:
            size = _fs(sid, u).part(volume, path, tmp, limit, tail)
            return tmp.read_bytes(), size
        finally:
            tmp.unlink(missing_ok=True)

    @app.get("/api/browse/{sid}/view")
    def view_file(sid: str, volume: str, path: str, req: Request, tail: bool = False, u=Restore):
        data, size = _part(sid, u, volume, path, viewer.TEXT_LIMIT, tail)
        log(req, u, "file viewed", path)
        return viewer.describe(data, size, tail)

    @app.get("/api/browse/{sid}/image")
    def view_image(sid: str, volume: str, path: str, u=Restore):
        data, size = _part(sid, u, volume, path, viewer.IMAGE_LIMIT, False)
        if size > viewer.IMAGE_LIMIT or not (kind := viewer.image_type(data[:16])):
            raise EngineError("This picture cannot be shown here. Download it instead.")
        return Response(data, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.post("/api/browse/{sid}/archive")
    def archive(sid: str, b: Files, req: Request, u=Restore):
        _fs(sid, u)
        log(req, u, "files prepared for download", ", ".join(b.paths[:20]))
        return {"run": engine.archive(sid, b.volume, b.paths, u["name"])}

    @app.post("/api/browse/{sid}/to-guest")
    def to_guest(sid: str, b: ToGuest, req: Request, u=Restore):
        _fs(sid, u)
        log(req, u, "files restored into guest", f"{b.vm_name or b.vm} {b.dest}: {', '.join(b.paths[:20])}")
        return {"run": engine.files_to_guest(sid, b.volume, b.paths, b.model_dump(), u["name"])}

    @app.post("/api/browse/{sid}/app/{kind}")
    def app_restore(sid: str, kind: Literal["sql", "exchange"], b: AppIn, req: Request, u=Restore):
        _fs(sid, u)
        rid = apps.restore(engine, kind, sid, b.volume, b.paths, b.model_dump(), u["name"])
        log(req, u, f"{kind} restore", b.database or b.mailbox)
        return {"run": rid}

    @app.delete("/api/browse/{sid}")
    def close_browse(sid: str, u=Restore):
        engine.browser(sid, u["name"])
        engine.leave_browser(sid)
        return {"ok": True}

    # ------------------------------------------------------------------ settings, audit, health

    @app.get("/api/settings")
    def settings(u=Admin):
        s, speed = db.setting("syslog", {}), db.setting("speed", {})
        return {"require_mfa": db.setting("require_mfa", False), "four_eyes": db.setting("four_eyes", False),
                "maintenance_hour": db.setting("maintenance_hour", 12), "exclusions": db.setting("exclusions", []),
                "nfs_address": db.setting("nfs_address", ""), "nas_wait": db.setting("nas_wait", 120),
                "report": db.setting("report", "off"),
                "report_hour": db.setting("report_hour", 8), **{f"speed_{k}": speed.get(k, 0) for k in ("mb", "from", "to")},
                "site": db.setting("site", socket.gethostname().split(".")[0][:40]),
                "monitor": report.monitor_token(engine), "syslog_host": s.get("host", ""),
                "syslog_port": s.get("port", 514), "syslog_proto": s.get("proto", "udp"),
                "old_port": bool(db.setting("old_port")) if ports.OLD in engine.ports[1:] else None}  # fmt: skip

    def _site(name: str | None) -> None:
        if name is not None:
            db.set_setting("site", name.strip())

    @app.put("/api/settings")
    def save_settings(b: SettingsIn, req: Request, u=Admin):
        prove(req, u, b.proof, "settings")
        if b.four_eyes and db.one("SELECT COUNT(*) n FROM users WHERE role='admin' AND disabled=0")["n"] < 2:
            raise EngineError("Approvals need at least two administrators")
        db.set_setting("syslog", {"host": b.syslog_host, "port": b.syslog_port, "proto": b.syslog_proto})
        db.set_setting("speed", {"mb": b.speed_mb, "from": b.speed_from, "to": b.speed_to})
        for k in ("require_mfa", "maintenance_hour", "exclusions", "nfs_address", "nas_wait", "report", "report_hour"):
            db.set_setting(k, getattr(b, k))
        if b.old_port is not None:
            db.set_setting("old_port", b.old_port)
        _site(b.site)
        log(req, u, "settings changed", f"require_mfa={b.require_mfa} four_eyes={b.four_eyes}")
        if db.setting("four_eyes", False) and not b.four_eyes:
            return guarded(req, u, "turn off approvals", "Second-person approval", {})
        db.set_setting("four_eyes", b.four_eyes)
        return {"ok": True}

    @app.get("/api/clock")
    def server_time(u=View):
        return {**clock.status(db), "kept": clock.kept(), "zones": clock.zones()}

    @app.put("/api/clock")
    def set_zone(b: ZoneIn, req: Request, u=Admin):
        prove(req, u, b.proof, "server time")
        if b.zone and b.zone not in clock.zones():
            raise HTTPException(400, "This server does not know that time zone")
        clock.choose(db, b.zone)
        log(req, u, "server time changed", b.zone or f"as the machine, {clock.machine()}")
        return clock.status(db)

    @app.post("/api/clock/keep")
    def keep_clock(req: Request, u=Admin):
        """Let the machine set its clock from the internet, or from the time server that its network names."""
        storage.ask("clock")
        clock.look_again()
        log(req, u, "automatic clock turned on")
        return {"ok": True}

    @app.get("/api/alerts")
    def alert_list(req: Request, u=Admin):
        alerts.seen_at(db, req.headers.get("host", ""))
        return alerts.public(db)

    def test_message() -> dict:
        rows, mail = [], {}
        title, text = report.summary(engine, 1, rows, mail)
        mail["verdict"] = f"This is a test, and this is how things are now. {mail['verdict']}"
        lines = ["This is a test from your backup server. This is how things are now:", "", *text.split("\n")]
        return alerts.message(f"Test: {title}", "test", lines, key="vmbackup test", tone=report.tone(title), rows=rows, mail=mail)

    @app.post("/api/alerts/try")
    def alert_try(b: AlertDraft, req: Request, u=Admin):
        """Test what is in the form, before it is saved."""
        c = alerts.draft(db, b.model_dump(), b.id)
        log(req, u, "alert test", f"{c['name']} ({c['kind']})")
        alerts.seen_at(db, req.headers.get("host", ""), sure=True)
        alerts.deliver(c, c["all"], {**test_message(), "link": alerts.address(db)}, 1)
        return {"ok": True}

    @app.post("/api/alerts/test")
    def alert_test(req: Request, u=Admin, id: str = ""):
        done = alerts.send(db, test_message(), only=id or None)
        if not done:
            raise EngineError("Add an alert first")
        log(req, u, "alert test", ", ".join(r["name"] for r in done))
        return done

    @app.post("/api/alerts/telegram-chats")
    def telegram_chats(b: TelegramIn, u=Admin):
        token = b.token.strip()
        if not token and b.id and (c := next((x for x in alerts.load(db) if x["id"] == b.id and x["kind"] == "telegram"), None)):
            token = alerts._open(db, c)["token"]
        if not token:
            raise EngineError("Enter the bot's token first")
        try:
            return alerts.telegram_chats(token)
        except alerts.AlertError as e:
            raise EngineError(str(e).replace(token, "(hidden)")) from None

    @app.post("/api/alerts")
    def alert_add(b: AlertIn, req: Request, u=Admin):
        prove(req, u, b.proof, "alerts")
        cid = alerts.save(db, b.model_dump(exclude={"proof", "id"}))
        alerts.seen_at(db, req.headers.get("host", ""), sure=True)
        log(req, u, "alert added", f"{b.name} ({b.kind})")
        return {"id": cid}

    @app.put("/api/alerts/{cid}")
    def alert_change(cid: str, b: AlertIn, req: Request, u=Admin):
        prove(req, u, b.proof, "alerts")
        alerts.save(db, b.model_dump(exclude={"proof", "id"}), cid)
        log(req, u, "alert changed", f"{b.name} enabled={b.enabled} level={b.level}")
        return {"id": cid}

    @app.post("/api/alerts/{cid}/delete")
    def alert_delete(cid: str, b: ProofOnly, req: Request, u=Admin):
        prove(req, u, b.proof, "alerts")
        log(req, u, "alert removed", alerts.remove(db, cid))
        return {"ok": True}

    @app.post("/api/settings/monitor")
    def new_monitor(req: Request, u=Admin):
        log(req, u, "monitor address", "created")
        return {"token": report.monitor_token(engine, new=True)}

    # ------------------------------------------------------------------ programs that switch a NAS off at night

    @app.get("/api/nas-power")
    def helpers(u=Admin):
        holds = db.setting(naspower.HOLDS, {})
        return {"places": naspower.places(db), "pin": engine.pin, "helpers": [
            {**{k: h.get(k) for k in ("id", "name", "places", "made", "seen")}, "off": holds.get(str(h["id"]), 0) > time.time()}
            for h in db.setting(naspower.HELPERS, [])]}  # fmt: skip

    @app.post("/api/nas-power")
    def add_helper(b: HelperIn, req: Request, u=Admin):
        prove(req, u, b.proof, "NAS shutdown")
        if not set(b.places) <= {p["id"] for p in naspower.places(db)}:
            raise HTTPException(400, "Choose the NAS from the list")
        hid, key = naspower.add(db, b.name, b.places)
        log(req, u, "NAS shutdown connected", f"{b.name}: {', '.join(b.places)}")
        return {"id": hid, "key": key, "pin": engine.pin}

    @app.post("/api/nas-power/{hid}/on")
    def helper_on(hid: int, req: Request, u=Run):
        """For a person, if the program did not say that the NAS is back."""
        if naspower.back(db, hid):
            log(req, u, "NAS is back", str(hid))
        return {"ok": True}

    @app.post("/api/nas-power/{hid}/delete")
    def del_helper(hid: int, b: Only, req: Request, u=Admin):
        prove(req, u, b.proof, "NAS shutdown")
        naspower.remove(db, hid)
        log(req, u, "NAS shutdown disconnected", str(hid))
        return {"ok": True}

    def helper(req: Request) -> dict:
        auth._check_throttle(f"nas:{ip(req)}")
        h = naspower.identify(db, req.headers.get("authorization", "")[7:])
        if not h:
            auth._fail(f"nas:{ip(req)}")
            raise AuthError("This key is not known here")
        naspower.seen(db, h["id"])
        return h

    @app.get("/nas-power")
    def nas_in_use(h: dict = Depends(helper)):
        return {"busy": naspower.uses(engine, h), "off": naspower.is_off(db, *h["places"])}

    @app.post("/nas-power")
    def nas_says(b: NasSays, req: Request, h: dict = Depends(helper)):
        if b.nas == "off":
            naspower.off(db, h["id"])
            db.audit(h["name"], ip(req), "NAS switches off", "")
        elif naspower.back(db, h["id"]):
            db.audit(h["name"], ip(req), "NAS is back", "")
        return {"busy": naspower.uses(engine, h), "off": naspower.is_off(db, *h["places"])}

    @app.get("/health/{token}")
    def health(token: str, req: Request):
        """For an uptime monitor. It answers 200 when all is well and 503 when somebody should look."""
        want = report.monitor_token(engine)
        auth._check_throttle(f"health:{ip(req)}")
        if not want or not secrets.compare_digest(want.encode(), token.encode()):
            auth._fail(f"health:{ip(req)}")
            raise HTTPException(404)
        ok, body = report.monitor(engine)
        return JSONResponse(body, 200 if ok else 503)

    @app.get("/api/report")
    def make_report(req: Request, u=View, parts: Annotated[list[Literal[tuple(reports.PARTS)]], Query(min_length=1)] = ("overview",),
                    period: Literal["1", "7", "30", "90", "month", "dates"] = "7", since: str = "", until: str = "",
                    name: Annotated[str, Query(max_length=200)] = "", form: Literal["json", "html", "xlsx", "csv"] = "json"):  # fmt: skip
        """A report about the parts and the period that were asked for: to look at, or as a file."""
        if "audit" in parts and "admin" not in ROLES[u["role"]]:
            raise HTTPException(403, "Only administrators may read the audit log")
        r = reports.build(engine, list(parts), *reports.period(period, since, until), name, u["name"])
        if form == "json":
            return reports.shown(r, 2000)
        write, kind = reports.FILES[form]
        log(req, u, "report downloaded", f"{form}, {', '.join(parts)}, {reports.between(r)}")
        named = f'attachment; filename="backup-report-{time.strftime("%Y-%m-%d")}.{form}"'
        return Response(write(r), media_type=kind, headers={"Content-Disposition": named, "Cache-Control": "no-store"})

    @app.get("/api/audit")
    def audit(u=Admin, before: int = 1 << 60, limit: int = 200):
        rows = db.q("SELECT id,ts,user,ip,action,detail FROM audit WHERE id<? ORDER BY id DESC LIMIT ?", before, max(1, min(limit, 1000)))
        return {"entries": rows, "check": db.verify_audit()}

    @app.get("/api/checkup")
    def checkup(u=Admin):
        return watch.self_check(engine)

    # ------------------------------------------------------------------ updates

    @app.get("/api/update")
    def update_state(u=Admin):
        return {**update.state(), "busy": engine.busy()}

    @app.post("/api/update/check")
    def update_check(req: Request, u=Admin):
        log(req, u, "update check")
        update.ask("check")
        return {"ok": True}

    @app.post("/api/update/install")
    def update_install(b: UpdateIn, req: Request, u=Admin):
        prove(req, u, b.proof, f"update to {b.version}")
        if update.running():
            raise EngineError("An update is already running")
        if b.version != update.available():
            raise EngineError("That version is no longer the newest. Check again.")
        with engine._m:
            if busy := engine.busy():
                raise EngineError(f"Wait until this finishes, then update: {', '.join(busy[:3])}")
            update.hold()
        log(req, u, "update started", f"{__version__} to {b.version}")
        update.ask("install", b.version)
        return {"ok": True}

    @app.get("/api/app/windows")
    def windows_app(u=View):
        if not update.APP.exists():
            return {"version": "", "size": 0, "sha256": ""}
        return {"version": __version__, "size": update.APP.stat().st_size, "sha256": update.app_hash()}

    @app.get("/api/app/windows/file")
    def windows_app_file(u=View):
        if not update.APP.exists():
            raise HTTPException(404, "This server has no copy of the Windows app")
        return FileResponse(update.APP, filename="VMwareBackup.exe", media_type="application/octet-stream")

    # ------------------------------------------------------------------ guest agents: administration

    @app.get("/api/agents")
    def agents(u=View):
        return [{**{k: a[k] for k in ("id", "name", "repo", "next_run", "seen")}, "info": json.loads(a["info"]),
                 **json.loads(a["spec"])} for a in db.q("SELECT * FROM agents ORDER BY name")]  # fmt: skip

    @app.post("/api/agents")
    def add_agent(b: AgentIn, req: Request, u=Admin):
        if db.one("SELECT 1 FROM agents WHERE name=?", b.name) or not db.one("SELECT 1 FROM repos WHERE id=?", b.repo):
            raise EngineError("That name is taken, or the repository does not exist")
        aid, token = engine.agents.create(b.name, b.repo, b.model_dump(exclude={"name", "repo"}))
        log(req, u, "agent added", b.name)
        return {"id": aid, "token": token, "fingerprint": fingerprint}

    @app.put("/api/agents/{aid}")
    def edit_agent(aid: int, b: AgentIn, req: Request, u=Admin):
        spec = b.model_dump(exclude={"name", "repo"})
        db.x("UPDATE agents SET name=?,repo=?,spec=?,next_run=? WHERE id=?", b.name, b.repo, json.dumps(spec),
             next_run(spec["schedule"], time.time()), aid)  # fmt: skip
        log(req, u, "agent changed", b.name)
        return {"ok": True}

    @app.post("/api/agents/{aid}/run")
    def run_agent(aid: int, req: Request, u=Run):
        db.x("UPDATE agents SET pending=1 WHERE id=?", aid)
        log(req, u, "agent backup requested", str(aid))
        return {"ok": True}

    @app.post("/api/agents/{aid}/delete")
    def del_agent(aid: int, b: Only, req: Request, u=Admin):
        prove(req, u, b.proof, "delete agent")
        db.x("DELETE FROM agents WHERE id=?", aid)
        log(req, u, "agent removed", str(aid))
        return {"ok": True}

    # ------------------------------------------------------------------ guest agents: protocol

    def agent(req: Request) -> dict:
        auth._check_throttle(f"agent:{ip(req)}")
        try:
            return engine.agents.identify(req.headers.get("authorization", "")[7:])
        except AgentError as e:
            auth._fail(f"agent:{ip(req)}")
            raise AuthError(str(e)) from e

    @app.post("/agent/v1/poll")
    def a_poll(info: dict = Body(), a: dict = Depends(agent), hello: int = 0):
        if hello:
            db.x("UPDATE agents SET seen=?, info=? WHERE id=?", time.time(), json.dumps(info)[:20000], a["id"])
            return {}
        return engine.agents.poll(a, info)

    @app.post("/agent/v1/begin")
    def a_begin(info: dict = Body(), a: dict = Depends(agent)):
        return engine.agents.begin(a, info)

    @app.get("/agent/v1/runs/{rid}/volumes/{vol}/sums")
    def a_sums(rid: int, vol: int, a: dict = Depends(agent)):
        return Response(engine.agents.sums(a, rid, vol), media_type="application/octet-stream")

    @app.put("/agent/v1/runs/{rid}/volumes/{vol}/sums")
    def a_seal(rid: int, vol: int, body: bytes = Body(media_type="application/octet-stream"), a: dict = Depends(agent)):
        engine.agents.seal(a, rid, vol, body)
        return {}

    @app.put("/agent/v1/runs/{rid}/volumes/{vol}/blocks/{n}")
    def a_put(rid: int, vol: int, n: int, body: bytes = Body(media_type="application/octet-stream"), a: dict = Depends(agent)):
        engine.agents.put(a, rid, vol, n, body)
        return {}

    @app.post("/agent/v1/runs/{rid}/finish")
    def a_finish(rid: int, b: dict = Body(), a: dict = Depends(agent)):
        engine.agents.finish(a, rid, str(b.get("error", ""))[:1000], str(b.get("consistency", "")))
        return {}

    @app.get("/agent/v1/points")
    def a_points(a: dict = Depends(agent)):
        return engine.agents.points(a)

    @app.get("/agent/v1/points/{pid}/volumes/{vol}/blocks/{n}")
    def a_block(pid: str, vol: int, n: int, a: dict = Depends(agent)):
        return Response(engine.agents.block(a, pid, vol, n), media_type="application/octet-stream")

    # ------------------------------------------------------------------ console

    @app.exception_handler(HTTPException)
    async def http_error(_req, e: HTTPException):
        return JSONResponse({"error": e.detail}, e.status_code)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
