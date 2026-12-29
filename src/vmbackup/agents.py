"""Server side of the guest agent, for disks that vSphere snapshots cannot capture.

An agent authenticates with its own token and can only ever see its own restore points. It sends
the SHA-256 of every block; the server keeps the previous list, so only changed blocks travel.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time

from . import naspower
from .policy import next_run
from .repository import BLOCK_SIZE, HOLE, BlockMap, DiskReader, Session

IDLE = 15 * 60
MAX_VOLUME = 64 << 40


class AgentError(Exception):
    pass


class AgentHub:
    def __init__(self, engine):
        self.engine = engine
        self.open: dict[int, dict] = {}
        self.m = threading.RLock()
        self.readers: dict[tuple, DiskReader] = {}

    # ------------------------------------------------------------------ identity

    def create(self, name: str, repo: int, spec: dict) -> tuple[int, str]:
        token = "vba_" + secrets.token_urlsafe(32)
        aid = self.engine.db.x(
            "INSERT INTO agents(name,token,repo,spec,next_run) VALUES(?,?,?,?,?)",
            name, hashlib.sha256(token.encode()).digest(), repo, json.dumps(spec),
            next_run(spec.get("schedule", {}), time.time()),
        )  # fmt: skip
        return aid, token

    def identify(self, token: str) -> dict:
        r = self.engine.db.one("SELECT * FROM agents WHERE token=?", hashlib.sha256(token.encode()).digest())
        if not r or not token.startswith("vba_"):
            raise AgentError("Unknown agent")
        return r

    @staticmethod
    def key(agent: dict) -> str:
        return f"agent-{agent['id']}"

    def poll(self, agent: dict, info: dict) -> dict:
        now = time.time()
        due = agent["pending"] or (agent["next_run"] and agent["next_run"] <= now)
        due = due and not naspower.repo_off(self.engine.db, agent["repo"])  # then it starts when the NAS is back
        spec = json.loads(agent["spec"])
        nxt = next_run(spec.get("schedule", {}), now) if due else agent["next_run"]
        self.engine.db.x("UPDATE agents SET seen=?, info=?, next_run=?, pending=CASE WHEN ? THEN 0 ELSE pending END WHERE id=?",
                         now, json.dumps(info)[:20000], nxt, bool(due), agent["id"])  # fmt: skip
        return {"backup": bool(due), "volumes": spec.get("volumes", [])}

    # ------------------------------------------------------------------ backup

    def begin(self, agent: dict, info: dict) -> dict:
        vols = info.get("volumes") or []
        if not 1 <= len(vols) <= 64:
            raise AgentError("Choose between 1 and 64 volumes")
        with self.m:
            for rid, s in list(self.open.items()):
                if s["agent"] == agent["id"]:
                    self.finish(agent, rid, "The agent started again before this backup finished")
            repo = self.engine.repo(agent["repo"])
            prev = [p for p in repo.list_points(self.key(agent)) if p["kind"] == "volumes"]
            old = {(d["uuid"], d["capacity"]): d for d in prev[-1]["disks"]} if prev else {}
            run = self.engine.external_run("backup", f"Agent: {agent['name']}", "agent")
            sess = Session(repo)
            sess.__enter__()
            disks = []
            for i, v in enumerate(vols):
                size = int(v["size"])
                if not 0 < size <= MAX_VOLUME:
                    raise AgentError("Invalid volume size")
                o = old.get((str(v["id"])[:200], size))
                disks.append({
                    "label": str(v.get("name") or v["id"])[:200], "uuid": str(v["id"])[:200], "capacity": size, "key": i,
                    "old_map": BlockMap.load(repo, o) if o else None, "got": {},
                    "old_sums": BlockMap.load(repo, {**o, "segments": o["sums"]}) if o else None,
                })  # fmt: skip
            self.open[run.id] = {
                "agent": agent["id"], "run": run, "repo": repo, "sess": sess, "disks": disks, "at": time.monotonic(),
                "started": time.time(), "info": info, "m": threading.Lock(), "name": agent["name"],
            }  # fmt: skip
            return {"run": run.id, "block": BLOCK_SIZE, "volumes": [{"known": d["old_sums"] is not None} for d in disks]}

    def _session(self, agent: dict, rid: int) -> dict:
        s = self.open.get(rid)
        if not s or s["agent"] != agent["id"]:
            raise AgentError("That backup is not open")
        s["at"] = time.monotonic()
        return s

    def _going(self, agent: dict, rid: int) -> dict:
        """The backup, unless somebody cancelled it in the console, which is how the agent hears of that."""
        s = self._session(agent, rid)
        if s["run"].cancel.is_set():
            self.finish(agent, rid, "Cancelled")
            raise AgentError("This backup was cancelled in the console")
        return s

    def sums(self, agent: dict, rid: int, vol: int) -> bytes:
        d = self._going(agent, rid)["disks"][vol]
        return bytes(d["old_sums"].ids) if d["old_sums"] else b""

    def put(self, agent: dict, rid: int, vol: int, n: int, data: bytes) -> None:
        s = self._going(agent, rid)
        d = s["disks"][vol]
        want = min(BLOCK_SIZE, d["capacity"] - n * BLOCK_SIZE)
        if n < 0 or want <= 0 or len(data) != want:
            raise AgentError("Block has the wrong size")
        cid = s["sess"].add(data)
        with s["m"]:
            d["got"][n] = (hashlib.sha256(data).digest(), cid)
        s["run"].bump(read=want, done=want)

    def seal(self, agent: dict, rid: int, vol: int, sums: bytes) -> None:
        """Accept the final hash list, and check that every block it names is really stored."""
        s = self._going(agent, rid)
        d = s["disks"][vol]
        m, sm = BlockMap(d["capacity"]), BlockMap(d["capacity"], bytearray(sums))
        if len(sums) != 32 * m.blocks:
            raise AgentError("Hash list has the wrong length")
        for i in range(m.blocks):
            h = sm[i]
            if h == HOLE:
                continue
            got = d["got"].get(i)
            if got and got[0] == h:
                m[i] = got[1]
            elif d["old_sums"] and d["old_sums"][i] == h:
                m[i] = d["old_map"][i]
            else:
                raise AgentError(f"Block {i} was never received")
        d["segments"], d["sums"] = m.save(s["sess"]), sm.save(s["sess"])

    def finish(self, agent: dict, rid: int, error: str = "", consistency: str = "crash") -> None:
        with self.m:
            s = self._session(agent, rid)
            del self.open[rid]
        run, sess, repo = s["run"], s["sess"], s["repo"]
        try:
            if not error and any("segments" not in d for d in s["disks"]):
                error = "The agent did not send every volume"
            if error:
                sess.__exit__(RuntimeError, None, None)
            else:
                sess.flush()
                key = self.key(agent)
                pid = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(s["started"])) + "-" + secrets.token_hex(3)
                spec = json.loads(agent["spec"])
                days = int(spec.get("immutable_days", 0))
                repo.save_point({
                    "id": pid, "vm_key": key, "vm_name": s["name"], "kind": "volumes", "created": s["started"],
                    "consistency": consistency if consistency in ("application", "filesystem") else "crash",
                    "guest": str(s["info"].get("os", ""))[:200], "job": key, "job_name": f"Agent: {s['name']}",
                    "stored": sess.stored, "seconds": round(time.time() - s["started"], 1),
                    "incremental": any(d["old_map"] for d in s["disks"]), "config": {},
                    "immutable_until": time.time() + days * 86400 if days else 0,
                    "disks": [
                        {k: d[k] for k in ("label", "uuid", "capacity", "key", "segments", "sums")} for d in s["disks"]
                    ],
                })  # fmt: skip
                run.bump(stored=sess.stored)
                sess.__exit__(None, None, None)
                run.log(f"Saved {pid} ({sess.stored / 1e6:.1f} MB new)")
                self.engine._apply_retention(run, agent["repo"], key, key, spec.get("retention", {"last": 14}))
        except Exception as e:  # noqa: BLE001 - recorded on the run
            error = str(e)
        if error:
            run.log(error, "error")
        self.engine.finish_run(run, "backup", f"Agent: {s['name']}", error)

    def reap(self) -> None:
        for rid, s in list(self.open.items()):
            if time.monotonic() - s["at"] > IDLE:
                a = self.engine.db.one("SELECT * FROM agents WHERE id=?", s["agent"]) or {"id": s["agent"], "spec": "{}"}
                self.finish(a, rid, "The agent stopped responding")

    # ------------------------------------------------------------------ restore

    def points(self, agent: dict) -> list[dict]:
        pts = [p for p in self.engine.points(agent["repo"]) if p["vm_key"] == self.key(agent)]
        return [{"id": p["id"], "created": p["created"], "volumes": p["disks"]} for p in pts]

    def block(self, agent: dict, pid: str, vol: int, n: int) -> bytes:
        k = (agent["id"], pid, vol)
        with self.m:
            r = self.readers.get(k)
            if r is None:
                repo = self.engine.repo(agent["repo"])
                r = DiskReader(repo, repo.load_point(self.key(agent), pid)["disks"][vol])
                if len(self.readers) > 8:
                    self.readers.pop(next(iter(self.readers)))
                self.readers[k] = r
        if not 0 <= n < r.map.blocks:
            raise AgentError("No such block")
        return r.block(n) or b""
