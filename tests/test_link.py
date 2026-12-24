"""The private link to a NAS at another place: what the root service accepts and runs, the text for the other side, and,
where this machine allows it, a real tunnel to a real receiver in a network of its own. tests/check_link.py does the same
with an installed server and Docker on the build machines."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_api import finish, read_copy, seeded, world  # noqa: F401

from vmbackup import link, offsite, storage

spec = importlib.util.spec_from_file_location("link_root", Path(__file__).parent.parent / "deploy/link.py")
root = importlib.util.module_from_spec(spec)
spec.loader.exec_module(root)

TAIL = "tskey-auth-kExample1CNTRL-abcdefghijklmnop"


class Net:
    """Stands in for ip, wg, nft and tailscale, and remembers what was run."""

    def __init__(self):
        self.ran, self.up, self.n, self.fail, self.peers, self.age = [], set(), 0, "", [], 5

    def run(self, *argv, given="", check=True, timeout=30):
        self.ran.append(argv)
        self.conf = given if argv[:2] == ("wg", "setconf") else getattr(self, "conf", "")
        if self.fail and self.fail in " ".join(argv):
            raise root.LinkError(self.fail)
        if argv[:2] in (("wg", "genkey"), ("wg", "genpsk"), ("wg", "pubkey")):
            self.n += 1
            return f"{argv[1]}{self.n:040d}=\n"
        if argv[:3] == ("ip", "link", "add"):
            self.up.add(argv[3])
        if argv[:3] == ("ip", "link", "del"):
            self.up.discard(argv[3])
        if argv[:2] == ("wg", "show"):
            return f"a\tb\t51820\toff\npub\tpsk\t203.0.113.9:4000\t198.18.0.2/32\t{int(time.time()) - self.age}\t10\t20\t25\n"
        if argv[:2] == ("tailscale", "status"):
            peers = {str(i): p for i, p in enumerate(self.peers)}
            return json.dumps({"BackendState": "Running", "Self": {"KeyExpiry": "2027-06-01T00:00:00Z"}, "Peer": peers})
        return ""

    def said(self, *start):
        return [a for a in self.ran if a[: len(start)] == start]


@pytest.fixture
def net(tmp_path, monkeypatch):
    n = Net()
    for k in ("ETC", "RUN"):
        (tmp_path / k).mkdir()
        monkeypatch.setattr(root, k, tmp_path / k)
    monkeypatch.setattr(root, "TAIL_SERVER", tmp_path / "none")
    monkeypatch.setattr(root, "run", n.run)
    monkeypatch.setattr(root, "exists", lambda name: root.device(name) in n.up)
    return n


def ask(op, **kw):
    return root.OPS[op](kw)


def test_a_link_with_the_port_here(net):
    r = ask("set", name="r1", side="here", host="home.example.net", port=51820)["receiver"]
    assert net.said("nft", "-f", "-") and net.up == {"vmb-r1"}
    assert "ListenPort = 51820" in net.conf and f"AllowedIPs = {r['theirs']}/32" in net.conf and r["shared"] in net.conf
    assert not any("genkey0" in x or "genpsk0" in x for a in net.ran for x in a), "keys are never on a command line"
    assert not any("endpoint" in a for a in net.ran), "the other side calls"
    assert r["ours"].startswith(("198.18.", "198.19.")) and r["ours"] != r["theirs"]
    saved = json.loads((root.ETC / "r1.json").read_text())
    assert (root.ETC / "r1.json").stat().st_mode & 0o777 == 0o600 and saved["our_key"] not in str(r), "this server's own key stays here"
    again = ask("set", name="r1", side="here", host="other.example.net", port=51821)["receiver"]
    assert again["key"] == r["key"] and again["port"] == 51821
    assert ask("set", name="r1", side="here", host="other.example.net", port=51821, fresh=True)["receiver"]["key"] != r["key"]
    with pytest.raises(root.LinkError, match="already uses port"):
        ask("set", name="r2", side="here", host="x.example.net", port=51821)
    net.fail = "setconf"
    with pytest.raises(root.LinkError):
        ask("set", name="r1", side="here", host="x", port=6000)
    net.fail = ""
    assert root.load("r1")["port"] == 51821, "a change that fails is not kept"
    ask("remove", name="r1")
    assert not net.up and root.load("r1") is None
    with pytest.raises(root.LinkError, match="Save its settings"):
        ask("show", name="r1")


def test_a_link_with_the_port_there_follows_a_changing_address(net):
    ask("set", name="r1", side="there", host="nas.example.net", port=443)
    assert "ListenPort" not in net.conf
    assert net.said("wg", "set")[0][-2:] == ("endpoint", "nas.example.net:443")
    net.ran.clear()
    root.keep()
    assert not any("endpoint" in a for a in net.ran), "it works, so it is left alone"
    net.age = 999
    root.keep()
    assert any("endpoint" in a for a in net.ran)
    net.up.clear()  # a restart
    root.keep()
    assert net.up == {"vmb-r1"}


def test_a_link_through_tailscale(net, tmp_path):
    with pytest.raises(root.LinkError, match="tskey-auth-"):
        ask("set", name="r1", side="tail", tail_key="no")
    r = ask("set", name="r1", side="tail", tail_key=TAIL)["receiver"]
    assert r["host"].startswith("offsite-") and r["tail_key"] == TAIL and not any("endpoint" in a for a in net.ran)
    net.peers = [{"HostName": r["host"], "TailscaleIPs": ["fd7a::1", "100.64.0.9"], "KeyExpiry": "2027-05-01T00:00:00Z"}]
    net.age = 999
    root.keep()
    assert net.said("wg", "set")[-1][-1] == "100.64.0.9:51820"
    assert ask("status", name="r1")["expires"] == "2027-05-01"
    assert ask("set", name="r1", side="tail")["receiver"]["host"] == r["host"], "the key and the name are kept"
    assert not net.said("tailscale", "up"), "a server that is in a tailnet already is left as it is"


@pytest.mark.parametrize("bad", [{"name": "../x"}, {"name": "R1"}, {"name": "a" * 11}, {"side": "x"}, {"host": "a b"}, {"host": "x;id"},
                                 {"host": "-x"}, {"host": None}, {"host": "https://x"}, {"port": 80}, {"port": 70000}, {"port": "51820"},
                                 {"port": True}])  # fmt: skip
def test_what_the_root_service_refuses(net, bad):
    with pytest.raises(root.LinkError):
        ask("set", **{"name": "r1", "side": "here", "host": "home.example.net", "port": 51820, **bad})
    assert not net.up and not list(root.ETC.iterdir())


@pytest.mark.parametrize("side", ["here", "there", "tail"])
def test_the_text_for_the_other_nas(net, side):
    yaml = pytest.importorskip("yaml")
    r = ask("set", name="r1", side=side, host="home.example.net", port=51999, tail_key=TAIL)["receiver"]
    d = yaml.safe_load(link.text(r, "/mnt/tank/offsite"))
    s = d["services"]["offsite-backup"]
    assert s["volumes"][0]["source"] == "/mnt/tank/offsite" and s["volumes"][0]["bind"] == {"create_host_path": False}
    assert s["environment"]["ADDRESS"] == ("home.example.net:51999" if side == "here" else "")
    assert s.get("ports") == (["51999:51820/udp"] if side == "there" else None)
    assert ("tailscale" in d["services"]) == (side == "tail") and (s.get("network_mode") == "service:tailscale") == (side == "tail")
    script = s["command"][2].replace("$$", "$")
    assert script.strip() == link.SCRIPT.strip()
    assert subprocess.run(["sh", "-n"], input=script.encode()).returncode == 0


# ---------------------------------------------------------------------- through the console


@pytest.fixture
def console(world, net, monkeypatch):  # noqa: F811
    """The console, with the root service in the same process."""

    def answer(op, at=None, **what):
        assert at == link.SOCKET
        try:
            return {"ok": True, **root.OPS[op](what)}
        except root.LinkError as e:
            raise storage.StorageError(str(e)) from None

    monkeypatch.setattr(storage, "ask", answer)
    monkeypatch.setattr(link, "SOCKET", root.ETC)
    return seeded(world)


def test_setting_it_up_in_the_console(console, net, monkeypatch):
    db, engine, a, tmp, rid, repo, add = console
    data = add("p1")
    body = {"kind": "link", "side": "here", "host": "home.example.net", "port": 51820, "path": "/mnt/tank/offsite"}
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "proof": {"password": "wrong"}}, 403)
    a("PUT", f"/api/repos/{rid}/offsite", {**body, "path": "/x y/z", "proof": a.proof(db)}, 409)
    net.age = 9999
    r = a("PUT", f"/api/repos/{rid}/offsite", {**body, "proof": a.proof(db)})
    text = r["setup"]["text"]
    assert "home.example.net:51820" in text
    o = a("GET", f"/api/repos/{rid}/offsite")
    assert o["link"]["state"] == "waiting" and "KEY" not in str(o) and root.load("r1")["password"] not in str(a("GET", "/api/repos"))
    assert "made contact" in a("POST", f"/api/repos/{rid}/offsite/copy", status=409)["error"]
    offsite.tick(engine, time.time())
    assert not a("GET", f"/api/repos/{rid}/offsite")["last"], "nothing to copy to yet"

    # The other NAS calls, but its folder does not work at first.
    net.age = 5
    monkeypatch.setattr(offsite, "prepare", lambda *_: (_ for _ in ()).throw(offsite.OffsiteError("The offsite NAS is full")))
    offsite.tick(engine, time.time())
    assert a("GET", f"/api/repos/{rid}/offsite")["link"] | {"age": 0} == {
        "state": "contact", "age": 0, "from": "203.0.113.9:4000", "why": "The offsite NAS is full", "expires": None}  # fmt: skip

    # Then it does, and the first copy starts by itself. A folder stands in for the far end of the link.
    monkeypatch.undo()
    far = tmp / "far"
    far.mkdir()
    real = offsite.Target.__init__

    def folder(self, e, rep, cfg):
        real(self, e, rep, {**cfg, "kind": "folder", "path": str(far)})

    monkeypatch.setattr(offsite.Target, "__init__", folder)
    monkeypatch.setattr(link, "ask", lambda op, **k: {"status": {"age": 5, "from": "x"}, "show": root.op_show}.get(op))
    offsite.tick(engine, time.time())
    o = a("GET", f"/api/repos/{rid}/offsite")
    assert o["link"]["state"] == "ready" and o["linked"]
    finish(db, engine, o["last"]["id"])
    assert read_copy(far / repo.id, tmp, "p1") == data


def test_changing_it_later(console, net):
    db, _, a, _, rid, _, _ = console
    body = {"kind": "link", "side": "there", "host": "nas.example.net", "port": 51820, "path": "/mnt/tank/offsite"}

    def put(**kw):
        return a("PUT", f"/api/repos/{rid}/offsite", {**body, **kw, "proof": a.proof(db)})["setup"]

    first = put()["text"]
    db.set_setting(f"offsite:{rid}", {**db.setting(f"offsite:{rid}"), "linked": True})
    assert put(host="new.example.net", mbit=50) is None, "the other NAS does not need to know this, so its text stays good"
    assert put(path="/mnt/tank/elsewhere")["text"] != first
    assert not db.setting(f"offsite:{rid}")["linked"]
    a("POST", f"/api/repos/{rid}/offsite/setup", {"proof": {"password": "wrong"}}, 403)
    old = a("POST", f"/api/repos/{rid}/offsite/setup", {"proof": a.proof(db)})["setup"]["text"]
    assert old != a("POST", f"/api/repos/{rid}/offsite/setup?fresh=true", {"proof": a.proof(db)})["setup"]["text"]
    a("POST", f"/api/repos/{rid}/delete", {"proof": a.proof(db)})
    assert not net.up and root.load("r1") is None, "removing the repository removes the link"


# ---------------------------------------------------------------------- a real tunnel


@pytest.mark.parametrize("side", ["here", "there"])
def test_real_link(world, tmp_path, monkeypatch, side):  # noqa: F811
    """The text's own script in a separate network, with a real tunnel, a real copy, and an attempt to go the other way."""
    ready = not os.geteuid() and all(shutil.which(x) for x in ("ip", "wg", "nft", "rsync", "unshare"))
    if not ready or subprocess.run(["ip", "netns", "add", "vmbt"], capture_output=True).returncode:
        pytest.skip("needs root and the tools for networks")
    db, engine, a, tmp, rid, repo, add = seeded(world)
    data = add("p1")
    kernel = subprocess.run(["ip", "link", "add", "vmbprobe", "type", "wireguard"], capture_output=True).returncode == 0
    subprocess.run(["ip", "link", "del", "vmbprobe"], capture_output=True)
    if not kernel and not shutil.which("wireguard-go"):
        subprocess.run(["ip", "netns", "del", "vmbt"])
        pytest.skip("this Linux has no WireGuard")
    sh = lambda c: subprocess.run(["bash", "-euc", c], check=True, capture_output=True, text=True).stdout  # noqa: E731
    for k in ("ETC", "RUN"):
        (tmp_path / k).mkdir()
        monkeypatch.setattr(root, k, tmp_path / k)
    if not kernel:
        monkeypatch.setattr(root, "add", lambda dev: subprocess.run(["wireguard-go", dev], check=True, capture_output=True))
    monkeypatch.setattr(storage, "ask", lambda op, at=None, **w: {"ok": True, **root.OPS[op](w)})
    monkeypatch.setattr(link, "SOCKET", root.ETC)
    far, fake, proc = tmp_path / "far", tmp_path / "bin", None
    far.mkdir()
    fake.mkdir()
    (fake / "apk").write_text("#!/bin/sh\nexit 0\n")
    (fake / "apk").chmod(0o755)
    try:
        sh("ip link add vmbv0 type veth peer name vmbv1 netns vmbt; ip addr add 203.0.113.1/30 dev vmbv0; ip link set vmbv0 up;"
           "ip -n vmbt addr add 203.0.113.2/30 dev vmbv1; ip -n vmbt link set vmbv1 up; ip -n vmbt link set lo up")  # fmt: skip
        host = "203.0.113.1" if side == "here" else "203.0.113.2"
        body = {"kind": "link", "side": side, "host": host, "port": 51820, "path": "/mnt/tank/offsite", "proof": a.proof(db)}
        assert a("PUT", f"/api/repos/{rid}/offsite", body)["setup"]
        r = root.op_show({"name": "r1"})["receiver"]
        env = dict(re.findall(r'^      ([A-Z]+): "(.*)"$', link.text(r, "/mnt/tank/offsite"), re.M))
        script = f"mount -t tmpfs none /run; mkdir -p /data; mount --bind {far} /data\n{link.SCRIPT}"
        Path("/data").mkdir(exist_ok=True)
        with open(tmp_path / "log", "w") as log:
            proc = subprocess.Popen(["ip", "netns", "exec", "vmbt", "unshare", "-m", "sh", "-c", script], start_new_session=True,
                                    env={"PATH": f"{fake}:{os.environ['PATH']}", **env}, stdout=log, stderr=subprocess.STDOUT)  # fmt: skip
        for _ in range(60):
            if a("GET", f"/api/repos/{rid}/offsite")["link"]["state"] == "contact":
                break
            time.sleep(0.5)
        for _ in range(20):
            offsite.tick(engine, time.time())
            o = a("GET", f"/api/repos/{rid}/offsite")
            if o["linked"]:
                break
            time.sleep(0.5)
        assert o["linked"], (o, (tmp_path / "log").read_text())
        finish(db, engine, o["last"]["id"])
        assert read_copy(far / repo.id, tmp, "p1") == data
        add("p2")
        finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/copy")["run"])
        finish(db, engine, a("POST", f"/api/repos/{rid}/offsite/check")["run"])

        # The other NAS may answer, and nothing else.
        door = subprocess.Popen(["python3", "-m", "http.server", "18999", "--bind", "0.0.0.0"], cwd=far, stderr=subprocess.DEVNULL)
        time.sleep(0.7)
        try:
            get = ["ip", "netns", "exec", "vmbt", "curl", "-sm", "3", "-o", "/dev/null"]
            assert subprocess.run([*get, "http://203.0.113.1:18999/"]).returncode == 0, "it is there"
            assert subprocess.run([*get, f"http://{r['ours']}:18999/"]).returncode, "and not to be reached through the link"
        finally:
            door.kill()

        # A wrong password, and a link that goes away and comes back while a copy is wanted.
        monkeypatch.setattr(offsite, "WAITS", (0.05,) * 40)
        sh("ip link set vmbv0 down")
        n = a("POST", f"/api/repos/{rid}/offsite/copy")["run"]
        threading.Timer(25, lambda: sh("ip link set vmbv0 up")).start()
        for _ in range(240):
            if (x := db.one("SELECT status,error FROM runs WHERE id=?", n))["status"] not in ("queued", "running"):
                break
            time.sleep(0.5)
        assert x["status"] == "success", x
    finally:
        if proc:
            os.killpg(proc.pid, 9)
        subprocess.run("ip netns del vmbt; ip link del vmbv0; ip link del vmb-r1; nft delete table inet vmbackup_link; pkill wireguard-go",
                       shell=True, capture_output=True)  # fmt: skip
