"""The updater: which releases it accepts, and what it does with them. Real git and real SSH signatures."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from vmbackup import __version__, update

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("updater", ROOT / "deploy/updater.py")
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)

pytestmark = pytest.mark.skipif(not shutil.which("ssh-keygen") or not shutil.which("git"), reason="needs git and ssh-keygen")


class World:
    def __init__(self, tmp: Path):
        self.src, self.etc, self.opt, self.tmp = tmp / "src", tmp / "etc", tmp / "opt", tmp
        for d in (self.src, self.etc, self.opt / "current", tmp / "work"):
            d.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        for who in ("owner", "thief"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", tmp / who], check=True)
        key = " ".join((tmp / "owner.pub").read_text().split()[:2])
        (self.etc / "release-signers").write_text(f'owner namespaces="git" {key}\n')
        (self.etc / "update.json").write_text(json.dumps({"repo": str(self.src)}))
        self.installed("1.0.0")

    def installed(self, v):
        (self.opt / "current/VERSION").write_text(v + "\n")

    def git(self, *a, key="owner"):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}
        subprocess.run(["git", "-C", self.src, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "gpg.format=ssh",
                        "-c", f"user.signingkey={self.tmp / key}", *a], check=True, env=env, capture_output=True)  # fmt: skip

    def release(self, v, *, sign="owner", tag=None, script="true", says=None):
        (self.src / "deploy").mkdir(exist_ok=True)
        (self.src / "deploy/install.sh").write_text(script)
        (self.src / "pyproject.toml").write_text(f'[project]\nversion = "{says or v}"\n')
        old = (self.src / "CHANGELOG.md").read_text() if (self.src / "CHANGELOG.md").exists() else ""
        (self.src / "CHANGELOG.md").write_text(f"## {v}\n\n- Change in\n  {v}\n- Another\n\n{old}")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", v)
        self.git("tag", *(["-s", "-m", f"sha256 {'a' * 64}  VMwareBackup.exe"] if sign else []), tag or f"v{v}", key=sign or "owner")

    def check(self):
        s = up.Status()
        up.check(s)
        return s.data


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)
    for k, v in {"ETC": w.etc, "OPT": w.opt, "WORK": tmp_path / "work"}.items():
        monkeypatch.setattr(up, k, v)
    monkeypatch.setattr(update, "STATUS", tmp_path / "work/status.json")
    monkeypatch.setattr(update, "_asked", 0.0)
    return w


def test_signed_release_is_offered_with_its_notes(world):
    world.release("1.0.0")
    assert world.check()["available"] is None
    world.release("1.1.0")
    world.release("1.10.0")  # newer than 1.9, though not alphabetically
    d = world.check()
    assert d["available"]["version"] == "1.10.0" and "SHA256:" in d["available"]["signed_by"]
    assert [n["version"] for n in d["available"]["notes"]] == ["1.10.0", "1.1.0"]
    assert d["available"]["notes"][1]["changes"] == ["Change in 1.1.0", "Another"]
    assert up.inspect("v1.1.0")["app"] == "a" * 64


@pytest.mark.parametrize(("make", "why"), [
    (lambda w: w.release("9.0.0", sign=None), "not signed"),
    (lambda w: w.release("9.0.0", sign="thief"), "not signed with a key this server trusts"),
    (lambda w: w.release("9.0.0", says="1.1.0"), "does not contain version"),
    (lambda w: w.git("update-ref", "refs/tags/v9.0.0", "refs/tags/v1.1.0"), "renamed copy"),
])  # fmt: skip
def test_forged_releases_are_refused_and_do_not_hide_good_ones(world, make, why):
    world.release("1.1.0")
    make(world)
    d = world.check()
    assert d["available"]["version"] == "1.1.0" and why in d["refused"][0]
    with pytest.raises(up.UpdateError, match=why):
        up.install(up.Status(), "9.0.0")
    assert update.state()["state"] == "failed"


def test_no_key_means_no_updates_unless_root_says_so(world):
    (world.etc / "release-signers").write_text("# none yet\n")
    world.release("1.1.0", sign=None)
    d = world.check()
    assert d["available"] is None and d["ready"] is False
    up.settings(require_signature=False)
    d = world.check()
    assert d["available"]["version"] == "1.1.0" and d["available"]["signed_by"] == "" and d["ready"] is True
    up.trust((world.tmp / "owner.pub").read_text())
    assert world.check()["available"] is None
    for bad in ("", "ssh-ed25519 short", 'x" namespaces="git', "ssh-ed25519 " + "A" * 60 + "\nthief ssh-ed25519 " + "A" * 60):
        with pytest.raises(up.UpdateError):
            up.trust(bad)


def test_install_runs_the_signed_copy_and_reports(world):
    done = world.tmp / "ran"
    world.release("1.1.0", script=f'echo "== Step one"; pwd >{done}; cat pyproject.toml >>{done}; echo "$VMBACKUP_UPDATE" >>{done}; '
                                  f"echo 1.1.0 >{world.opt}/current/VERSION")  # fmt: skip
    (world.src / "deploy/install.sh").write_text("exit 9")  # not committed, so it must not run
    world.check()
    up.install(up.Status(), "1.1.0")
    s = update.state()
    assert s["state"] == "done" and s["previous"] == "1.0.0" and not s["available"]
    assert done.read_text().endswith("1\n") and 'version = "1.1.0"' in done.read_text()
    with pytest.raises(up.UpdateError, match="Going back"):
        up.install(up.Status(), "1.1.0")


def test_a_failed_install_says_why(world):
    world.release("1.1.0", script='echo "== Installing"; echo "Error: the disk is full"; exit 1')
    with pytest.raises(up.UpdateError):
        up.install(up.Status(), "1.1.0")
    s = update.state()
    assert s["state"] == "failed" and s["error"] == "the disk is full" and "== Installing" in s["log"]


def test_a_crashed_update_does_not_block_the_server_for_ever(world):
    up.Status().set(state="installing", version="1.1.0", beat=time.time())
    assert update.running()
    up.Status().set(beat=time.time() - 120)
    assert not update.running() and update.state()["state"] == "failed"


def test_other_transports_are_off(world):
    for bad in ("ext::sh -c id", "http://example.com/x", "git://example.com/x", "file:///etc"):
        (world.etc / "update.json").write_text(json.dumps({"repo": bad}))
        with pytest.raises(up.UpdateError):
            up.fetch()


@pytest.mark.parametrize("v", ["", "1.2", "v1.2.3.4", "1.2.3; id", "--help", "1.2.3\n", "../1.2.3"])
def test_odd_versions(v):
    with pytest.raises(up.UpdateError):
        up.number(v)


def test_the_version_is_the_same_everywhere():
    found = {f: re.search(p, (ROOT / f).read_text())[1] for f, p in {
        "pyproject.toml": r'(?m)^version = "(.+)"', "clients/windows/Directory.Build.props": r"<Version>(.+)</Version>",
        "clients/windows/App/app.manifest": r'assemblyIdentity version="(.+)\.0"', "agent/main.go": r'const version = "(.+)"',
        "CHANGELOG.md": r"(?m)^## (\S+)$"}.items()}  # fmt: skip
    assert set(found.values()) == {__version__}, found
