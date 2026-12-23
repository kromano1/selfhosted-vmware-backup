"""The script that makes the vCenter role, run in real PowerShell against stand-ins for VMware's commands."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vmbackup.vcenter_role import ROLE

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "deploy/create-vcenter-role.ps1"
STATIC = ROOT / "src/vmbackup/static"
IDS = re.findall(r"'((?:VirtualMachine|Datastore|Network|Resource|Host|Cryptographer|StorageProfile)\.[\w.]+)'", SCRIPT.read_text())

NAMES = {p: n for _, _, group in ROLE for p, n in group.items()}


def test_the_console_offers_the_same_script():
    assert (STATIC / "create-vcenter-role.ps1").read_bytes() == SCRIPT.read_bytes(), "copy deploy/create-vcenter-role.ps1 to static"


def test_every_permission_is_listed_where_people_read():
    assert len(IDS) == len(set(IDS)) and set(IDS) == set(NAMES)
    doc = (ROOT / "docs/vcenter-account.md").read_text()
    assert not [n for n in NAMES.values() if n not in doc]


@pytest.fixture
def run(tmp_path):
    exe = shutil.which("pwsh")
    if not exe:
        pytest.skip("needs PowerShell")
    mod = tmp_path / "m/VMware.VimAutomation.Core"
    mod.mkdir(parents=True)
    shutil.copy(ROOT / "tests/fake_powercli.psm1", mod / "VMware.VimAutomation.Core.psm1")
    log = tmp_path / "log"

    def go(args="-Server vc.example.lan", before="", **env):
        log.write_text("")
        code = (f"$env:PSModulePath = '{tmp_path / 'm'}' + [IO.Path]::PathSeparator + $env:PSModulePath; "
                "function Get-Credential { param($UserName, $Message) [pscustomobject]@{ UserName = $UserName } }; "
                f"{before}; try {{ & '{SCRIPT}' {args} }} catch {{ \"FAILED: $_\" }}")  # fmt: skip
        full = {**os.environ, "FAKE_LOG": str(log), "FAKE_IDS": ",".join(IDS), "FAKE_CERT": "Unset", **env}
        r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", code], env=full, capture_output=True, text=True, timeout=120)
        return r.stdout + r.stderr, [(x["cmd"], x["data"]) for x in map(json.loads, log.read_text().splitlines())]

    return go


def test_a_first_run(run):
    out, did = run()
    assert "VSPHERE.LOCAL\\svc-vmbackup now has the role 'VM Backup'" in out and "FAILED" not in out, out
    assert [c for c, _ in did] == ["certs", "connect", "newrole", "newperm", "disconnect"]
    d = dict(did)
    assert d["certs"] == "Prompt" and set(d["newrole"].split(",")) == set(IDS)
    assert d["newperm"] == "VSPHERE.LOCAL\\svc-vmbackup VM Backup Datacenters True"


def test_running_it_again_only_adds_what_is_missing(run):
    out, did = run(FAKE_ROLE=",".join(IDS[2:]), FAKE_PERM="VSPHERE.LOCAL\\svc-vmbackup", FAKE_CERT="Prompt")
    d = dict(did)
    assert "certs" not in d and "newrole" not in d and "newperm" not in d, out
    assert d["setrole"].split(",") == IDS[:2] and d["setperm"].endswith("True")
    out, did = run(FAKE_ROLE=",".join(IDS), FAKE_PERM="VSPHERE.LOCAL\\svc-vmbackup")
    assert "setrole" not in dict(did) and "FAILED" not in out


def test_problems_are_explained_and_it_still_signs_out(run):
    out, did = run(FAKE_NOUSER="1")
    assert "Create that user first" in out and did[-1][0] == "disconnect"
    out, _ = run(FAKE_IDS=",".join(IDS[1:]))
    assert IDS[0] in out and "now has the role" in out


def test_an_open_connection_is_used_and_left_open(run):
    use = "Import-Module VMware.VimAutomation.Core; $global:DefaultVIServers = @([pscustomobject]@{Name='a';IsConnected=$true})"
    out, did = run(args="", before=use)
    assert "now has the role" in out and {"connect", "disconnect"}.isdisjoint(dict(did)), out
