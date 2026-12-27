import socket
import time
from unittest import mock

import pytest

from vmbackup import ports
from vmbackup.db import Database


def free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "db", b"k" * 32)


@pytest.fixture
def own(monkeypatch):
    """Ports that a test may open."""
    monkeypatch.setattr(ports, "MAIN", free())
    monkeypatch.setattr(ports, "OLD", free())


def opened(db, port=None):
    socks, on = ports.choose(db, "127.0.0.1", port)
    assert [s.getsockname()[1] for s in socks] == list(on)
    for s in socks:
        s.close()
    return on


def test_the_old_port_stays_only_where_it_was_used(db, own):
    assert opened(db) == (ports.MAIN,)
    db.x("INSERT INTO users(name,pwhash,role,created) VALUES('a','x','admin',0)")
    assert opened(db) == (ports.MAIN,), "a new server does not get it later either"
    db.x("DELETE FROM settings WHERE k='old_port'")  # a server from before there was a choice
    assert opened(db) == (ports.MAIN, ports.OLD)
    db.set_setting("old_port", False)
    assert opened(db) == (ports.MAIN,)
    assert opened(db, other := free()) == (other,), "a port that somebody chose is the only one"


def test_the_console_is_reachable_when_another_program_has_the_port(db, own, capsys):
    with ports.bind("127.0.0.1", ports.MAIN):
        assert opened(db) == (ports.OLD,)
    assert "stays on port" in capsys.readouterr().out
    db.set_setting("old_port", True)
    with ports.bind("127.0.0.1", ports.OLD):
        assert opened(db) == (ports.MAIN,)


def where(first: str, host: str | None = "nas.example", port=443) -> str:
    named = f"Host: {host}" if host is not None else "X: y"
    text = ports.answer(f"{first}\r\n{named}\r\n\r\n".encode("latin-1"), "10.0.0.5", port).decode()
    assert text.startswith("HTTP/1.1 308 ")
    head, _ = text.split("\r\n\r\n", 1)
    return next(ln[10:] for ln in head.split("\r\n") if ln.startswith("Location: "))


def test_where_http_is_sent():
    assert where("GET / HTTP/1.1") == "https://nas.example/"
    assert where("GET /health/abc?x=1 HTTP/1.1", "nas.example:80") == "https://nas.example/health/abc?x=1"
    assert where("GET / HTTP/1.1", port=9443) == "https://nas.example:9443/"
    assert where("GET /a HTTP/1.1", "[fd00::1]:80") == "https://[fd00::1]/a"
    assert where("GET /a HTTP/1.0", None) == "https://10.0.0.5/a", "without a name, the address that was reached"


@pytest.mark.parametrize("host", ["evil.example/x", "a@evil.example", "a b", "", "x\ty", "<script>"])
def test_a_strange_host_name_is_not_repeated(host):
    assert where("GET /a HTTP/1.1", host) == "https://10.0.0.5/a"


def test_a_strange_path_cannot_add_headers_or_change_the_host():
    assert where("GET //evil.example HTTP/1.1") == "https://nas.example//evil.example"
    assert where("GET http://evil.example/ HTTP/1.1") == "https://nas.example/"
    assert where("GET /\n\nSet-Cookie:x HTTP/1.1") == "https://nas.example/"
    assert ports.answer(b"\x16\x03\x01 nonsense\r\n\r\n", "10.0.0.5", 443).startswith(b"HTTP/1.1 400 ")


def ask(port: int, data: bytes, wait=3) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as s:
        s.sendall(data)
        out = b""
        while part := s.recv(4096):
            out += part
        return out


def test_the_listener_answers_and_does_not_wait_for_ever(monkeypatch):
    monkeypatch.setattr(ports.Redirect, "WAIT", 0.5)
    port = free()
    ports.redirect("127.0.0.1", port, 443)
    time.sleep(0.3)
    assert b"Location: https://a.example/x\r\n" in ask(port, b"GET /x HTTP/1.1\r\nHost: a.example\r\n\r\n")
    assert ask(port, b"HEAD /x HTTP/1.1\r\nHost: a.example\r\n\r\n").endswith(b"\r\n\r\n"), "no body for HEAD"
    assert ask(port, b"GET / HTTP/1.1\r\n") == b"", "one that never finishes is dropped"
    with mock.patch.object(ports.Redirect, "MOST", 0):
        assert ask(port, b"") == b""
    ports.redirect("127.0.0.1", port, 443)  # taken: said, and nothing else happens


def test_a_request_that_is_too_long_is_dropped():
    port = free()
    ports.redirect("127.0.0.1", port, 443)
    time.sleep(0.3)
    try:
        assert ask(port, b"GET /" + b"a" * 100_000 + b" HTTP/1.1\r\n\r\n") == b""
    except ConnectionError:
        pass
