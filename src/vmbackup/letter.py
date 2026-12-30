"""How an email looks: what happened in one sentence, the numbers, what needs attention, and then every detail.

A message can bring a "mail" with parts that only an email has room for:
  verdict  one sentence
  tiles    [value, name] of the few numbers that matter most
  issues   {name, why, notes, tone}
  tables   {title, cols: [name, how], rows, tones}; how is "" or "n" for numbers, with "w" added for what a phone leaves out
  steps    what to do about it, in order
  facts    [name, value]
Without one, the title, the lines and the facts of the message are used.
"""

from __future__ import annotations

import html
import re
import socket
import time

from . import __version__

# Strong enough for white text on it, and a light one for the ground of a box.
INK = {"bad": ("c0362c", "fcefed"), "warn": ("8a5a00", "fdf5e4"), "good": ("27704a", "edf6f0"), "info": ("2b6e73", "edf5f5")}
SIGN = {"bad": "&#10005;", "warn": "!", "good": "&#10003;", "info": "i"}
FONT = "font-family:'Segoe UI',Helvetica,Arial,sans-serif"
MOST = 100  # rows. Gmail cuts off a message above 102 kB
QUIET = "#50645f"


def when(t: float) -> str:
    return time.strftime("%a %d %b, %H:%M", time.localtime(t))


def _cut(x: str, n: int) -> str:
    return x if len(x) <= n else x[: n - 1].rstrip() + "…"


def _heading(text: str) -> str:
    return f'<h2 style="margin:26px 0 8px;font-size:16px;line-height:1.3;color:#132625">{html.escape(text)}</h2>'


def _lines(lines: list[str]) -> str:
    """Text with "- " in front of what belongs in a list, and a line that ends in a colon above it."""
    out, inside = [], False
    for x in [*lines, ""]:
        item = x.startswith("- ")
        if item != inside:
            out.append('<ul style="margin:0 0 12px;padding-left:20px">' if item else "</ul>")
            inside = item
        if item:
            out.append(f'<li style="margin:0 0 5px">{html.escape(x[2:])}</li>')
        elif x.endswith(":") and len(x) < 60:
            out.append(_heading(x[:-1]))
        elif x.strip():
            out.append(f'<p style="margin:0 0 10px">{html.escape(x)}</p>')
    return "".join(out)


def _tiles(tiles: list) -> str:
    cells = "".join(f'<td class="tile" width="{100 // len(tiles)}%" style="padding:14px 8px 14px 0;vertical-align:top">'
                    f'<div style="font-size:21px;line-height:1.2;font-weight:700;white-space:nowrap">{html.escape(str(v))}</div>'
                    f'<div style="font-size:13px;color:{QUIET}">{html.escape(k)}</div></td>' for v, k in tiles)  # fmt: skip
    return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-bottom:1px solid #d5dfdc"><tr>'
            f"{cells}</tr></table>")  # fmt: skip


def _issue(i: dict) -> str:
    strong, ground = INK[i["tone"]]
    notes = "".join(f'<div style="font-size:14px;color:{QUIET}">{html.escape(x)}</div>' for x in i.get("notes", []))
    why = f"<div>{html.escape(_cut(i['why'], 500))}</div>" if i.get("why") else ""
    return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 8px"><tr>'
            f'<td style="padding:10px 14px;background:#{ground};border-left:4px solid #{strong}">'
            f'<div style="font-weight:700">{html.escape(i["name"])}</div>{why}{notes}</td></tr></table>')  # fmt: skip


def _table(t: dict) -> str:
    def cell(tag: str, how: str, text: str, more: str = "") -> str:
        c, side = ' class="w"' if "w" in how else "", "right" if "n" in how else "left"
        nowrap = ";white-space:nowrap" if "n" in how else ""
        return f'<{tag}{c} align="{side}" style="padding:7px 10px 7px 0;border-top:1px solid #e1e8e6{nowrap}{more}">{text}</{tag}>'

    how = [h for _, h in t["cols"]]
    heads = "".join(cell("th", h, html.escape(n), f";font-size:13px;font-weight:600;border-top:0;color:{QUIET}") for n, h in t["cols"])
    rows = []
    for row, tone in list(zip(t["rows"], t.get("tones") or [""] * len(t["rows"]), strict=True))[:MOST]:
        look = f";font-weight:700;color:#{INK[tone][0]}" if tone else ""  # of the second column, the result
        pairs = enumerate(zip(row, how, strict=True))
        cells = [cell("td", h, html.escape(_cut(str(v), 80)), look if n == 1 else "") for n, (v, h) in pairs]
        rows.append(f"<tr>{''.join(cells)}</tr>")
    more = len(t["rows"]) - MOST
    rest = f'<p style="margin:8px 0 0;color:{QUIET}">And {more} more. The console shows all of them.</p>' if more > 0 else ""
    return (_heading(t["title"]) + '<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:14px">'
            f"<tr>{heads}</tr>{''.join(rows)}</table>{rest}")  # fmt: skip


def _facts(facts: list) -> str:
    look = f"padding:3px 20px 3px 0;color:{QUIET};vertical-align:top;white-space:nowrap"
    pairs = [(html.escape(k), html.escape(str(v))) for k, v in facts]
    rows = "".join(f'<tr><td style="{look}">{k}</td><td style="padding:3px 0">{v}</td></tr>' for k, v in pairs)
    return f'<table role="presentation" cellpadding="0" cellspacing="0" style="font-size:14px">{rows}</table>'


def page(m: dict, status: str) -> str:
    """For mail programs, which understand tables and styles on each part, and not much more."""
    x, esc = m.get("mail") or {}, html.escape
    strong = INK[m["tone"]][0]
    facts = x.get("facts") if x else m["facts"]
    body = [_tiles(x["tiles"])] if x.get("tiles") else []
    if x.get("issues"):
        body += [_heading("Needs attention"), *(_issue(i) for i in x["issues"])]
    if x.get("steps"):
        body += [_heading("What to do"), _lines([f"- {s}" for s in x["steps"]])]
    if not x and m["lines"]:
        body.append(f'<div style="padding-top:18px">{_lines(m["lines"])}</div>')
    body += [_table(t) for t in x.get("tables", []) if t["rows"]]
    if facts:
        body += [_heading("Details"), _facts(facts)]
    if m.get("link"):
        body.append('<table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:22px"><tr><td style="background:#0c6363">'
                    f'<a href="{esc(m["link"])}" style="display:inline-block;padding:10px 18px;color:#ffffff;font-weight:600;'
                    'text-decoration:none">Open the console</a></td></tr></table>')  # fmt: skip
    verdict = x.get("verdict", "")
    glance = " ".join([verdict, *(f"{k}: {v}." for v, k in x.get("tiles", []))]) or " ".join(m["lines"])
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<style>@media(max-width:560px){.w{display:none!important}.tile{display:inline-block!important;box-sizing:border-box;width:49%!important}"
        ".in{padding-left:16px!important;padding-right:16px!important}}</style></head>"
        '<body style="margin:0;padding:0;background:#eef2f1">'
        f'<div style="display:none;max-height:0;overflow:hidden">{esc(_cut(glance, 180))}'
        f'{"&#8199;&#65279;" * 40}</div>'  # so that the inbox shows this and not what comes next
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eef2f1"><tr>'
        f'<td align="center" style="padding:24px 8px;{FONT};font-size:15px;line-height:1.5;color:#132625">'
        '<table role="presentation" cellpadding="0" cellspacing="0" '
        'style="width:100%;max-width:680px;background:#ffffff;text-align:left">'
        f'<tr><td class="in" bgcolor="#{strong}" style="padding:20px 28px 22px;background:#{strong};color:#ffffff">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="color:#ffffff;font-size:14px"><tr>'
        f'<td style="font-weight:700">{SIGN[m["tone"]]}&nbsp; {esc(status)}</td><td align="right">{esc(when(m["at"]))}</td></tr></table>'
        f'<h1 style="margin:12px 0 0;font-size:25px;line-height:1.25;color:#ffffff">{esc(m["title"])}</h1>'
        + (f'<p style="margin:6px 0 0;font-size:16px;color:#ffffff">{esc(verdict)}</p>' if verdict else "")
        + f'</td></tr><tr><td class="in" style="padding:6px 28px 26px">{"".join(body)}</td></tr></table>'
        f'<p style="margin:14px 0 0;font-size:13px;color:{QUIET}">Sent by VMware Backup {__version__} on {esc(socket.gethostname())}. '
        "Choose what you get under Settings, Alerts.</p></td></tr></table></body></html>"
    )


def text(m: dict) -> str:
    """The same as plain text."""
    x = m.get("mail")
    if not x:
        facts = [f"{k}: {v}" for k, v in m["facts"]]
        return "\n".join([*m["lines"], *([""] if m["lines"] and facts else []), *facts])
    out = [m["title"], x.get("verdict", ""), ""]
    if x.get("issues"):
        out.append("NEEDS ATTENTION")
        for i in x["issues"]:
            out += [f"* {i['name']}", *(f"  {y}" for y in [i.get("why"), *i.get("notes", [])] if y)]
        out.append("")
    if x.get("steps"):
        out += ["WHAT TO DO", *(f"* {s}" for s in x["steps"]), ""]
    if x.get("tiles"):
        out += ["AT A GLANCE", *(f"{k}: {v}" for v, k in x["tiles"]), ""]
    for t in x.get("tables", []):
        if t["rows"]:
            out.append(t["title"].upper())
            for row in t["rows"][:MOST]:
                pairs = zip(row[1:], t["cols"][1:], strict=True)
                rest = [f"{v} {n.lower()}" if n in t.get("say", ()) else str(v) for v, (n, _) in pairs if v != ""]
                out.append(f"{row[0]}: {', '.join(rest)}")
            if len(t["rows"]) > MOST:
                out.append(f"and {len(t['rows']) - MOST} more")
            out.append("")
    if x.get("facts"):
        out += ["DETAILS", *(f"{k}: {v}" for k, v in x["facts"])]
    if m.get("link"):
        out += ["", m["link"]]
    return re.sub("\n{3,}", "\n\n", "\n".join(out)).strip()


# ---------------------------------------------------------------------- after a run


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _verdict(kind: str, status: str, items: list, good: int, warned: int) -> str:
    n = len(items)
    if kind == "verify" and n and status in ("failed", "success", "recovered"):
        if good == n:
            return "The backup is complete and undamaged." if n == 1 else f"All {n} backups are complete and undamaged."
        return "The backup is damaged." if n == 1 else f"{n - good} of {n} backups {'is' if n - good == 1 else 'are'} damaged."
    if kind != "backup":
        fine = "It finished without problems."
        return {"failed": "It did not finish.", "warning": "It finished, but something needs your attention.",
                "cancelled": "Somebody stopped it.", "recovered": f"{fine} The run before this one did not."}.get(status, fine)  # fmt: skip
    if not n and status == "cancelled":
        return "It was stopped before any machine was backed up."
    if not n:
        return "The job could not run, so nothing was backed up."
    everyone = f"{items[0]['name']} was" if n == 1 else "Both machines were" if n == 2 else f"All {n} machines were"
    be = lambda x: "was" if x == 1 else "were"  # noqa: E731
    if status == "cancelled":
        return f"It was stopped. {good} of {n} machines {be(good)} backed up."
    if any(i["status"] == "failed" and i.get("point") for i in items):  # made, but a boot test or a second copy of it failed
        return f"{n - good} of {plural(n, 'machine')} had a problem."
    if good < n:
        if n == 1:
            return f"{items[0]['name']} was not backed up."
        if not good:
            return f"None of the {n} machines were backed up."
        return f"{n - good} of {n} machines {be(n - good)} not backed up. The other {good} {be(good)}."
    if status == "failed":
        return f"{everyone} backed up, but the job did not finish the rest of its work."
    if status == "recovered":
        return f"{everyone} backed up. The run before this one had a problem."
    return f"{everyone} backed up{f', {warned} with a warning' if warned and n > 1 else ', with a warning' if warned else ''}."


def of_run(kind: str, status: str, error: str, items: list[dict], tiles: list, facts: list, last: dict, words: dict,
           size, span) -> dict:  # fmt: skip
    """The parts for a run. last: when each machine that failed had its newest good backup, None for never."""
    good, warned = (sum(i["status"] in s for i in items) for s in (("success", "warning"), ("warning",)))
    issues, what = [], "The whole job" if kind == "backup" else "What happened"
    if error and not any(i.get("error") == error for i in items) and status not in ("cancelled", "success", "recovered"):
        issues.append({"name": what, "why": error, "tone": "bad" if status == "failed" else "warn"})
    groups: dict[tuple, list[str]] = {}  # one cause, such as a vCenter that is away, often stops many
    for i in items:
        if i["status"] in ("failed", "warning"):
            groups.setdefault((i["status"], i.get("error") or ""), []).append(i["name"])

    def note(name: str) -> str:
        if name not in last:
            return ""
        return f"last good backup {when(last[name])}" if last[name] else "no good backup yet"

    for (state, why), names in sorted(groups.items(), key=lambda g: (g[0][0] != "failed", -len(g[1]))):
        tone = "bad" if state == "failed" else "warn"
        if len(names) == 1:
            issues.append({"name": names[0], "why": why, "tone": tone, "notes": [x[0].upper() + x[1:] for x in [note(names[0])] if x]})
            continue
        each = [f"{n}{': ' + note(n) if note(n) else ''}" for n in names[:12]]
        if len(names) > 12:
            each.append(f"and {len(names) - 12} more, see the table")
        issues.append({"name": plural(len(names), "machine"), "why": why, "tone": tone, "notes": each})
    if kind == "verify":
        for i in issues:
            if i["name"] != what:
                i["notes"] = [*i.get("notes", []), "The next backup is a full one, so that it does not build on the damage."]
    if len(issues) > 20:
        issues[20:] = [{"name": f"{len(issues) - 20} more problems", "why": "See the table.", "tone": "warn"}]
    order = {"failed": 0, "cancelled": 1, "warning": 2}
    tones = {"failed": "bad", "cancelled": "warn", "warning": "warn", "success": "good"}
    shown = sorted(items, key=lambda i: (order.get(i["status"], 3), i["name"].lower()))
    rows = [[i["name"], words.get(i["status"], i["status"]), {True: "Incremental", False: "Full"}.get(i.get("incremental"), ""),
             size(i["read"]) if i.get("read") else "", size(i["stored"]) if i.get("stored") else "",
             span(i["seconds"]) if i.get("seconds") else ""] for i in shown]  # fmt: skip
    cols = [["Backup" if kind == "verify" else "Machine", ""], ["Result", ""], ["Type", "w"], ["Read", "nw"], ["New data", "n"],
            ["Time", "n"]]  # fmt: skip
    keep = [n for n in range(len(cols)) if n < 2 or any(r[n] for r in rows)]  # a check has no sizes, for example
    table = {"title": "Backups checked" if kind == "verify" else "Machines",
             "cols": [cols[n] for n in keep], "rows": [[r[n] for n in keep] for r in rows],
             "say": ("Read", "New data"), "tones": [tones.get(i["status"], "") for i in shown]}  # fmt: skip
    return {"verdict": _verdict(kind, status, items, good, warned), "tiles": tiles, "issues": issues, "tables": [table], "facts": facts}
