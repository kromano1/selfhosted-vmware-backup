"""How busy the machine is that this server runs on: processor, memory, network and disks, now and over the last month.

Everything comes from /proc, which any program may read, so nothing has to be installed and nothing runs as root.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
import traceback
from collections import deque
from pathlib import Path

from . import alerts

EVERY = 5  # seconds between two looks
KEEP = 31 * 86400
SPANS = {"live": (600, 0), "hour": (3600, 60), "day": (86400, 360), "week": (7 * 86400, 1800), "month": (30 * 86400, 7200)}  # and step
DISK = re.compile(r"(sd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+)")
VALUES = ("cpu", "peak", "mem", "rx", "tx", "rd", "wr")
BUSY, SHORT = 90, 0.1  # percent of the processors in use, and the part of the memory or a disk that is still free


def gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


def ram(n: float) -> str:
    """As vCenter counts it."""
    return f"{n / 2**30:.1f} GB".replace(".0 ", " ")


class Machine:
    def __init__(self, engine, state: Path, proc: Path = Path("/proc"), net: Path = Path("/sys/class/net")):
        self.engine, self.db, self.state, self.proc, self.net = engine, engine.db, state, proc, net
        self.live: deque[dict] = deque(maxlen=SPANS["live"][0] // EVERY)
        self._last: dict | None = None
        self._minute: list[dict] = []
        self._pruned = 0.0
        self._scarce = 0.0  # since when the memory has been short

    # ------------------------------------------------------------------ reading

    def _count(self) -> dict:
        """The counters of the kernel, which only ever go up."""
        cpu = [int(x) for x in (self.proc / "stat").read_text().split("\n", 1)[0].split()[1:9]]
        rows = [ln.split(":") for ln in (self.proc / "meminfo").read_text().splitlines() if ":" in ln]
        mem = {k: int(v.split()[0]) * 1024 for k, v in rows}
        cards = {}
        for ln in (self.proc / "net/dev").read_text().splitlines()[2:]:
            name, _, rest = ln.partition(":")
            f = rest.split()
            cards[name.strip()] = (int(f[0]), int(f[8]))
        real = [n for n in cards if (self.net / n / "device").exists()] or [n for n in cards if n != "lo"]
        disks = {}
        for ln in (self.proc / "diskstats").read_text().splitlines():
            f = ln.split()
            if DISK.fullmatch(f[2]):
                disks[f[2]] = (int(f[5]) * 512, int(f[9]) * 512)
        return {
            "at": time.monotonic(), "all": sum(cpu), "idle": cpu[3] + cpu[4], "total": mem["MemTotal"], "own": self._own(),
            "mem": mem["MemTotal"] - mem["MemAvailable"], "net": {n: cards[n] for n in real}, "disks": disks,
        }  # fmt: skip

    def _own(self) -> dict:
        """Processor time and memory of this program and what it started."""
        out, me = {}, os.getuid()
        for p in self.proc.iterdir():
            if not p.name.isdigit():
                continue
            try:
                if p.stat().st_uid != me:
                    continue
                f = (p / "stat").read_text().rsplit(")", 1)[1].split()
                m = (p / "statm").read_text().split()
                out[p.name] = (int(f[11]) + int(f[12]), (int(m[1]) - int(m[2])) * os.sysconf("SC_PAGE_SIZE"))
            except (OSError, IndexError, ValueError):  # it has just ended
                continue
        return out

    def look(self, now: float) -> dict | None:
        """One measurement, as the change since the one before."""
        a, b = self._last, self._count()
        self._last = b
        if not a or b["at"] <= a["at"] or b["all"] <= a["all"]:
            return None
        secs, ticks = b["at"] - a["at"], b["all"] - a["all"]

        def rate(what: str, i: int) -> float:  # a card or disk that came or went in between does not count
            return sum(max(0, v[i] - a[what][k][i]) for k, v in b[what].items() if k in a[what]) / secs

        cpu = min(100.0, max(0.0, 100 * (1 - (b["idle"] - a["idle"]) / ticks)))
        own = sum(max(0, v[0] - a["own"][k][0]) for k, v in b["own"].items() if k in a["own"])
        x = {
            "ts": now, "cpu": cpu, "peak": cpu, "mem": b["mem"], "total": b["total"],
            "rx": rate("net", 0), "tx": rate("net", 1), "rd": rate("disks", 0), "wr": rate("disks", 1),
            "own_cpu": min(cpu, 100 * own / ticks), "own_mem": sum(v[1] for v in b["own"].values()),
        }  # fmt: skip
        self.live.append(x)
        return x

    def keep(self, x: dict) -> None:
        """The average of every minute goes into the database."""
        m = self._minute
        if m and int(m[0]["ts"] // 60) != int(x["ts"] // 60):
            avg = {k: sum(i[k] for i in m) / len(m) for k in VALUES}
            avg["peak"] = max(i["cpu"] for i in m)
            self.db.x(f"INSERT OR REPLACE INTO load(ts,{','.join(VALUES)}) VALUES(?,?,?,?,?,?,?,?)",  # noqa: S608 # nosec B608 - fixed names
                      int(m[0]["ts"] // 60) * 60, *(round(avg[k], 1) for k in VALUES))  # fmt: skip
            m.clear()
            if x["ts"] - self._pruned > 3600:
                self._pruned = x["ts"]
                self.db.x("DELETE FROM load WHERE ts<?", x["ts"] - KEEP)
        m.append(x)

    def run(self, stop: threading.Event) -> None:
        said = 0.0
        while not stop.wait(EVERY):
            try:
                now = time.time()
                if x := self.look(now):
                    self.keep(x)
                    self.warn(x, now)
            except Exception:  # noqa: BLE001 - a number that cannot be read must not end the measuring
                if time.monotonic() - said > 3600:
                    said = time.monotonic()
                    traceback.print_exc()

    def start(self) -> None:
        threading.Thread(target=self.run, args=(self.engine.stop,), daemon=True, name="machine").start()

    # ------------------------------------------------------------------ what it means

    def disks(self) -> list[dict]:
        """This server's own disks. Repositories have a page of their own."""
        out, seen = [], set()
        for path, name in ((Path("/"), "System disk"), (self.state, "Disk with the index")):
            try:
                dev, u = os.stat(path).st_dev, shutil.disk_usage(path)
            except OSError:
                continue
            if dev not in seen and u.total:
                seen.add(dev)
                out.append({"name": name, "free": u.free, "total": u.total, "low": u.free < SHORT * u.total})
        return out

    def warn(self, x: dict, now: float) -> None:
        """Tell people once when a disk or the memory runs out, and once when that is over."""
        told = self.db.setting("machine_told", {})
        self._scarce = 0.0 if x["total"] - x["mem"] >= SHORT * x["total"] else self._scarce or now
        found = {"memory": ("memory is short", f"Only {ram(x['total'] - x['mem'])} of {ram(x['total'])} has been free for ten minutes.")} \
            if self._scarce and now - self._scarce >= 600 else {}  # fmt: skip
        room = {"memory": (ram(x["total"] - x["mem"]), ram(x["total"]))}
        for d in self.disks():
            room[d["name"]] = gb(d["free"]), gb(d["total"])
            # Once it was low it has to be clearly better, or every deleted file would send two messages.
            if d["free"] < (0.15 if d["name"] in told else SHORT) * d["total"]:
                found[d["name"]] = (f"{d['name'].lower()} is nearly full", f"{gb(d['free'])} of {gb(d['total'])} is free. "
                                    "A full disk stops backups and this server. Make the disk larger, or remove what does not belong here.")
        new = {k: v[0] for k, v in found.items()}
        if new.keys() == told.keys():
            return
        self.db.set_setting("machine_told", new)

        def tiles(k: str) -> list:
            return [[room[k][0], "Free now"], [room[k][1], "Size"]] if k in room else []

        def steps(k: str) -> list:
            more = ["Give the VM of the backup server more memory in vCenter.", "Or back up fewer machines at the same time in your jobs."]
            disk = ["Make the disk of the backup server larger in vCenter, or remove what does not belong there."]
            return [*(more if k == "memory" else disk), "Server resources in the console shows how it went over time."]

        bad = {"memory": "Backups become slow or fail when it runs out."}
        todo = [alerts.message(f"The backup server's {t}", "warning", [why], key=f"vmbackup machine {k}", mail={
                    "verdict": bad.get(k, "A full disk stops backups and this server."), "tiles": tiles(k), "steps": steps(k)})
                for k, (t, why) in found.items() if k not in told]  # fmt: skip
        todo += [alerts.message(f"Over: the backup server's {t}", "recovered", ["There is enough again."], key=f"vmbackup machine {k}",
                                mail={"verdict": "There is enough again.", "tiles": tiles(k)})
                 for k, t in told.items() if k not in new]  # fmt: skip

        def go() -> None:
            for m in todo:
                for r in alerts.send(self.db, m, "warning"):
                    if r["error"]:
                        print(f"The alert to {r['name']} was not sent. {r['error']}", flush=True)

        threading.Thread(target=go, daemon=True, name="machine alert").start()

    def advice(self, now: float) -> list[dict]:
        """What would help, in the order in which it matters."""
        out, cores = [], os.cpu_count() or 1
        for d in self.disks():
            if d["low"]:
                out.append({"bad": True, "what": f"The {d['name'].lower()} is nearly full.",
                            "why": f"{gb(d['free'])} of {gb(d['total'])} is free. A full disk stops backups and this server."})  # fmt: skip
        week = now - 7 * 86400
        total = self.live[-1]["total"] if self.live else 0
        n = self.db.one("SELECT COUNT(*) n, COALESCE(SUM(cpu>=?),0) c, COALESCE(SUM(mem>?),0) m FROM load WHERE ts>?",
                        BUSY, (1 - SHORT) * total, week)  # fmt: skip
        if total and n["m"] >= 10:
            out.append({"bad": True, "what": "Memory was short.",
                        "why": f"Less than a tenth was free for {n['m']} minutes in the last 7 days. This server has {ram(total)}. "
                        "More memory keeps it from slowing down or stopping."})  # fmt: skip
        if n["c"] >= 30:
            out.append({"bad": False, "what": "The processor was the limit.",
                        "why": f"It was fully used for {n['c']} minutes in the last 7 days. This server has {cores} "
                        f"vCPU{'' if cores == 1 else 's'}. With more of them, backups finish sooner."})  # fmt: skip
        if not out and n["n"] >= 1440:
            out.append({"good": True, "what": "This server is large enough.",
                        "why": "In the last 7 days it had processor time, memory and disk to spare."})  # fmt: skip
        return out

    def report(self, span: str) -> dict:
        now = time.time()
        length, step = SPANS[span]
        since = now - length
        if span == "live":
            points = [{k: round(x[k], 1) for k in ("ts", *VALUES)} for x in list(self.live) if x["ts"] > since]
        else:
            avg = ",".join(f"{'MAX' if k == 'peak' else 'AVG'}({k}) {k}" for k in VALUES)
            points = self.db.q(f"SELECT CAST(ts/{step} AS INT)*{step} ts,{avg} FROM load WHERE ts>? GROUP BY 1 ORDER BY 1", since)  # noqa: S608 # nosec B608
        ran = self.db.q("SELECT title,started,ended FROM runs WHERE started IS NOT NULL AND status!='queued' AND COALESCE(ended,?)>? "
                        "ORDER BY started DESC LIMIT 400", now, since)  # fmt: skip
        x = self.live[-1] if self.live else None
        osname = re.search(r'^PRETTY_NAME="?([^"\n]+)', _read("/etc/os-release"), re.M)
        up = _read(self.proc / "uptime").split()
        return {
            "now": now, "since": since, "step": step or EVERY, "points": points,
            "ran": [[r["title"], r["started"], r["ended"]] for r in ran],
            "last": x and {k: round(v, 1) for k, v in x.items()}, "disks": self.disks(), "advice": self.advice(now),
            "cores": os.cpu_count() or 1, "load": float((_read(self.proc / "loadavg").split() or ["0"])[0]),
            "up": now - float(up[0]) if up else None, "os": osname[1] if osname else "", "kvm": os.access("/dev/kvm", os.R_OK | os.W_OK),
        }  # fmt: skip


def _read(path: str | Path) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""
