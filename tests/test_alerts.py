"""Alert services are stood in for by a small local web server that records what it is sent."""

import csv
import io
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from vmbackup import alerts, report
from vmbackup.db import Database

HOOK = {
    "discord": "https://discord.com/api/webhooks/1/secret-part", "slack": "https://hooks.slack.com/services/T/B/secret-part",
    "teams": "https://prod-1.westeurope.logic.azure.com/workflows/secret-part",
    "googlechat": "https://chat.googleapis.com/v1/spaces/A/messages?key=secret-part",
    "mattermost": "http://10.0.0.9:8065/hooks/secret-part", "webhook": "http://10.0.0.9/secret-part",
}  # fmt: skip
FIELDS = {
    **{k: {"url": v} for k, v in HOOK.items()},
    "telegram": {"token": "123:secret-part", "chat": "-100"}, "ntfy": {"server": "", "topic": "backups", "token": "secret-part"},
    "pushover": {"token": "secret-part", "user": "secret-user"}, "gotify": {"server": "http://gotify.lan/", "token": "secret-part"},
    "matrix": {"server": "https://matrix.lan", "room": "!abc:matrix.lan", "token": "secret-part"},
    "pagerduty": {"key": "secret-part", "region": "eu"},
    "email": {"to": "a@example.net", "from": "", "host": "mail.lan", "port": 587, "tls": True, "user": "u", "password": "secret-part"},
}  # fmt: skip


def given(kind, fields=None, **kw):
    return {"kind": kind, "name": kind, "enabled": True, "level": "problems", "summary": True, "brief": False, "mention": "",
            "fields": FIELDS[kind] if fields is None else fields, **kw}  # fmt: skip


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "db", bytes(32))


@pytest.fixture
def wire(monkeypatch):
    """Record every request instead of sending it."""
    got = []

    def http(url, body, headers=None, *, form=False, method="POST", follow=False):
        json.dumps(body)
        got.append({"url": url, "body": body, "headers": headers or {}, "form": form, "method": method})
        return b"{}"

    monkeypatch.setattr(alerts, "_http", http)
    return got


@pytest.fixture
def web():
    class Site(BaseHTTPRequestHandler):
        def do_POST(self):
            self.server.got.append((self.path, dict(self.headers), self.rfile.read(int(self.headers["Content-Length"]))))
            code, head, body = self.server.answers.pop(0) if self.server.answers else (200, {}, b"ok")
            self.send_response(code)
            for k, v in head.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    s = HTTPServer(("127.0.0.1", 0), Site)
    s.got, s.answers, s.url = [], [], f"http://127.0.0.1:{s.server_port}"
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


def msg(status="failed", title="Nightly failed", lines=("- web_01: disk *full* @everyone <b>",), **kw):
    return alerts.message(title, status, list(lines), [("Took", "5 min 1 s"), ("Read", ""), ("Repository", "vault_a")], **kw)


def test_every_kind_is_offered_and_sent(db, wire):
    js = (Path(alerts.__file__).parent / "static/app.js").read_text()
    for kind in alerts.KINDS:
        if kind != "email":
            alerts.save(db, given(kind))
        assert f'"{kind}", label:' in js, f"the console does not offer {kind}"
    assert set(alerts.SEND) == set(alerts.KINDS) == set(FIELDS)
    done = alerts.send(db, msg())
    assert len(done) == len(alerts.KINDS) - 1 and not any(d["error"] for d in done)
    everything = json.dumps(wire)
    assert everything.count("Nightly failed") >= len(done), "every service gets the title"
    assert everything.count("web") >= len(done) and "Read" not in everything, "and the details, without empty ones"


def test_nothing_that_comes_from_a_vm_name_can_ping_people(db, wire):
    for kind, mention in (("discord", ""), ("discord", "everyone"), ("slack", "here")):
        alerts.save(db, given(kind, mention=mention))
    alerts.send(db, msg())
    d = {bool(w["body"]["content"]): w["body"] for w in wire if "discord" in w["url"]}
    assert d[False]["allowed_mentions"] == {"parse": []} and d[False]["content"] == ""
    assert d[True]["content"] == "@everyone" and d[True]["allowed_mentions"] == {"parse": ["everyone"]}
    assert r"web\_01: disk \*full\*" in d[True]["embeds"][0]["description"]
    s = next(w["body"] for w in wire if "slack" in w["url"])
    assert s["text"].startswith("<!here> ") and s["attachments"][0]["blocks"][0]["text"]["type"] == "plain_text"
    wire.clear()
    alerts.send(db, msg("warning", "Nightly finished with warnings"))
    assert not any(w["body"].get("content") or "<!here>" in w["body"].get("text", "") for w in wire), "only a failure pings"


def test_who_hears_what():
    c = {"enabled": True, "level": "problems", "summary": False, "kind": "discord"}
    every = ("failed", "warning", "cancelled", "success", "recovered", "summary")

    def hears(**kw):
        return [s for s in every if alerts.wants({**c, **kw}, s, "failed")]

    assert hears() == ["failed", "warning", "cancelled", "recovered"]
    assert hears(level="failures", summary=True) == ["failed", "recovered", "summary"]
    assert not alerts.wants({**c, "level": "failures"}, "recovered", "warning"), "it never heard about the warning"
    assert hears(level="all") == ["failed", "warning", "cancelled", "success", "recovered"]
    assert hears(enabled=False) == []
    assert "summary" not in hears(kind="pagerduty", summary=True)


def test_an_incident_closes_by_itself(db, wire):
    alerts.save(db, given("pagerduty", level="all"))
    assert alerts.load(db)[0]["level"] == "problems"
    alerts.send(db, msg(key="k1"))
    alerts.send(db, msg("recovered", "Nightly works again", key="k1"), "failed")
    alerts.send(db, msg("test", key="t"))
    did = [(w["body"]["event_action"], w["body"]["dedup_key"]) for w in wire]
    assert did == [("trigger", "k1"), ("resolve", "k1"), ("trigger", "t"), ("resolve", "t")]
    assert all(w["url"] == "https://events.eu.pagerduty.com/v2/enqueue" for w in wire)


def test_brief_alerts_name_nothing(db, wire):
    for kind in alerts.KINDS:
        if kind != "email":
            alerts.save(db, given(kind, brief=True))
    alerts.send(db, msg(key="x"))
    assert "Nightly" not in json.dumps(wire) and "web_01" not in json.dumps(wire) and "vault" not in json.dumps(wire)
    assert json.dumps(wire).count("A backup task failed") >= len(wire)


def test_long_messages_fit(db, wire):
    for kind in alerts.KINDS:
        if kind != "email":
            alerts.save(db, given(kind))
    alerts.send(db, msg(title="T" * 900, lines=[f"- maschine-{i}: {'ü' * 200}" for i in range(200)]))
    for w in wire:
        b, u = w["body"], w["url"]
        if "discord" in u:
            e = b["embeds"][0]
            assert len(e["title"]) <= 256 and len(e["description"]) <= 4096
            assert len(e["title"] + e["description"] + "".join(f["name"] + f["value"] for f in e["fields"])) <= 6000
        elif "telegram" in u:
            assert len(b["text"]) <= 4096
        elif "pushover" in u:
            assert len(b["message"]) <= 1024 and len(b["title"]) <= 250
        elif "ntfy" in u:
            assert len(b["message"].encode()) <= 4096 and len(b["title"].encode()) <= 1024
        elif "slack" in u:
            assert all(len(x["text"]["text"]) <= 3000 for x in b["attachments"][0]["blocks"] if "text" in x)
        elif "logic.azure" in u:
            assert len(json.dumps(b, ensure_ascii=False).encode()) < 28_000, "Teams drops anything larger"
        elif "pagerduty" in u:
            assert len(b["payload"]["summary"]) <= 1024


def test_secrets_are_stored_sealed_and_never_shown(db, wire):
    for kind in alerts.KINDS:
        alerts.save(db, given(kind))
    raw = json.dumps(db.q("SELECT * FROM settings"))
    shown = json.dumps(alerts.public(db))
    assert "secret-" not in raw and "secret-" not in shown and "sealed" not in shown
    assert {c["kind"]: c["to"] for c in alerts.public(db)}["discord"] == "discord.com"


def test_a_stored_secret_stays_with_its_server(db):
    cid = alerts.save(db, given("gotify"))
    alerts.save(db, given("gotify", {"server": "http://gotify.lan", "token": ""}, name="renamed"), cid)
    assert alerts.draft(db, given("gotify", {"server": "http://gotify.lan", "token": ""}), cid)["all"]["token"] == "secret-part"
    with pytest.raises(alerts.AlertError, match="Enter the token again, because the server changed"):
        alerts.draft(db, given("gotify", {"server": "http://evil.example", "token": ""}), cid)
    mail = alerts.save(db, given("email"))
    d = alerts.draft(db, given("email", {**FIELDS["email"], "tls": False, "password": ""}), mail)
    assert d["all"]["password"] == "", "not over an open connection it was not meant for"
    hook = alerts.save(db, given("webhook", {"url": HOOK["webhook"], "auth": "Bearer x"}))
    assert alerts.draft(db, given("webhook", {"url": "", "auth": ""}), hook)["all"] == {"url": HOOK["webhook"], "auth": "Bearer x"}
    assert alerts.draft(db, given("webhook", {"url": "http://other/", "auth": ""}), hook)["all"]["auth"] == ""


@pytest.mark.parametrize(("kind", "fields", "why"), [
    ("discord", {"url": "https://discord.com.evil.example/api/webhooks/1/x"}, "not a webhook address"),
    ("discord", {"url": "http://discord.com/api/webhooks/1/x"}, "not a webhook address"),
    ("discord", {"url": "https://discord.com/channels/1"}, "not a webhook address"),
    ("discord", {"url": ""}, "Enter the webhook address"),
    ("teams", {"url": "https://acme.webhook.office.com/webhookb2/x"}, "Workflows"),
    ("webhook", {"url": "file:///etc/passwd"}, "must start with https"),
    ("webhook", {"url": "http://a/\r\nX: y"}, "must start with https"),
    ("gotify", {"server": "gotify.lan", "token": "x"}, "must start with https"),
    ("matrix", {"server": "https://m", "room": "#home:m", "token": "x"}, "exclamation mark"),
    ("ntfy", {"server": "", "topic": "a/b"}, "letters, digits"),
    ("email", {"to": "a@b\nBcc: c@d", "host": "m"}, "line break"),
    ("email", {"to": "a@b", "host": ""}, "Enter the mail server"),
    ("telegram", {"token": "x", "chat": ""}, "chat ID"),
    ("slack", {"url": HOOK["slack"], "colour": "red"}, "Unknown setting"),
])  # fmt: skip
def test_mistakes_are_explained(kind, fields, why):
    with pytest.raises(alerts.AlertError, match=why):
        alerts.clean(kind, fields)


def test_ntfy_has_a_default_server():
    assert alerts.clean("ntfy", FIELDS["ntfy"])["server"] == "https://ntfy.sh"


def test_it_tries_again_only_when_that_can_help(db, web, monkeypatch):
    waits = []
    monkeypatch.setattr(alerts.time, "sleep", waits.append)
    alerts.save(db, given("webhook", {"url": f"{web.url}/a"}))
    web.answers[:] = [(503, {}, b""), (429, {"Retry-After": "7"}, b""), (204, {}, b"")]
    assert alerts.send(db, msg())[0]["error"] == "" and waits == [5, 20] and len(web.got) == 3
    assert alerts.public(db)[0]["ok"] and not alerts.public(db)[0]["error"]
    web.got.clear()
    web.answers[:] = [(404, {}, b'{"message": "Unknown Webhook", "code": 10015}')]
    assert alerts.send(db, msg())[0]["error"] == "It answered 404: Unknown Webhook" and len(web.got) == 1
    p = alerts.public(db)[0]
    assert p["ok"] and p["bad"] and "Unknown Webhook" in p["error"], "the console can say when it last worked"
    body = json.loads(web.got[0][2])
    assert body["title"] == "Nightly failed" and body["text"] == body["content"] and "web_01" in body["text"]


def test_a_token_is_not_sent_to_where_a_redirect_points(db, web):
    alerts.save(db, given("gotify", {"server": web.url, "token": "secret-part"}))
    web.answers[:] = [(302, {"Location": f"{web.url}/elsewhere"}, b"")]
    assert "another address" in alerts.send(db, msg())[0]["error"]
    assert [g[0] for g in web.got] == ["/message"] and web.got[0][1]["X-Gotify-Key"] == "secret-part"


def test_an_error_never_repeats_a_token(db, web):
    alerts.save(db, given("gotify", {"server": web.url, "token": "secret-part"}))
    web.answers[:] = [(401, {}, b'{"errorDescription": "secret-part is not a valid token"}')]
    assert alerts.send(db, msg())[0]["error"] == "It answered 401: (hidden) is not a valid token"


def test_one_broken_alert_does_not_hold_up_the_others(db, web):
    alerts.save(db, given("webhook", {"url": "http://127.0.0.1:9/none"}, name="broken"))
    alerts.save(db, given("webhook", {"url": f"{web.url}/fine"}, name="fine"))
    done = {d["name"]: d["error"] for d in alerts.send(db, msg("test"))}
    assert "cannot be reached" in done["broken"] and done["fine"] == "" and len(web.got) == 1


def test_pushover_is_a_form(db, web, monkeypatch):
    real = alerts._http
    monkeypatch.setattr(alerts, "_http", lambda url, *a, **kw: real(web.url + urllib.parse.urlsplit(url).path, *a, **kw))
    alerts.save(db, given("pushover"))
    assert not alerts.send(db, msg())[0]["error"]
    path, head, body = web.got[0]
    form = dict(urllib.parse.parse_qsl(body.decode()))
    assert path == "/1/messages.json" and head["Content-Type"] == "application/x-www-form-urlencoded"
    assert form["token"] == "secret-part" and form["priority"] == "1"


def test_the_chats_of_a_telegram_bot(monkeypatch):
    answer = {"ok": True, "result": [
        {"update_id": 1, "message": {"chat": {"id": 42, "first_name": "Kim", "type": "private"}}},
        {"update_id": 2, "my_chat_member": {"chat": {"id": -7, "title": "Home lab", "type": "group"}}},
        {"update_id": 3, "message": {"chat": {"id": 42, "first_name": "Kim", "type": "private"}}}]}  # fmt: skip
    monkeypatch.setattr(alerts, "_http", lambda *a, **kw: json.dumps(answer).encode())
    assert alerts.telegram_chats("1:x") == [{"id": "42", "name": "Kim"}, {"id": "-7", "name": "Home lab"}]


@pytest.mark.parametrize("port", [587, 465])
def test_email(db, monkeypatch, port):
    log = []

    class Mail:
        def __init__(self, host, p, timeout, context=None):
            log.append(("open", host, p, context is not None))

        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda self, *a: None  # noqa: E731
        starttls = lambda self, context: log.append("starttls")  # noqa: E731
        login = lambda self, u, p: log.append(("login", u, p))  # noqa: E731
        send_message = lambda self, m: log.append(m)  # noqa: E731

    monkeypatch.setattr(alerts.smtplib, "SMTP", Mail)
    monkeypatch.setattr(alerts.smtplib, "SMTP_SSL", Mail)
    alerts.save(db, given("email", {**FIELDS["email"], "port": port, "to": "a@example.net, b@example.net"}))
    assert not alerts.send(db, msg())[0]["error"]
    assert log[0] == ("open", "mail.lan", port, port == 465) and ("starttls" in log) == (port == 587)
    assert ("login", "u", "secret-part") in log
    m = log[-1]
    assert m["Subject"] == "[VMware Backup] Nightly failed" and m["From"] == "a@example.net"
    assert "web_01" in m.get_body(("plain",)).get_content()


@pytest.mark.parametrize("look", ["html", "text", "short", "", "csv", "html_csv"])
def test_subject_and_look_of_an_email(db, monkeypatch, look):
    sent = []

    class Mail:
        def __init__(self, *a, **kw): ...
        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda self, *a: None  # noqa: E731
        starttls = login = lambda self, *a, **kw: None  # noqa: E731
        send_message = lambda self, m: sent.append(m)  # noqa: E731

    monkeypatch.setattr(alerts.smtplib, "SMTP", Mail)
    monkeypatch.setattr(alerts.socket, "gethostname", lambda: "backup-1")
    f = {**FIELDS["email"], "subject": "{status} on {server}: {title}", "body": look}
    alerts.save(db, given("email", f))
    m = alerts.message("Nightly <b> failed", "failed", ["web_01: no space & more", "db_02: x"], [("Took", "5 min")])
    assert not alerts.send(db, m)[0]["error"]
    e = sent[0]
    assert e["Subject"] == "Failed on backup-1: Nightly <b> failed"
    text = e.get_body(("plain",)).get_content()
    if look == "short":
        assert text.strip() == "Nightly <b> failed. web_01: no space & more"
    else:
        assert "db_02" in text and "5 min" in text
    page = e.get_body(("html",))
    assert (page is not None) == (look.startswith("html") or not look)
    files = list(e.iter_attachments())
    assert len(files) == look.endswith("csv")
    if files:
        assert files[0].get_content_type() == "text/csv" and files[0].get_filename().endswith(".csv")
        rows = list(csv.reader(io.StringIO(files[0].get_payload(decode=True).decode("utf-8-sig"))))
        assert rows[0] == ["What", "Result", "Details", "Took"]
        assert rows[1:] == [["Nightly <b> failed", "Failed", "web_01: no space & more db_02: x", "5 min"]]
    if page:
        page = page.get_content()
        assert "Nightly &lt;b&gt; failed" in page and "no space &amp; more" in page and "5 min" in page and "#c0362c" in page
    for bad, why in (("{job}", "means nothing here"), ("a\nBcc: x@y", "one line"), ("x" * 201, "one line")):
        with pytest.raises(alerts.AlertError, match=why):
            alerts.save(db, given("email", {**f, "subject": bad}))


def test_the_csv_file(db, monkeypatch):
    m = alerts.message("Nightly failed", "failed", ["x"], rows=[["Machine", "Size in GB"], ["=cmd()", 1.5], ['a "b", c', -2], ["-x", None]])
    rows = list(csv.reader(io.StringIO(alerts.sheet(m))))
    assert rows == [["Machine", "Size in GB"], ["'=cmd()", "1.5"], ['a "b", c', "-2"], ["'-x", ""]]
    got = []
    monkeypatch.setitem(alerts.SEND, "email", lambda f, m, c: got.append(alerts.sheet(m)))
    c = {"kind": "email", "brief": True}
    alerts.deliver(c, {}, m, 1)
    assert "cmd" not in got[0] and "Open the console" in got[0], "no names in the file either"


def test_settings_of_version_1_1_carry_over(db):
    db.set_setting("notify", {"webhook": HOOK["discord"], "mail_to": "a@example.net", "smtp_host": "mail.lan", "smtp_port": 25,
                              "smtp_tls": False, "smtp_password": db.seal("pw", "smtp").hex(), "on_success": True})  # fmt: skip
    alerts.migrate(db)
    alerts.migrate(db)
    a, b = alerts.load(db)
    assert (a["kind"], a["level"], b["kind"]) == ("discord", "all", "email") and db.setting("notify") is None
    assert alerts._open(db, a)["url"] == HOOK["discord"] and alerts._open(db, b)["password"] == "pw" and b["fields"]["port"] == 25


def test_a_settings_copy_brings_them_to_a_new_server(db, tmp_path):
    alerts.save(db, given("discord"))
    new = Database(tmp_path / "new", b"1" * 32)
    new.set_setting("alerts", db.setting("alerts"))
    assert "cannot be read" in alerts.send(new, msg("test"))[0]["error"]
    alerts.import_secrets(new, alerts.export_secrets(db))
    assert alerts._open(new, alerts.load(new)[0])["url"] == HOOK["discord"]
    alerts.import_secrets(new, {})
    with pytest.raises(alerts.AlertError, match="enter that again"):
        alerts._open(new, alerts.load(new)[0])


def test_sizes_and_times():
    assert [report.size(n) for n in (0, 24.1e6, 12.4e9, 3e12)] == ["0 KB", "24.1 MB", "12.4 GB", "3.0 TB"]
    assert [report.span(n) for n in (0, 13, 301, 7260)] == ["1 s", "13 s", "5 min 1 s", "2 h 1 min"]
