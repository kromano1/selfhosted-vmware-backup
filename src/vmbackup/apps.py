"""Restore SQL Server databases and tables, and Exchange mailboxes, through VMware Tools."""

from __future__ import annotations

import json
import re
import secrets
import time
from pathlib import Path

from .guestfs import clean_path

SCRIPTS = Path(__file__).with_name("guest")
NAME = re.compile(r"^[^\x00-\x1f\[\]'\";]{1,120}$")
WIN_DIR = re.compile(r"^[A-Za-z]:\\[^<>:\"/|?*\x00-\x1f%$`]{1,180}$")


class AppError(Exception):
    pass


def restore(engine, kind: str, sid: str, volume: str, paths: list[str], t: dict, user: str) -> int:
    if kind not in ("sql", "exchange"):
        raise AppError("Unknown application")
    b = engine.browser(sid, user)
    creds = engine._creds(t["creds"])
    folder = t["folder"].rstrip("\\")
    if not WIN_DIR.match(folder) or ".." in folder:
        raise AppError("Enter a full Windows folder, such as D:\\Restore")
    params = {"folder": folder}
    fields = ("instance", "database", "target_database") if kind == "sql" else ("mailbox", "target")
    for f in fields:
        v = t.get(f) or ""
        if v and not NAME.match(v):
            raise AppError(f"{f} contains characters that are not allowed")
        params[f] = v
    if kind == "sql":
        params["instance"] = params["instance"] or "localhost"
        params["tables"] = [x.strip() for x in t.get("tables") or [] if x.strip()]
        params["drop_after"] = bool(t.get("drop_after"))
        if not params["database"] or (params["tables"] and not params["target_database"]):
            raise AppError("Enter a database name" if not params["database"] else "Choose where the tables should go")
        if any(not NAME.match(x) or x.count(".") != 1 for x in params["tables"]):
            raise AppError("Write tables as schema.table, such as dbo.Orders")
    else:
        params["mail_folders"] = [x for x in t.get("mail_folders") or [] if x.strip()]
        if not params["mailbox"] or not params["target"]:
            raise AppError("Enter the mailbox to read and the mailbox to copy into")

    def work(run) -> None:
        b["run"] = run.id
        vc = engine.vcenter(t["vcenter"])
        vm = vc.vm(t["vm"])
        if not (vm.config.guestId or "").lower().startswith("win"):
            raise AppError("Choose a Windows VM")
        fs, tmp = b["fs"], engine.spool / f"part-{run.id}"
        job = f"C:\\Windows\\Temp\\vmbackup-{secrets.token_hex(8)}"
        names: list[str] = []
        try:
            vc.guest_mkdir(vm, creds, folder)
            for p in paths:
                for e in fs.walk(volume, p) or ():
                    run.check()
                    if e["k"] != "f":
                        continue
                    name = clean_path(e["p"]).rsplit("/", 1)[1]
                    if name.lower() in (n.lower() for n in names):
                        raise AppError(f"Two files are both called {name}. Choose them from one folder.")
                    fs.download(volume, e["p"], tmp)
                    vc.guest_upload(vm, creds, tmp, f"{folder}\\{name}", False)
                    names.append(name)
                    run.bump(done=e["s"])
            if not names:
                raise AppError("No files were chosen")
            run.log(f"Copied {len(names)} files into the guest")
            vc.guest_mkdir(vm, creds, job)
            tmp.write_text(json.dumps({**params, "files": names}))
            vc.guest_upload(vm, creds, tmp, f"{job}\\job.json", True)
            vc.guest_upload(vm, creds, SCRIPTS / f"{kind}-restore.ps1", f"{job}\\restore.ps1", True)
            ps = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            args = f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{job}\\restore.ps1" -Job "{job}\\job.json"'
            run.stats.update(can_pause=False, no_cancel=True)
            run.phase(f"{'SQL Server' if kind == 'sql' else 'Exchange'} is restoring inside the VM. That cannot be stopped from here.")
            code = vc.guest_run(vm, creds, ps, args, 6 * 3600)
            try:
                res = json.loads(vc.guest_download(vm, creds, f"{job}\\result.json", 65536).decode("utf-8-sig"))
            except ValueError:
                res = {"ok": False, "message": f"the script ended with code {code} and no result"}
            if not res["ok"]:
                raise AppError(f"{'SQL Server' if kind == 'sql' else 'Exchange'}: {res['message']}")
            run.log(res["message"])
        finally:
            tmp.unlink(missing_ok=True)
            try:
                vc.guest_rmdir(vm, creds, job)
            except Exception as e:  # noqa: BLE001 - leftovers are harmless and are reported
                run.log(f"Could not remove {job}: {e}", "warning")

    what = params.get("database") or params.get("mailbox")
    return engine.start("files", f"Restore {what} from {b['vm']} ({time.strftime('%d %b')})", user, work)
