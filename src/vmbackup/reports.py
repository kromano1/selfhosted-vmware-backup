"""Reports that somebody asks for: pick the parts and a period, look at it, and take it along as a page, a workbook or a CSV file.

A report is a list of parts. A part has facts (name and value), lines of text, and a table with a kind for every column. Values stay
raw until the end, so a workbook gets real dates and numbers and a page gets readable ones.
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import socket
import time
import zipfile
from datetime import date, datetime, timedelta

from . import __version__, goals, report

PARTS = {"overview": "Overview", "machines": "Virtual machines", "backups": "Backups", "problems": "What went wrong",
         "restores": "Restores and checks", "storage": "Storage", "audit": "Audit log"}  # fmt: skip
KINDS = {"backup": "Backup", "restore": "Restore", "files": "File restore", "verify": "Check", "maintenance": "Clean-up",
         "move": "Move to storage", "offsite": "Offsite copy", "instant": "Run from backup",
         "boot test": "Boot test", "replica": "Replica"}  # fmt: skip
WORDS = {"success": "Success", "warning": "Warning", "failed": "Failed", "cancelled": "Cancelled", "running": "Running",
         "queued": "Waiting"}  # fmt: skip
TONES = {"OK": "good", "Success": "good", "Warning": "warn", "Failed": "bad", "Late": "bad", "Not in any job": "warn",
         "Not available": "bad", "Nearly full": "warn", "Damaged files": "bad"}  # fmt: skip
MOST = 50_000  # rows of one table in a file


class ReportError(Exception):
    pass


def period(name: str, since: str = "", until: str = "", now: float | None = None) -> tuple[float, float]:
    """Start and end by the server's clock. Days are whole days, and the last one counts."""
    here = datetime.fromtimestamp(now or time.time())
    today = here.replace(hour=0, minute=0, second=0, microsecond=0)
    if name == "dates":
        try:
            a, b = (datetime.combine(date.fromisoformat(x), datetime.min.time()) for x in (since, until))
        except ValueError:
            raise ReportError("Choose the first and the last day") from None
        if b < a:
            raise ReportError("The last day is before the first")
        return a.timestamp(), min((b + timedelta(days=1)).timestamp(), max(here.timestamp(), a.timestamp()))
    if name == "month":  # the calendar month before this one
        end = today.replace(day=1)
        return (end - timedelta(days=1)).replace(day=1).timestamp(), end.timestamp()
    return (today - timedelta(days=int(name) - 1)).timestamp(), here.timestamp()


# ---------------------------------------------------------------------- the parts


def build(engine, parts: list[str], start: float, end: float, name: str = "", by: str = "") -> dict:
    """Everything that is in the report, with raw values."""
    db, want = engine.db, name.strip().lower()
    marks = ",".join("?" * len(KINDS))
    runs = db.q(f"SELECT * FROM runs WHERE started>=? AND started<? AND kind IN ({marks}) "  # noqa: S608 # nosec B608
                "ORDER BY started DESC, id DESC", start, end, *KINDS)  # fmt: skip
    for r in runs:
        r["stats"] = json.loads(r["stats"])
        r["what"] = WORDS.get(r["status"], r["status"].capitalize())
        r["took"] = r["ended"] - r["started"] if r["ended"] else None
    f = report.facts(engine, start) if {"overview", "machines", "storage"} & set(parts) else {}
    made = [row for r in runs if r["kind"] == "backup" for row in _machines_of(r)]
    if want:
        made = [m for m in made if want in m["name"].lower()]
    ctx = {"engine": engine, "runs": runs, "facts": f, "made": made, "want": want, "start": start, "end": end}
    ctx["now"] = time.time()
    make = {"overview": _overview, "machines": _machines, "backups": _backups, "problems": _problems, "restores": _restores,
            "storage": _storage, "audit": _audit}  # fmt: skip
    return {"title": "Backup report", "server": socket.gethostname(), "version": __version__, "made": time.time(), "by": by,
            "from": start, "to": end, "name": name.strip(),
            "parts": [{"id": p, "title": PARTS[p], "facts": [], "lines": [], "cols": [], "rows": [], "empty": "", **x}
                      for p in PARTS if p in parts for x in make[p](ctx)]}  # fmt: skip


def _machines_of(r: dict) -> list[dict]:
    """What a backup run did for each VM. One that broke before it came to any has a line of its own."""
    items = [{"name": i["name"], "run": r, "result": WORDS.get(i["status"], i["status"].capitalize()), "error": i.get("error") or "",
              "type": {True: "Incremental", False: "Full"}.get(i.get("incremental"), ""), "took": i.get("seconds"),
              "read": i.get("read"), "stored": i.get("stored")} for i in r["stats"].get("items", [])]  # fmt: skip
    if items or r["status"] not in ("failed", "cancelled"):
        return items
    whole = {"name": "The whole job", "type": "", "read": None, "stored": None}
    return [{**whole, "run": r, "result": r["what"], "error": r["error"], "took": r["took"]}]


def _vms(c: dict) -> list[dict]:
    return [v for v in c["all"] if c["want"] in v["name"].lower()]


def _load_vms(c: dict) -> str:
    """Every VM, those that are left out too. Returns why they cannot be read, if so."""
    from . import watch

    if "all" not in c:
        try:
            c["all"], c["why"] = watch.coverage(c["engine"]), ""
        except Exception as e:  # noqa: BLE001 - a report about the rest is better than none
            c["all"], c["why"] = [], f"vCenter cannot be read: {str(e)[:200]}"
    return c["why"]


def _overview(c: dict) -> list[dict]:
    why, now, f = _load_vms(c), c["now"], c["facts"]
    vms = [v for v in _vms(c) if not v["excluded"]]
    done = [m for m in c["made"] if m["result"] in ("Success", "Warning")]
    bad = [m for m in c["made"] if m["result"] == "Failed"]
    good = sum(1 for v in vms if v["covered"] and not report.is_late(v, now))
    back = [r for r in c["runs"] if r["kind"] in ("restore", "files", "instant") and c["want"] in r["title"].lower()]
    fresh = "With a backup within the RPO" if goals.load(c["engine"].db)["set"] else "With a backup from the last two days"
    facts = [] if why else [[fresh, f"{good} of {len(vms)} virtual machines"],
                            ["Not in any job", str(sum(1 for v in vms if not v["covered"]))]]  # fmt: skip
    facts += [["Backups made", str(len(done))], ["Backups failed", str(len(bad))]]
    if done or bad:
        # Rounded down, so that it only says 100% when nothing failed.
        facts.append(["Success rate", f"{int(1000 * len(done) / (len(done) + len(bad))) / 10:g}%"])
    facts += [["Read from the virtual machines", say("size", sum(m["read"] or 0 for m in c["made"]))],
              ["Newly stored", say("size", sum(m["stored"] or 0 for m in c["made"]))], ["Restores", str(len(back))]]  # fmt: skip
    now_bad = report.problems(f, now)
    lines = ["Needs attention now:", *(f"- {b}" for b in now_bad)] if now_bad else ["Nothing needs attention now."]
    return [{"facts": facts, "lines": lines}]


def _machines(c: dict) -> list[dict]:
    why, db = _load_vms(c), c["engine"].db
    names = {j["id"]: j["name"] for j in db.q("SELECT id,name FROM jobs")}
    points: dict[str, int] = {}
    away = []
    for r in db.q("SELECT id,name FROM repos"):
        try:
            for p in c["engine"].points(r["id"]):
                points[p["vm_key"]] = points.get(p["vm_key"], 0) + 1
        except Exception:  # noqa: BLE001 - said in the report
            away.append(r["name"])
    tally: dict[str, list[int]] = {}
    for m in c["made"]:
        t = tally.setdefault(m["name"], [0, 0, 0])
        t[0] += m["result"] in ("Success", "Warning")
        t[1] += m["result"] == "Failed"
        t[2] += m["stored"] or 0
    rows = []
    for v in sorted(_vms(c), key=lambda v: v["name"].lower()):
        state = "Left out" if v["excluded"] else "Not in any job" if not v["covered"] else "Late" if report.is_late(v, c["now"]) else "OK"
        ok, bad, new = tally.get(v["name"], (0, 0, 0))
        rows.append([v["name"], state, v["last"], points.get(v["key"], 0), ok, bad, new, v["size"],
                     ", ".join(names.get(j, "") for j in v["jobs"]) or v["why"]])  # fmt: skip
    lines = [why] if why else []
    if away:
        lines.append(f"Not available right now, so its restore points are not counted: {', '.join(away)}")
    return [{"lines": lines, "rows": rows, "empty": "No virtual machines to show.",
             "cols": [["Machine", "text"], ["State", "state"], ["Newest backup", "time"], ["Restore points", "num"],
                      ["Backups made", "num"], ["Failed", "num"], ["New data", "size"], ["Disk size", "size"],
                      ["Job, or why not", "text"]]}]  # fmt: skip


def _backups(c: dict) -> list[dict]:
    rows = [[m["name"], m["run"]["started"], *(m[k] for k in ("result", "type", "took", "read", "stored")), m["run"]["title"], m["error"]]
            for m in c["made"]]  # fmt: skip
    return [{"rows": rows, "empty": "No backups ran in this period.",
             "cols": [["Machine", "text"], ["Job started", "time"], ["Result", "state"], ["Type", "text"], ["Took", "span"],
                      ["Read", "size"], ["New data", "size"], ["Job", "text"], ["Details", "text"]]}]  # fmt: skip


def _problems(c: dict) -> list[dict]:
    rows = [[m["run"]["started"], f"{m['name']}, {m['run']['title']}", "Backup", m["result"], m["error"]]
            for m in c["made"] if m["result"] in ("Failed", "Warning")]  # fmt: skip
    rows += [[r["started"], r["title"], KINDS[r["kind"]], r["what"], r["error"] or r["stats"].get("warning") or ""] for r in c["runs"]
             if r["kind"] != "backup" and r["status"] in ("failed", "warning") and c["want"] in r["title"].lower()]  # fmt: skip
    rows.sort(key=lambda x: -x[0])
    return [{"rows": rows, "empty": "Nothing went wrong in this period.",
             "cols": [["When", "time"], ["What", "text"], ["Kind", "text"], ["Result", "state"], ["Why", "text"]]}]  # fmt: skip


def _restores(c: dict) -> list[dict]:
    rows = [[r["started"], r["title"], KINDS[r["kind"]], r["user"], r["what"], r["took"], r["error"]] for r in c["runs"]
            if r["kind"] not in ("backup", "offsite", "maintenance") and c["want"] in r["title"].lower()]  # fmt: skip
    return [{"rows": rows, "empty": "No restores or checks ran in this period.",
             "cols": [["When", "time"], ["What", "text"], ["Kind", "text"], ["Started by", "text"], ["Result", "state"], ["Took", "span"],
                      ["Details", "text"]]}]  # fmt: skip


def _storage(c: dict) -> list[dict]:
    rows = []
    for r in c["facts"]["repos"]:
        if "error" in r:
            rows.append([r["name"], "Not available", None, None, None, r["error"]])
            continue
        tight = r["total"] and r["free"] < 0.05 * r["total"] or r["days"] is not None and r["days"] <= 30
        state = "Damaged files" if r["bad"] else "Nearly full" if tight else "OK"
        full = f"Full in about {r['days']} days at this pace" if r["days"] is not None else ""
        used = round(100 * (1 - r["free"] / r["total"])) if r["total"] else None
        rows.append([r["name"], state, r["free"], r["total"], used, full])
    out = [{"rows": rows, "empty": "There are no repositories yet.",
            "cols": [["Repository", "text"], ["State", "state"], ["Free", "size"], ["Size", "size"], ["Used, %", "num"],
                     ["Details", "text"]]}]  # fmt: skip
    if c["facts"]["remote"]:
        out.append({"title": "Offsite copies",
                    "cols": [["Copy of", "text"], ["State", "state"], ["Last finished", "time"], ["Free there", "size"],
                             ["Size there", "size"]],
                    "rows": [[r["name"], "Late" if r["late"] else "Running" if r["busy"] else "OK" if r["done"] else "Waiting", r["done"],
                              *(r["space"] or (None, None))[:2]] for r in c["facts"]["remote"]]})  # fmt: skip
    return out


def _audit(c: dict) -> list[dict]:
    db = c["engine"].db
    rows = db.q("SELECT ts,user,ip,action,detail FROM audit WHERE ts>=? AND ts<? ORDER BY id DESC LIMIT ?", c["start"], c["end"], MOST)
    ok = db.verify_audit()["ok"]
    says = "The log is complete and unchanged." if ok else "The log was changed or entries are missing. See Settings, Audit log."
    return [{"rows": [list(r.values()) for r in rows], "empty": "Nothing was recorded in this period.", "lines": [says],
             "cols": [["When", "time"], ["Who", "text"], ["From", "text"], ["What", "text"], ["Details", "text"]]}]  # fmt: skip


# ---------------------------------------------------------------------- how it looks


def say(kind: str, v) -> str:
    if v is None or v == "":
        return "Never" if kind == "time" and v is None else ""
    if kind == "time":
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(v))
    if kind == "size":
        return report.size(v) if v else "0"
    return report.span(v) if kind == "span" else str(v)


def between(r: dict) -> str:
    return f"{say('time', r['from'])} to {say('time', r['to'])}"


def shown(r: dict, most: int) -> dict:
    """The report with readable values, for the console and the page."""
    parts = []
    for p in r["parts"]:
        kinds = [k for _, k in p["cols"]]
        state = kinds.index("state") if "state" in kinds else None
        parts.append({**{k: p[k] for k in ("id", "title", "facts", "lines", "empty")}, "cols": [[n, k] for n, k in p["cols"]],
                      "rows": [[say(k, v) for k, v in zip(kinds, row, strict=True)] for row in p["rows"][:most]],
                      "tones": [TONES.get(row[state], "quiet") if state is not None else "" for row in p["rows"][:most]],
                      "count": len(p["rows"])})  # fmt: skip
    same = {k: r[k] for k in ("title", "server", "version", "by", "name")}
    return {**same, "made": say("time", r["made"]), "period": between(r), "parts": parts}


STYLE = """body{margin:2rem auto;padding:0 1.5rem;max-width:75rem;font:15px/1.5 "Segoe UI",Helvetica,Arial,sans-serif;color:#132625}
h1{font-size:1.7rem;margin:0}h2{font-size:1.2rem;margin:2rem 0 .5rem}.q{color:#50645f}p{margin:.2rem 0}
table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{text-align:left;padding:.35rem .8rem .35rem 0;border-bottom:1px solid #c6d2cf;vertical-align:top}
td{overflow-wrap:anywhere}th{color:#50645f}thead{display:table-header-group}tr{break-inside:avoid}
.n{text-align:right;white-space:nowrap}.t{white-space:nowrap}
.good{color:#1f7a4d}.warn{color:#9a5b00}.bad{color:#b3261e}.good,.warn,.bad{font-weight:600}
dl{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1.5rem;margin:.5rem 0}dt{color:#50645f}dd{margin:0;font-weight:600}
@page{size:landscape;margin:12mm}@media print{body{margin:0;padding:0;max-width:none}}"""


def page(r: dict) -> str:
    """One file without anything from outside, for a browser."""
    e, s = html.escape, shown(r, MOST)
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
           f"<title>{e(s['title'])}, {e(s['server'])}</title><style>{STYLE}</style></head><body><h1>{e(s['title'])}</h1>",
           f'<p class="q">{e(s["period"])}{", machines with " + e(repr(s["name"])) if s["name"] else ""}</p>',
           f'<p class="q">Made {e(s["made"])}{" by " + e(s["by"]) if s["by"] else ""} on {e(s["server"])}, '
           f"VMware Backup {e(s['version'])}</p>"]  # fmt: skip
    cls = {"num": "n", "size": "n", "span": "n", "time": "t"}
    for p in s["parts"]:
        out.append(f"<h2>{e(p['title'])}</h2>" + "".join(f"<p>{e(x)}</p>" for x in p["lines"]))
        if p["facts"]:
            out.append("<dl>" + "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in p["facts"]) + "</dl>")
        if p["rows"]:
            kinds = [cls.get(k, "") for _, k in p["cols"]]
            heads = "".join(f'<th class="{k}">{e(n)}</th>' for (n, _), k in zip(p["cols"], kinds, strict=True))
            out.append(f"<table><thead><tr>{heads}</tr></thead><tbody>")
            for row, tone in zip(p["rows"], p["tones"], strict=True):
                cells = [(v, tone if k == "state" else c) for v, (_, k), c in zip(row, p["cols"], kinds, strict=True)]
                out.append("<tr>" + "".join(f'<td class="{c}">{e(v)}</td>' for v, c in cells) + "</tr>")
            out.append("</tbody></table>")
            if p["count"] > len(p["rows"]):
                out.append(f"<p>And {p['count'] - len(p['rows'])} more. Choose a shorter period to see them.</p>")
        elif p["cols"]:
            out.append(f"<p>{e(p['empty'])}</p>")
    return "".join(out) + "</body></html>"


def text(r: dict) -> str:
    """CSV. Every table has its name above it, with an empty line between two."""
    def safe(v):  # a spreadsheet would run a name that starts like a formula
        return f"'{v}" if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v

    def cell(kind, v):
        return "" if v is None else say("time", v) if kind == "time" else round(v) if kind in ("size", "span") else safe(v)

    out = io.StringIO()
    w = csv.writer(out)
    for i, p in enumerate(r["parts"]):
        if len(r["parts"]) > 1:
            w.writerows([[]] * bool(i) + [[p["title"]]])
        w.writerows([safe(k), safe(v)] for k, v in p["facts"])
        w.writerows([safe(x.removeprefix("- "))] for x in p["lines"])
        if p["cols"]:
            w.writerow([n + {"size": ", bytes", "span": ", seconds"}.get(k, "") for n, k in p["cols"]])
            w.writerows([cell(k, v) for (_, k), v in zip(p["cols"], row, strict=True)] for row in p["rows"][:MOST])
    return out.getvalue()


# ---------------------------------------------------------------------- a workbook

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
# The looks of a cell, by number: plain, heading, date, one decimal, hours and minutes, whole number, good, warn, bad.
STYLES = (f'{HEAD}<styleSheet xmlns="{MAIN}"><numFmts count="3"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd\\ hh:mm"/>'
          '<numFmt numFmtId="165" formatCode="#,##0.0"/><numFmt numFmtId="166" formatCode="[h]:mm:ss"/></numFmts>'
          '<fonts count="5"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font>'
          + "".join(f'<font><b/><sz val="11"/><color rgb="FF{c}"/><name val="Calibri"/></font>' for c in ("1F7A4D", "9A5B00", "B3261E"))
          + '</fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
          '<fill><patternFill patternType="gray125"/></fill></fills>'
          '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="9">'
          + "".join(f'<xf numFmtId="{n}" fontId="{f}" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>'
                    for n, f in ((0, 0), (0, 1), (164, 0), (165, 0), (166, 0), (3, 0), (0, 2), (0, 3), (0, 4)))
          + '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')  # fmt: skip


def _words(v: str, look: int = 0) -> str:
    clean = re.sub("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "?", v)[:32000]
    return f'<c s="{look}" t="inlineStr"><is><t xml:space="preserve">{html.escape(clean, quote=False)}</t></is></c>'


def _cell(kind: str, v) -> str:
    if v is None or v == "":
        return _words("Never") if kind == "time" else "<c/>"
    if kind == "time":  # days since 1899-12-30, by the server's clock
        return f'<c s="2"><v>{(datetime.fromtimestamp(v) - datetime(1899, 12, 30)).total_seconds() / 86400:.6f}</v></c>'
    if kind == "size":
        return f'<c s="3"><v>{v / 1e9:.4f}</v></c>'
    if kind == "span":
        return f'<c s="4"><v>{v / 86400:.8f}</v></c>'
    if kind == "num":
        return f'<c s="5"><v>{v}</v></c>'
    return _words(str(v), {"good": 6, "warn": 7, "bad": 8}.get(TONES.get(v, ""), 0) if kind == "state" else 0)


def _sheet(p: dict, intro: list[list[str]]) -> str:
    top = [f"<row>{''.join(_words(x, 0 if i else 1) for i, x in enumerate(r))}</row>" for r in intro]
    top += [f"<row>{_words(k)}{_words(v, 1)}</row>" for k, v in p["facts"]] + [f"<row>{_words(x)}</row>" for x in p["lines"]]
    view, rows, filt = "", [], ""
    widths = [34, 34] if not p["cols"] else [{"text": 34, "time": 17, "state": 15}.get(k, 14) for _, k in p["cols"]]
    if p["cols"]:
        at, last = len(top) + 1, chr(64 + len(p["cols"]))
        rows = ["<row>" + "".join(_words(n + (", GB" if k == "size" else ""), 1) for n, k in p["cols"]) + "</row>"]
        rows += ["<row>" + "".join(_cell(k, v) for (_, k), v in zip(p["cols"], r, strict=True)) + "</row>" for r in p["rows"][:MOST]]
        view = f'<pane ySplit="{at}" topLeftCell="A{at + 1}" activePane="bottomLeft" state="frozen"/>'
        filt = f'<autoFilter ref="A{at}:{last}{at + len(rows) - 1}"/>'
    cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths, 1))
    return (f'{HEAD}<worksheet xmlns="{MAIN}"><sheetViews><sheetView workbookViewId="0">{view}</sheetView></sheetViews><cols>{cols}</cols>'
            f"<sheetData>{''.join(top + rows)}</sheetData>{filt}</worksheet>")  # fmt: skip


def workbook(r: dict) -> bytes:
    """An Excel file with a sheet for every part. Text stays text there, so a name cannot turn into a formula."""
    names, sheets, rels = [p["title"] for p in r["parts"]], [], "http://schemas.openxmlformats.org/package/2006/relationships"
    about = [["Backup report"], ["Period", between(r)], ["Made", say("time", r["made"])], ["Server", r["server"]]]
    about += [["Machines with", r["name"]]] if r["name"] else []
    for i, p in enumerate(r["parts"]):
        sheets.append(_sheet(p, [] if i else about))
    n = range(1, len(sheets) + 1)
    office = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    files = {
        "[Content_Types].xml": f'{HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{office}.sheet.main+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{office}.styles+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{office}.worksheet+xml"/>' for i in n) + "</Types>",
        "_rels/.rels": f'{HEAD}<Relationships xmlns="{rels}">'
        f'<Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'{HEAD}<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
        + "".join(f'<sheet name="{html.escape(x)}" sheetId="{i}" r:id="rId{i}"/>' for i, x in enumerate(names, 1)) + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f'{HEAD}<Relationships xmlns="{rels}">'
        + "".join(f'<Relationship Id="rId{i}" Type="{REL}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in n)
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="{REL}/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": STYLES,
        **{f"xl/worksheets/sheet{i}.xml": s for i, s in enumerate(sheets, 1)},
    }  # fmt: skip
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
    return out.getvalue()


FILES = {
    "html": (lambda r: page(r).encode(), "text/html; charset=utf-8"),
    "xlsx": (workbook, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "csv": (lambda r: text(r).encode("utf-8-sig"), "text/csv; charset=utf-8"),
}
