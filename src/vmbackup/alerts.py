"""Alerts to chat services, phones and email.

Each place an alert goes to is a "channel". Its addresses and tokens are stored encrypted and never shown again,
because whoever has a webhook address can post to it. One channel that fails never holds up the others or a backup.
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import smtplib
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from email.message import EmailMessage

NAME = "VMware Backup"
PAUSES = (5, 20)  # before the second and the third try
_state = threading.Lock()

# secret: encrypted and never returned. need: must be filled in. where: decides who receives the secrets,
# so a stored secret is dropped when one of these changes and has to be typed again.
KINDS: dict[str, dict] = {
    "discord": {"secret": ["url"], "need": ["url"]},
    "slack": {"secret": ["url"], "need": ["url"]},
    "teams": {"secret": ["url"], "need": ["url"]},
    "googlechat": {"secret": ["url"], "need": ["url"]},
    "mattermost": {"secret": ["url"], "need": ["url"]},
    "telegram": {"secret": ["token"], "need": ["token", "chat"], "plain": ["chat"]},
    "ntfy": {"secret": ["token"], "need": ["server", "topic"], "plain": ["server", "topic"], "where": ["server"]},
    "pushover": {"secret": ["token", "user"], "need": ["token", "user"]},
    "gotify": {"secret": ["token"], "need": ["server", "token"], "plain": ["server"], "where": ["server"]},
    "matrix": {"secret": ["token"], "need": ["server", "room", "token"], "plain": ["server", "room"], "where": ["server"]},
    "pagerduty": {"secret": ["key"], "need": ["key"], "plain": ["region"], "where": ["region"]},
    "email": {"secret": ["password"], "need": ["to", "host"], "plain": ["to", "from", "host", "port", "tls", "user", "subject", "body"],
              "where": ["host", "port", "tls"]},
    "webhook": {"secret": ["url", "auth"], "need": ["url"]},
}  # fmt: skip
# Where a pasted webhook address must lead. A wrong one would hand the messages to somebody else.
HOSTS = {
    "discord": (("discord.com", "discordapp.com"), "/api/webhooks/"),
    "slack": (("hooks.slack.com", "hooks.slack-gov.com"), "/"),
    "googlechat": (("chat.googleapis.com",), "/v1/spaces/"),
}
LEVELS = ("failures", "problems", "all")
TONE = {"failed": "bad", "warning": "warn", "cancelled": "warn", "success": "good", "recovered": "good"}
STATUS = {"failed": "Failed", "warning": "Warning", "cancelled": "Cancelled", "success": "Success", "recovered": "Works again",
          "summary": "Summary", "test": "Test"}  # fmt: skip
SUBJECT = "[VMware Backup] {title}"
WORDS = ("title", "status", "server", "date", "time")  # what a subject can have in braces
COLOR = {"bad": 0xC0362C, "warn": 0xC98A1B, "good": 0x2E7D4F, "info": 0x2B6E73}
BRIEF = {
    "failed": "A backup task failed", "warning": "A backup task finished with warnings", "cancelled": "A backup task was cancelled",
    "success": "A backup task finished", "recovered": "Backups work again",
}  # fmt: skip


class AlertError(Exception):
    def __init__(self, text: str, again: float | None = None):
        super().__init__(text)
        self.again = again  # seconds to wait before trying again, or None when that is pointless


def cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


# ---------------------------------------------------------------------- settings


def _web(url: str, what: str = "address") -> str:
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or any(c.isspace() or ord(c) < 33 for c in url):
        raise AlertError(f"The {what} must start with https:// or http://")
    return url


def clean(kind: str, given: dict, old: dict | None = None) -> dict:
    """Check what was typed in, and fill in stored secrets that were left empty."""
    k, out = KINDS[kind], {}
    secret, plain = k["secret"], k.get("plain", [])
    if extra := set(given) - {*secret, *plain}:
        raise AlertError(f"Unknown setting: {sorted(extra)[0]}")
    for f in plain:
        v = given.get(f, "")
        out[f] = v if isinstance(v, bool | int) else str(v).strip()
    if "server" in plain:
        out["server"] = _web(out["server"] or ("https://ntfy.sh" if kind == "ntfy" else ""), "server address").rstrip("/")
    if kind == "email":
        out["port"], out["tls"] = int(out["port"] or 587), out["tls"] is not False
        if not 1 <= out["port"] <= 65535:
            raise AlertError("The mail server's port must be between 1 and 65535")
        if any(c in f"{out['to']}{out['from']}{out['host']}" for c in "\r\n"):
            raise AlertError("An email address cannot have a line break")
        if any(ord(x) < 32 for x in out["subject"]) or len(out["subject"]) > 200:
            raise AlertError("The subject is one line of at most 200 characters")
        if bad := [x for x in re.findall(r"\{([^{}]*)\}", out["subject"]) if x not in WORDS]:
            raise AlertError(f"The subject has {{{bad[0]}}}, which means nothing here. Use {', '.join(f'{{{x}}}' for x in WORDS)}.")
        if out["body"] not in ("", "html", "html_csv", "csv", "text", "short"):
            raise AlertError("Choose what the email looks like")
    if kind == "pagerduty" and out["region"] not in ("", "us", "eu"):
        raise AlertError("Choose the US or the EU")
    if kind == "matrix" and not out["room"].startswith("!"):
        raise AlertError("The room's internal ID starts with an exclamation mark. Its name with a # does not work here.")
    if kind == "ntfy" and not all(c.isalnum() or c in "-_" for c in out["topic"]):
        raise AlertError("A topic has only letters, digits, - and _")
    same = old is not None and all(old.get(f) == out.get(f) for f in k.get("where", []))
    for f in secret:
        v = str(given.get(f) or "").strip()
        # A new webhook address makes the old authorization value meaningless, and must not receive it.
        kept = same and not (f == "auth" and given.get("url"))
        out[f] = v or (old.get(f, "") if kept else "")
    for f in k["need"]:
        if out.get(f) in ("", None):
            words = {"url": "the webhook address", "to": "the email address", "host": "the mail server", "chat": "the chat ID",
                     "key": "the integration key", "user": "the user key", "room": "the room ID"}  # fmt: skip
            again = " again, because the server changed" if old and f in secret and not same else ""
            raise AlertError(f"Enter {words.get(f, f'the {f}')}{again}")
    if "url" in secret:
        u = urllib.parse.urlsplit(_web(out["url"], "webhook address"))
        if kind in HOSTS:
            hosts, path = HOSTS[kind]
            right = any(u.hostname == h or u.hostname.endswith("." + h) for h in hosts) and u.path.startswith(path)
            if u.scheme != "https" or not right:
                raise AlertError(f"That is not a webhook address of this service. It starts with https://{hosts[0]}{path}")
        if kind == "teams":
            if u.hostname.endswith(("webhook.office.com", "outlook.office.com")):
                raise AlertError("Microsoft retired this kind of webhook in 2026. Make one with the Workflows app in Teams.")
            if u.scheme != "https":
                raise AlertError("A Teams webhook address starts with https://")
    if any(len(str(v)) > 2000 for v in out.values()):
        raise AlertError("One of the values is too long")
    return out


def load(db) -> list[dict]:
    return db.setting("alerts", [])


def _open(db, c: dict) -> dict:
    """All fields of a channel, with its secrets."""
    try:
        hidden = json.loads(db.unseal(bytes.fromhex(c["sealed"]), f"alert:{c['id']}")) if c.get("sealed") else {}
    except Exception as e:  # noqa: BLE001 - whatever is wrong with it, it has to be entered again
        raise AlertError("Its stored address or token cannot be read. Edit it and enter that again.") from e
    if any(f in KINDS[c["kind"]]["need"] and not hidden.get(f) for f in KINDS[c["kind"]]["secret"]):
        raise AlertError("Its address or token is missing. Edit it and enter that again.")
    return {**c["fields"], **hidden}


def _seal(db, cid: str, kind: str, fields: dict) -> dict:
    secret = KINDS[kind]["secret"]
    hidden = {k: v for k, v in fields.items() if k in secret and v}
    return {"fields": {k: v for k, v in fields.items() if k not in secret}, "has": sorted(hidden),
            "sealed": db.seal(json.dumps(hidden), f"alert:{cid}").hex()}  # fmt: skip


def public(db) -> list[dict]:
    seen = db.setting("alerts_state", {})
    out = []
    for c in load(db):
        d = {k: v for k, v in c.items() if k != "sealed"}
        d["to"] = c["fields"].get("to") or c["fields"].get("server") or c.get("host", "")
        out.append({**d, **{k: seen.get(c["id"], {}).get(k) for k in ("ok", "bad", "error")}})
    return out


def draft(db, given: dict, cid: str | None = None) -> dict:
    """A channel as it would be after saving, with its secrets in "all"."""
    old = next((c for c in load(db) if c["id"] == cid), None) if cid else None
    if cid and not old:
        raise AlertError("That alert no longer exists")
    kind = old["kind"] if old else given["kind"]
    before = None
    if old:
        try:
            before = _open(db, old)
        except AlertError:
            before = None
    c = {k: given[k] for k in ("name", "enabled", "level", "summary", "brief", "mention")}
    c |= {"id": cid or uuid.uuid4().hex[:12], "kind": kind, "all": clean(kind, given["fields"], before)}
    if kind == "pagerduty" and c["level"] == "all":
        c["level"] = "problems"  # an incident for something that went well makes no sense
    return c


def save(db, given: dict, cid: str | None = None) -> str:
    c = draft(db, given, cid)
    fields = c.pop("all")
    if "url" in fields:
        c["host"] = urllib.parse.urlsplit(fields["url"]).hostname
    c |= _seal(db, c["id"], c["kind"], fields)
    with _state:
        have = load(db)
        if not cid and len(have) >= 20:
            raise AlertError("There can be 20 alerts at most")
        db.set_setting("alerts", [c if x["id"] == cid else x for x in have] if cid else [*have, c])
        _forget(db, c["id"])
    return c["id"]


def remove(db, cid: str) -> str:
    with _state:
        have = load(db)
        gone = next((c for c in have if c["id"] == cid), None)
        if not gone:
            raise AlertError("That alert no longer exists")
        db.set_setting("alerts", [c for c in have if c["id"] != cid])
        _forget(db, cid)
    return gone["name"]


def _forget(db, cid: str) -> None:
    seen = db.setting("alerts_state", {})
    if seen.pop(cid, None):
        db.set_setting("alerts_state", seen)


def migrate(db) -> None:
    """Up to version 1.1 there was one webhook and one email address."""
    old = db.setting("notify")
    if old is None:
        return
    if db.setting("alerts") is None:
        out = []
        base = {"enabled": True, "level": "all" if old.get("on_success") else "problems", "summary": True, "brief": False, "mention": ""}

        def keep(kind: str, name: str, fields: dict) -> None:
            cid = uuid.uuid4().hex[:12]
            host = {"host": urllib.parse.urlsplit(fields["url"]).hostname} if "url" in fields else {}
            out.append({**base, "id": cid, "kind": kind, "name": name, **host, **_seal(db, cid, kind, fields)})

        if url := old.get("webhook"):
            for kind, name in (("discord", "Discord"), ("slack", "Slack"), ("googlechat", "Google Chat"), ("webhook", "Webhook")):
                try:
                    keep(kind, name, clean(kind, {"url": url}))
                    break
                except AlertError:
                    continue
        if old.get("mail_to") and old.get("smtp_host"):
            try:
                password = db.unseal(bytes.fromhex(old["smtp_password"]), "smtp") if old.get("smtp_password") else ""
            except Exception:  # noqa: BLE001 - it came from another server, so it has to be entered again
                password = ""
            keep("email", "Email", {"to": old["mail_to"], "from": old.get("mail_from", ""), "host": old["smtp_host"],
                                    "port": int(old.get("smtp_port", 587)), "tls": old.get("smtp_tls", True),
                                    "user": old.get("smtp_user", ""), "password": password})  # fmt: skip
        db.set_setting("alerts", out)
    db.x("DELETE FROM settings WHERE k='notify'")


def export_secrets(db) -> dict:
    out = {}
    for c in load(db):
        if c.get("sealed"):
            try:
                out[c["id"]] = db.unseal(bytes.fromhex(c["sealed"]), f"alert:{c['id']}")
            except Exception as e:  # noqa: BLE001 - one unreadable alert must not stop the settings copy
                print(f"Alert {c['name']} was left out of the settings copy: {type(e).__name__}", flush=True)
    return out


def import_secrets(db, secrets: dict) -> None:
    have = load(db)
    for c in have:
        c["sealed"] = db.seal(secrets[c["id"]], f"alert:{c['id']}").hex() if c["id"] in secrets else ""
    db.set_setting("alerts", have)
    db.x("DELETE FROM settings WHERE k='alerts_state'")


# ---------------------------------------------------------------------- sending


class _Stay(urllib.request.HTTPRedirectHandler):
    """A redirect would send the token somewhere else, or turn the message into an empty request."""

    def redirect_request(self, *a, **kw):
        return None


_strict = urllib.request.build_opener(_Stay)


def _reason(raw: bytes) -> str:
    """What the service says is wrong. Every one of them names it differently."""
    try:
        d = json.loads(raw)
    except ValueError:
        text = raw.decode("utf-8", "replace").strip()
        return "" if text.startswith("<") else text
    if not isinstance(d, dict):
        return ""
    for k in ("errorDescription", "description", "errors", "message", "error"):
        v = d.get(k)
        if isinstance(v, dict):
            v = v.get("message")
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        if v:
            return str(v)
    return ""


def _http(url: str, body: dict | None, headers: dict | None = None, *, form: bool = False, method: str = "POST",
          follow: bool = False) -> bytes:  # fmt: skip
    data = None
    h = {"User-Agent": "VMware-Backup", **(headers or {})}
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    req = urllib.request.Request(url, data, h, method=method)  # noqa: S310 - only http(s) passes clean()
    try:
        opener = urllib.request.urlopen if follow else _strict.open
        with opener(req, timeout=15) as r:  # noqa: S310 # nosec B310 - see above
            return r.read(200_000)
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise AlertError("The server sends this on to another address. Enter that address instead.") from None
        again = None
        if e.code == 429 or e.code >= 500:
            try:
                again = min(60.0, float(e.headers.get("Retry-After", "")))
            except ValueError:
                again = 0.0
        why = _reason(e.read(4096))
        raise AlertError(f"It answered {e.code}{f': {cut(why, 200)}' if why else ''}", again) from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLCertVerificationError):
            raise AlertError("Its certificate is not trusted by this server") from None
        raise AlertError(f"It cannot be reached: {getattr(e.reason, 'strerror', None) or e.reason}", 0.0) from None
    except (OSError, ValueError) as e:
        slow = isinstance(e, TimeoutError)
        raise AlertError("It did not answer in time" if slow else f"It cannot be reached: {type(e).__name__}", 0.0) from None


def plain(m: dict) -> str:
    """The message as plain text, for services without fields of their own."""
    facts = [f"{k}: {v}" for k, v in m["facts"]]
    return "\n".join([*m["lines"], *([""] if m["lines"] and facts else []), *facts])


def _plain_markdown(text: str) -> str:
    for ch in "\\`*_~|>#[]":
        text = text.replace(ch, "\\" + ch)
    return text


def _discord(f, m, c):
    ping = {"here": "@here", "everyone": "@everyone"}.get(c["mention"], "") if m["tone"] == "bad" else ""
    embed = {"title": cut(_plain_markdown(m["title"]), 256), "description": cut(_plain_markdown("\n".join(m["lines"])), 3500),
             "color": COLOR[m["tone"]], "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
             "fields": [{"name": k, "value": cut(_plain_markdown(v), 300), "inline": True} for k, v in m["facts"][:9]]}  # fmt: skip
    # A VM could be called @everyone, so only the ping chosen in the settings may reach anybody.
    _http(f["url"], {"username": NAME, "content": ping, "embeds": [embed], "allowed_mentions": {"parse": ["everyone"] if ping else []}})


def _slack(f, m, c):
    ping = {"here": "<!here> ", "everyone": "<!channel> "}.get(c["mention"], "") if m["tone"] == "bad" else ""
    safe = m["title"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    blocks = []
    if m["lines"]:
        blocks.append({"type": "section", "text": {"type": "plain_text", "text": cut("\n".join(m["lines"]), 2900)}})
    if m["facts"]:
        blocks.append({"type": "section", "fields": [{"type": "plain_text", "text": cut(f"{k}\n{v}", 300)} for k, v in m["facts"][:10]]})
    body = {"text": f"{ping}*{cut(safe, 250)}*"}
    if blocks:
        body["attachments"] = [{"color": f"#{COLOR[m['tone']]:06x}", "blocks": blocks}]
    _http(f["url"], body)


def _teams(f, m, c):
    color = {"bad": "Attention", "warn": "Warning", "good": "Good", "info": "Accent"}[m["tone"]]

    def line(text: str, **kw) -> dict:  # a text run is never read as markdown, so names keep their underscores
        return {"type": "RichTextBlock", "spacing": "None", "inlines": [{"type": "TextRun", "text": text or " ", **kw}]}

    body = [line(cut(m["title"], 250), weight="Bolder", size="Medium", color=color), *(line(cut(x, 250)) for x in m["lines"][:40])]
    if m["facts"]:
        body.append({"type": "FactSet", "spacing": "Medium", "facts": [{"title": k, "value": v} for k, v in m["facts"]]})
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
            "msteams": {"width": "Full"}, "body": body}  # fmt: skip
    _http(f["url"], {"type": "message", "attachments": [
        {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}]})  # fmt: skip


def _googlechat(f, m, c):
    widgets = []
    if m["lines"]:
        widgets.append({"textParagraph": {"text": cut(html.escape("\n".join(m["lines"]), quote=False), 3500).replace("\n", "<br>")}})
    widgets += [{"decoratedText": {"topLabel": k, "text": html.escape(v, quote=False)}} for k, v in m["facts"]]
    card = {"header": {"title": cut(m["title"], 200), "subtitle": NAME}, **({"sections": [{"widgets": widgets}]} if widgets else {})}
    _http(f["url"], {"cardsV2": [{"cardId": "alert", "card": card}]})


def _mattermost(f, m, c):
    _http(f["url"], {"username": NAME, "attachments": [{
        "fallback": cut(m["title"], 250), "color": f"#{COLOR[m['tone']]:06x}", "title": cut(m["title"], 250),
        "text": cut(_plain_markdown("\n".join(m["lines"])), 6000),
        "fields": [{"short": True, "title": k, "value": _plain_markdown(v)} for k, v in m["facts"]]}]})  # fmt: skip


def _telegram(f, m, c):
    _http(f"https://api.telegram.org/bot{urllib.parse.quote(f['token'], safe=':')}/sendMessage",
          {"chat_id": f["chat"], "text": cut(f"{m['title']}\n\n{plain(m)}".strip(), 4000), "link_preview_options": {"is_disabled": True},
           "disable_notification": m["tone"] in ("good", "info")})  # fmt: skip


def _ntfy(f, m, c):
    body = plain(m).encode()[:3500].decode("utf-8", "ignore")  # a phone shows 4096 bytes at most
    head = {"Authorization": f"Bearer {f['token']}"} if f.get("token") else {}
    tag = {"bad": "rotating_light", "warn": "warning", "good": "white_check_mark"}.get(m["tone"], "floppy_disk")
    _http(f["server"], {"topic": f["topic"], "title": cut(m["title"], 200), "message": body or m["title"],
                        "priority": {"bad": 4, "warn": 3}.get(m["tone"], 2), "tags": [tag]}, head)  # fmt: skip


def _pushover(f, m, c):
    _http("https://api.pushover.net/1/messages.json", {
        "token": f["token"], "user": f["user"], "title": cut(m["title"], 250), "message": cut(plain(m) or m["title"], 1024),
        "priority": {"bad": 1, "warn": 0}.get(m["tone"], -1)}, form=True)  # fmt: skip


def _gotify(f, m, c):
    _http(f"{f['server']}/message", {"title": m["title"], "message": plain(m) or m["title"],
                                     "priority": {"bad": 8, "warn": 5}.get(m["tone"], 2)}, {"X-Gotify-Key": f["token"]})  # fmt: skip


def _matrix(f, m, c):
    rows = "".join(f"<li>{html.escape(k)}: {html.escape(v)}</li>" for k, v in m["facts"])
    rich = f"<b>{html.escape(m['title'])}</b><br>{'<br>'.join(html.escape(x) for x in m['lines'])}{f'<ul>{rows}</ul>' if rows else ''}"
    room = urllib.parse.quote(f["room"], safe="")
    _http(f"{f['server']}/_matrix/client/v3/rooms/{room}/send/m.room.message/{m['id']}",
          {"msgtype": "m.text", "body": f"{m['title']}\n{plain(m)}", "format": "org.matrix.custom.html", "formatted_body": rich},
          {"Authorization": f"Bearer {f['token']}"}, method="PUT")  # fmt: skip


def _pagerduty(f, m, c):
    host = "events.eu.pagerduty.com" if f.get("region") == "eu" else "events.pagerduty.com"
    how = {"bad": "error", "warn": "warning"}.get(m["tone"], "info")
    body = {"routing_key": f["key"], "dedup_key": m["key"][:255], "event_action": "resolve" if m["status"] == "recovered" else "trigger",
            "payload": {"summary": cut(m["title"], 1000), "source": NAME, "severity": how,
                        "custom_details": {"details": cut(plain(m), 8000)}}}  # fmt: skip
    _http(f"https://{host}/v2/enqueue", body)
    if m["status"] == "test":  # do not leave an incident behind, or wake anybody for longer than needed
        _http(f"https://{host}/v2/enqueue", {**body, "event_action": "resolve"})


def _webhook(f, m, c):
    # "text" is what many services read, "content" is another common name for it, up to 2000 characters.
    text = "\n".join(x for x in (m["title"], plain(m)) if x)
    _http(f["url"], {"title": m["title"], "status": m["status"], "text": text, "content": cut(text, 1990)},
          {"Authorization": f["auth"]} if f.get("auth") else {}, follow=not f.get("auth"))  # fmt: skip


def subject(template: str, m: dict) -> str:
    now = time.localtime()
    words = {"title": m["title"], "status": STATUS.get(m["status"], m["status"]), "server": socket.gethostname(),
             "date": time.strftime("%Y-%m-%d", now), "time": time.strftime("%H:%M", now)}  # fmt: skip
    text = re.sub(r"\{(\w+)\}", lambda x: words.get(x[1], x[0]), template or SUBJECT)
    return cut(" ".join(text.split()), 250) or m["title"]


def page(m: dict) -> str:
    """The message as a small web page. Mail programs understand only tables and styles that are written on each part."""
    font, esc = "font-family:Segoe UI,Helvetica,Arial,sans-serif", html.escape
    lines = "".join(f'<p style="margin:0 0 10px">{esc(x)}</p>' if x.strip() else "" for x in m["lines"])
    cell = "padding:6px 16px 6px 0;border-top:1px solid #dde5e3;vertical-align:top"
    facts = "".join(f'<tr><td style="{cell};color:#50645f">{esc(k)}</td><td style="{cell}">{esc(v)}</td></tr>' for k, v in m["facts"])
    return (
        '<!doctype html><html><body style="margin:0;padding:24px 12px;background:#e8eeed;'
        f'{font};font-size:15px;line-height:1.5;color:#132625">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">'
        f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;background:#ffffff;text-align:left;'
        f'border-top:5px solid #{COLOR[m["tone"]]:06x}"><tr><td style="padding:22px 24px;{font}">'
        f'<h1 style="margin:0 0 14px;font-size:20px;line-height:1.3">{esc(m["title"])}</h1>{lines}'
        + (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:14px">{facts}</table>' if facts else "")
        + f'<p style="margin:18px 0 0;font-size:13px;color:#50645f">Sent by VMware Backup on {esc(socket.gethostname())}</p>'
        "</td></tr></table></td></tr></table></body></html>"
    )


def sheet(m: dict) -> str:
    """The message as a CSV file: a line for each machine, or one line if it is not about machines."""
    rows = m.get("rows") or [["What", "Result", "Details", *(k for k, _ in m["facts"])],
                             [m["title"], STATUS.get(m["status"], m["status"]), " ".join(x for x in m["lines"] if x.strip()),
                              *(v for _, v in m["facts"])]]  # fmt: skip

    def safe(x):  # a spreadsheet would run a name that starts like a formula
        return f"'{x}" if isinstance(x, str) and x.startswith(("=", "+", "-", "@", "\t", "\r")) else "" if x is None else x

    out = io.StringIO()
    csv.writer(out).writerows([safe(x) for x in r] for r in rows)
    return out.getvalue()


def _email(f, m, c):
    e = EmailMessage()
    e["Subject"] = subject(f.get("subject", ""), m)
    e["From"], e["To"] = f.get("from") or f["to"].split(",")[0].strip(), f["to"]
    look = f.get("body") or "text"  # as it was before there was a choice
    first = [x for x in m["lines"] if x.strip()][:1]
    e.set_content(cut(". ".join([m["title"], *first]), 160) if look == "short" else plain(m) or m["title"])
    if look in ("html", "html_csv"):
        e.add_alternative(page(m), subtype="html")  # beside the plain text, for programs that show only that
    if look in ("csv", "html_csv"):
        name = f"backup-{time.strftime('%Y-%m-%d-%H%M')}.csv"
        e.add_attachment(sheet(m).encode("utf-8-sig"), maintype="text", subtype="csv", filename=name)
    tls = ssl.create_default_context()
    try:
        # Port 465 speaks TLS from the first byte; the others switch to it.
        own = {"context": tls} if f["port"] == 465 else {}
        with (smtplib.SMTP_SSL if own else smtplib.SMTP)(f["host"], f["port"], timeout=20, **own) as s:
            if f["tls"] and not own:
                s.starttls(context=tls)
            if f.get("user"):
                s.login(f["user"], f.get("password", ""))
            s.send_message(e)
    except smtplib.SMTPAuthenticationError:
        raise AlertError("The mail server refused the user name or password") from None
    except smtplib.SMTPNotSupportedError as x:
        raise AlertError(f"The mail server does not offer this: {x}") from None
    except smtplib.SMTPResponseException as x:
        why = x.smtp_error.decode("utf-8", "replace") if isinstance(x.smtp_error, bytes) else str(x.smtp_error)
        raise AlertError(f"The mail server answered {x.smtp_code}: {cut(why, 200)}", 0.0 if 400 <= x.smtp_code < 500 else None) from None
    except smtplib.SMTPRecipientsRefused as x:
        raise AlertError(f"The mail server refused the address {', '.join(x.recipients)}") from None
    except ssl.SSLError:
        raise AlertError("No secure connection to the mail server. Check the port and its certificate.") from None
    except (OSError, smtplib.SMTPException) as x:
        raise AlertError(f"The mail server cannot be reached: {getattr(x, 'strerror', None) or x}", 0.0) from None


SEND = {
    "discord": _discord, "slack": _slack, "teams": _teams, "googlechat": _googlechat, "mattermost": _mattermost,
    "telegram": _telegram, "ntfy": _ntfy, "pushover": _pushover, "gotify": _gotify, "matrix": _matrix,
    "pagerduty": _pagerduty, "email": _email, "webhook": _webhook,
}  # fmt: skip


def telegram_chats(token: str) -> list[dict]:
    """The chats that wrote to the bot lately. Finding the ID by hand is the fiddly part of setting it up."""
    raw = _http(f"https://api.telegram.org/bot{urllib.parse.quote(token, safe=':')}/getUpdates", None, method="GET")
    found: dict[str, str] = {}
    for u in json.loads(raw).get("result", []):
        for part in u.values():
            chat = part.get("chat") if isinstance(part, dict) else None
            if chat:
                who = chat.get("title") or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
                found[str(chat["id"])] = who or chat.get("username") or "Chat"
    return [{"id": k, "name": v} for k, v in found.items()]


def message(title: str, status: str, lines: list[str], facts: list[tuple[str, str]] = (), key: str = "", tone: str = "",
            rows: list[list] = ()) -> dict:  # fmt: skip
    """rows is the same as a table, with the names of the columns first, for whoever wants a file of it."""
    return {"id": uuid.uuid4().hex, "title": title, "status": status, "lines": [x for x in lines], "key": key or title,
            "facts": [(k, str(v)) for k, v in facts if v not in (None, "")], "tone": tone or TONE.get(status, "info"),
            "rows": [list(r) for r in rows]}  # fmt: skip


def wants(c: dict, status: str, before: str = "") -> bool:
    if not c["enabled"]:
        return False
    if status == "summary":
        return c["summary"] and c["kind"] != "pagerduty"
    if status == "recovered":
        return c["level"] != "failures" or before == "failed"
    return status in {"failures": ("failed",), "problems": ("failed", "warning", "cancelled")}.get(c["level"], tuple(TONE))


def deliver(c: dict, fields: dict, m: dict, tries: int = 3) -> None:
    """Send one message to one channel, or say in plain words why that did not work."""
    if c["brief"] and m["status"] in BRIEF:
        m = {**m, "title": BRIEF[m["status"]], "lines": ["Open the console for the details."], "facts": [], "rows": []}
    elif c["brief"]:
        m = {**m, "lines": ["Open the console for the details."], "facts": [], "rows": []}
    for n in range(tries):
        try:
            SEND[c["kind"]](fields, m, c)
            return
        except Exception as e:  # noqa: BLE001 - an odd answer from a service is not a reason to stop
            err = e if isinstance(e, AlertError) else AlertError(f"It did not work: {type(e).__name__}")
            text = str(err)
            for f in KINDS[c["kind"]]["secret"]:  # a service may repeat what it was sent
                if len(str(fields.get(f) or "")) > 3:
                    text = text.replace(str(fields[f]), "(hidden)")
            if err.again is None or n == tries - 1:
                raise AlertError(text) from None
            time.sleep(max(err.again, PAUSES[n]))


def send(db, m: dict, before: str = "", only: str | None = None) -> list[dict]:
    """Send to every channel that wants this, side by side. Returns what happened to each."""

    def due(c: dict) -> bool:
        if only:
            return c["id"] == only
        return c["enabled"] if m["status"] == "test" else wants(c, m["status"], before)

    todo = [c for c in load(db) if due(c)]

    def one(c: dict) -> dict:
        error = ""
        try:
            deliver(c, _open(db, c), m, 1 if m["status"] == "test" else 3)
        except AlertError as e:
            error = str(e)
        with _state:
            seen = db.setting("alerts_state", {})
            mine = seen.get(c["id"], {})
            seen[c["id"]] = {**mine, "bad": time.time(), "error": error} if error else {"ok": time.time()}
            db.set_setting("alerts_state", seen)
        return {"id": c["id"], "name": c["name"], "error": error}

    if not todo:
        return []
    with ThreadPoolExecutor(max_workers=8) as ex:
        return list(ex.map(one, todo))
