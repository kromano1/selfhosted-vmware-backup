"""An offsite copy that stays off the second internet line."""

import json
import time

import pytest

from vmbackup import line as mod
from vmbackup.db import Database

CABLE, CABLE2, MOBILE = "73.1.2.3", "73.9.9.9", "172.56.1.1"
WHO = {CABLE: "AS7922 Comcast Cable", CABLE2: "AS7922 Comcast Cable", MOBILE: "AS21928 T-Mobile USA"}


class Net:
    """The internet as this server sees it: its address, and what the two services answer."""

    def __init__(self, monkeypatch):
        self.ip, self.asked, self.clock, self.down, self.mute = CABLE, [], [1000.0], set(), False
        monkeypatch.setattr(mod, "_get", self.get)
        monkeypatch.setattr(mod.time, "monotonic", lambda: self.clock[0])

    def get(self, url):
        self.asked.append(url)
        if self.ip is None or any(d in url for d in self.down):
            raise OSError("no route")
        if "1.1.1.1" in url:
            return f"fl=1\nip={self.ip}\nts=1\n"
        if "ipify" in url:
            return self.ip
        assert "ipinfo.io" in url
        return json.dumps({"ip": url.split("/")[3], "org": WHO[url.split("/")[3]]} if not self.mute else {"error": "Rate limit exceeded"})


@pytest.fixture
def net(monkeypatch):
    return Net(monkeypatch)


@pytest.fixture
def line(tmp_path):
    return mod.Line(Database(tmp_path / "db", bytes(32)))


def go(net, line, ip, secs=20):
    net.ip = ip
    net.clock[0] += secs
    line.look()
    return line.second()


def test_the_second_line_is_noticed_and_the_main_one_has_to_stay(net, line):
    line.look()
    assert not line.second(), "nobody said which one is the main line"
    line.learn("provider")
    assert not line.second() and line.about()["main"] == "Comcast Cable"
    assert go(net, line, MOBILE) and line.about()["now"] == "T-Mobile USA"
    assert go(net, line, CABLE) and line.about()["steady"], "just back"
    assert go(net, line, MOBILE) and go(net, line, CABLE, 100) and go(net, line, CABLE, 100)
    assert not go(net, line, CABLE, 30)
    assert not go(net, line, CABLE2), "a new address of the same provider"
    asked = len([u for u in net.asked if "ipinfo" in u])
    for _ in range(50):
        go(net, line, CABLE2)
    assert len([u for u in net.asked if "ipinfo" in u]) == asked, "asked only when the address changes"


def test_by_address(net, line):
    net.mute = True
    with pytest.raises(mod.LineError, match="ipinfo.io did not say"):
        line.learn("provider")
    line.learn("address")
    assert not line.second() and go(net, line, CABLE2) and line.about()["main"] == CABLE
    with pytest.raises(mod.LineError, match="ipinfo.io did not say"):
        line.recognize("provider")
    net.mute = False
    line.recognize("provider")
    assert line.db.setting(mod.MAIN)["name"] == "Comcast Cable"
    assert not go(net, line, CABLE2, 200)


def test_not_knowing_counts_as_the_second_line(net, line):
    line.learn("provider")
    net.mute = True
    assert go(net, line, MOBILE), "whose line it is does not matter, only that it is not the main one"
    net.mute = False
    go(net, line, CABLE)
    assert not go(net, line, CABLE, 150)
    net.down = {"1.1.1.1"}
    assert not go(net, line, CABLE), "the other service answers"
    assert not go(net, line, None, 60), "a short silence means nothing"
    assert go(net, line, None, 130) and line.about()["lost"]
    assert not go(net, line, CABLE), "it was never on another line"
    again = mod.Line(line.db)
    assert again.second(), "after a restart, until it has looked"
    again.look()
    assert not again.second()


def test_nothing_is_asked_unless_a_copy_wants_it(net, line):
    class Stop:
        n = 0

        def wait(self, s):
            self.n += 1
            net.clock[0] += s
            return self.n > 60

    line.run(Stop(), lambda: None)
    assert not net.asked
    line.run(Stop(), lambda: 20)
    assert 4 <= len([u for u in net.asked if "1.1.1.1" in u]) <= 7


@pytest.mark.parametrize("answer", ["", "ip=10.0.0.1", "<html>", "ip=x"])
def test_an_answer_that_is_no_public_address(net, line, monkeypatch, answer):
    monkeypatch.setattr(mod, "_get", lambda url: answer)
    with pytest.raises(mod.LineError, match="cannot find out its public address"):
        line.learn("address")
    assert time.time() and not line.db.setting(mod.MAIN)
