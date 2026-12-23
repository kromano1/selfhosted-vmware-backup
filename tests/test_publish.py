"""Publishing: what GitHub runs after the checks pass, and a server picking the result up. Only the gh program is fake."""

import shutil
import subprocess
from pathlib import Path

import pytest
from test_update import up, world  # noqa: F401

ROOT = Path(__file__).parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")


@pytest.fixture
def publish(world, tmp_path, monkeypatch):  # noqa: F811
    hub, work, bin_ = tmp_path / "hub.git", tmp_path / "checkout", tmp_path / "bin"
    subprocess.run(["git", "init", "-q", "--bare", hub], check=True)
    (work / "deploy").mkdir(parents=True)
    shutil.copy(ROOT / "deploy/publish.sh", work / "deploy")
    (work / "deploy/release-signers").write_text("# none\n")
    (work / "deploy/install.sh").write_text("true")
    bin_.mkdir()
    (bin_ / "gh").write_text(f'#!/bin/sh\necho "$@" >>{tmp_path}/gh.log\n')
    (bin_ / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{shutil.os.environ['PATH']}")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    git = lambda *a: subprocess.run(["git", "-C", work, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True)  # noqa: E731
    git("init", "-q", "-b", "main")
    git("remote", "add", "origin", hub)

    def go(version, app=b"program", notes=True):
        (work / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
        (work / "CHANGELOG.md").write_text(f"## {version if notes else '0.0.1'}\n\n- Something new\n")
        (tmp_path / "app.exe").write_bytes(app)
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", version)
        git("push", "-q", "origin", "main")
        return subprocess.run([work / "deploy/publish.sh", tmp_path / "app.exe"], capture_output=True, text=True)

    go.hub, go.log, go.work, go.world = hub, tmp_path / "gh.log", work, world
    up.settings(repo=str(hub), require_signature=False)
    return go


def test_a_new_version_reaches_the_server_with_its_windows_app(publish):
    r = publish("1.1.0", app=b"app one")
    assert r.returncode == 0, r.stderr
    assert "release create v1.1.0" in publish.log.read_text()
    a = publish.world.check()["available"]
    assert a["version"] == "1.1.0" and a["notes"][0]["changes"] == ["Something new"]
    app = publish.world.opt / "current" / up.APP
    assert not app.exists(), "the app of another version must not be handed out"
    publish.world.installed("1.1.0")
    publish.world.check()
    assert app.read_bytes() == b"app one"
    subprocess.run(["git", "clone", "-q", publish.hub, publish.world.tmp / "c"], check=True, capture_output=True)
    refs = subprocess.run(["git", "-C", publish.world.tmp / "c", "for-each-ref"], capture_output=True, text=True, check=True).stdout
    assert "v1.1.0" in refs and "windows" not in refs, "an ordinary clone must not carry the app"
    assert not (publish.world.tmp / "work/app.git").exists()


def test_a_swapped_windows_app_is_refused(publish, capsys):
    publish("1.1.0", app=b"app one")
    evil = subprocess.run(["git", "-C", publish.work, "hash-object", "-w", "--stdin"], input=b"evil",
                          capture_output=True, check=True).stdout  # fmt: skip
    line = b"100644 blob " + evil.strip() + b"\tVMwareBackup.exe\n"
    tree = subprocess.run(["git", "-C", publish.work, "mktree"], input=line, capture_output=True, check=True).stdout.strip()
    commit = subprocess.run(["git", "-C", publish.work, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", "x"],
                            capture_output=True, check=True).stdout.strip().decode()  # fmt: skip
    subprocess.run(["git", "-C", publish.work, "push", "-q", "-f", "origin", f"{commit}:refs/app/windows"], check=True)
    publish.world.installed("1.1.0")
    publish.world.check()
    assert not (publish.world.opt / "current" / up.APP).exists() and "not the one that belongs" in capsys.readouterr().out


def test_nothing_is_published_twice_or_without_notes_or_next_to_a_key(publish):
    assert publish("1.1.0", notes=False).returncode == 1 and not publish.log.exists()
    assert publish("1.1.0").returncode == 0
    again = publish("1.1.0", app=b"other")
    assert again.returncode == 0 and "already published" in again.stdout and publish.log.read_text().count("create") == 1
    (publish.work / "deploy/release-signers").write_text('owner namespaces="git" ssh-ed25519 AAAA\n')
    assert "signed by hand" in publish("1.2.0").stdout and "v1.2.0" not in publish.log.read_text()
