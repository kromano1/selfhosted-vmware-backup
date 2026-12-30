"""Which internet line is in use, so that an offsite copy can stay off a second one.

A router that switches to a second line gives this server another public address, mostly of another provider. That is all there is to
see from here, and it is enough: whatever is not the main line counts as another one. If it cannot be found out, that counts as another
one too, because the second line is often the one that costs money. Nothing is asked before somebody turns this on.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request

from . import alerts, letter

MAIN = "line"  # how the main line is recognized, what is known about it, and how often to look
WAYS = ("provider", "name", "second", "address")  # its provider, a dynamic DNS name, all but the second line, its address
ADDRESS = ("https://1.1.1.1/cdn-cgi/trace", "https://api.ipify.org")  # who tells this server its public address
PROVIDER = "https://ipinfo.io/{}/json"  # and to which provider an address belongs. Asked only when the address has changed
ACCOUNT = "https://api.ipinfo.io/lite/{}"  # the same for somebody with a token
BUSY, IDLE = 20, 60  # seconds between two looks, with and without a copy that is running
STEADY = 120  # the main line has to be back for this long. A line that comes and goes would start and stop a copy all the time
PATIENCE = 180  # without an answer for this long, it is not the main line


NOT_SAID = "ipinfo.io did not say to which provider {} belongs. Try again later, or recognize the line by its address."


class LineError(Exception):
    pass


def _resolve(host: str) -> set[str]:
    try:
        return {a[4][0] for a in socket.getaddrinfo(host, None, socket.AF_INET)}
    except OSError:
        return set()


def _get(url: str, token: str = "") -> str:
    head = {"User-Agent": "VMware-Backup", "Accept": "application/json, text/plain"}
    if token:
        head["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=head)  # noqa: S310
    with urllib.request.urlopen(req, timeout=6) as r:  # noqa: S310 # nosec B310 - only the addresses above
        return r.read(20_000).decode("utf-8", "replace")


class Line:
    def __init__(self, db):
        self.db = db
        self.ip = self.name = ""
        self.asn = ""
        self._looking = threading.Lock()
        self._tried = self._answer = self._back = None  # when it was last looked, last answered, and since when the main line is back
        self._good: bool | None = None  # None: it cannot be told
        self._away = False

    def main(self) -> dict:
        return {"by": "provider", "ip": "", "asn": "", "name": "", **(self.db.setting(MAIN) or {})}

    # ------------------------------------------------------------------ finding out

    def _address(self) -> str:
        for url in ADDRESS:
            try:
                text = _get(url)
                found = re.search(r"^ip=(\S+)$", text, re.M)
                ip = ipaddress.ip_address(found[1] if found else text.strip())
                if ip.is_global:
                    return str(ip)
            except (OSError, ValueError):
                continue
        return ""

    def token(self) -> str:
        try:
            return self.db.unseal(bytes.fromhex(self.main().get("token", "")), "line") if self.main().get("token") else ""
        except Exception:  # noqa: BLE001 - from the settings of another server. It works without one too
            return ""

    def _account(self, ip: str, token: str) -> tuple[str, str]:
        d = json.loads(_get(ACCOUNT.format(ip), token))
        return str(d.get("asn") or ""), str(d.get("as_name") or "").strip()[:100]

    def _provider(self, ip: str) -> tuple[str, str]:
        if token := self.token():
            try:
                asn, name = self._account(ip, token)
                if re.fullmatch(r"AS\d+", asn):
                    return asn, name
            except (OSError, ValueError, AttributeError):
                pass  # then without it
        try:
            d = json.loads(_get(PROVIDER.format(ip)))
            asn, _, name = str(d.get("org") or "").partition(" ")
        except (OSError, ValueError, AttributeError):
            return "", ""
        return (asn, name.strip()[:100]) if re.fullmatch(r"AS\d+", asn) else ("", "")

    def look(self) -> None:
        """Ask now. Takes a few seconds, more if nobody answers."""
        with self._looking:
            now = time.monotonic()
            ip, main = self._address(), self.main()
            self._tried = now
            if not ip:
                return
            if ip != self.ip or not self.asn:
                known = ip == main["ip"] and main["asn"]
                self.asn, self.name = (main["asn"], main["name"]) if known else self._provider(ip)
                if ip != self.ip:
                    print(f"The internet line in use has the address {ip}{f', {self.name}' if self.name else ''}", flush=True)
                self.ip = ip
            self._answer = now
            if self.db.setting(MAIN):
                self._judge(main, now)

    def _is_main(self, main: dict) -> bool | None:
        by = main["by"]
        if by == "second":
            return self.asn != main["second"] if self.asn else None
        if by == "name":
            found = _resolve(main["host"])
            return self.ip in found if found else self.ip == main["ip"] or None
        if self.ip == main["ip"]:
            return True
        if by == "address":
            return False
        return self.asn == main["asn"] if self.asn else None

    def _judge(self, main: dict, now: float) -> None:
        good = self._is_main(main)
        if good and self._away:
            self._back, self._away = now, False
        elif good is False or (good is None and main.get("lost") != "go"):
            self._away = True
        self._good = good
        if good and (self.ip, self.asn or main["asn"]) != (main["ip"], main["asn"]):  # knowing the new address saves asking next time
            new = {"ip": self.ip} | ({"asn": self.asn, "name": self.name} if self.asn else {})
            self.db.set_setting(MAIN, {**main, **new})

    def fresh(self, age: float = 30) -> None:
        if self._tried is None or time.monotonic() - self._tried > age:
            self.look()

    def _known(self) -> None:
        if self._answer is None or self._answer != self._tried:
            raise LineError("This server cannot find out its public address, so it would not notice another line. "
                            "Does the firewall let it reach 1.1.1.1 or api.ipify.org?")  # fmt: skip

    def learn(self, by: str = "") -> None:
        """The line in use now is the main one."""
        self.look()
        self._known()
        main = self.main()
        by = by or main["by"]
        if by == "provider" and not self.asn:
            raise LineError(NOT_SAID.format(self.ip))
        self.db.set_setting(MAIN, {**main, "by": by, "ip": self.ip, "asn": self.asn, "name": self.name, "at": time.time()})
        self._good, self._back, self._away = True, None, False

    def configure(self, given: dict, now_main: bool) -> None:
        """Everything that can be chosen, checked before it is kept."""
        old = self.main()
        new = {**old, **{k: given[k] for k in ("by", "busy", "idle", "steady", "lost", "alert")}}
        if given["token"]:
            try:
                fine = re.fullmatch(r"AS\d+", self._account("1.1.1.1", given["token"])[0])
            except (OSError, ValueError, AttributeError):
                fine = None
            if not fine:
                raise LineError("ipinfo.io did not accept this token. Copy it once more, or leave it empty: it works without one.")
            new["token"] = self.db.seal(given["token"], "line").hex()
        elif given["forget"]:
            new.pop("token", None)
        if new["by"] == "name":
            new["host"] = given["host"].strip().rstrip(".").lower()
            if not re.fullmatch(r"(?=.{4,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", new["host"]):
                raise LineError("Enter the whole dynamic DNS name of your main line, such as home.example.com")
            if not _resolve(new["host"]):
                raise LineError(f"No address was found for {new['host']}. Check the name.")
        if new["by"] == "second":
            text = given["second"].strip()
            if re.fullmatch(r"(AS)?\d{1,10}", text, re.I):
                asn, name = f"AS{text.upper().removeprefix('AS')}", ""
            else:
                try:
                    asn, name = self._provider(str(ipaddress.ip_address(text)))
                except ValueError:
                    raise LineError("Enter a public address of the second line, or the AS number of its provider, "
                                    "such as AS21928") from None
                if not asn:
                    raise LineError(NOT_SAID.format(text))
            new |= {"second": asn, "second_name": name or (old.get("second_name", "") if old.get("second") == asn else "")}
        self.look()
        self._known()
        if new["by"] in ("provider", "address") and (now_main or not old["ip"]):
            if new["by"] == "provider" and not self.asn:
                raise LineError(NOT_SAID.format(self.ip))
            new |= {"ip": self.ip, "asn": self.asn, "name": self.name, "at": time.time()}
        elif new["by"] == "provider" and not new["asn"]:
            new["asn"], new["name"] = self._provider(new["ip"])
            if not new["asn"]:
                raise LineError(NOT_SAID.format(new["ip"]))
        self.db.set_setting(MAIN, new)
        self._good, self._back, self._away = None, None, False
        self._judge(self.main(), time.monotonic())

    # ------------------------------------------------------------------ what it means

    def every(self, copying: bool) -> int:
        """How often to look, in seconds."""
        main = self.main()
        return main.get("busy", BUSY) if copying else main.get("idle", IDLE)

    def _lost(self) -> bool:
        return self._answer is None or time.monotonic() - self._answer > max(PATIENCE, 3 * self.every(False))

    def _waits(self) -> bool:
        """The main line is back, but not for long enough yet."""
        return self._back is not None and time.monotonic() - self._back < self.main().get("steady", STEADY)

    def second(self) -> bool:
        """Whether something else than the main line is in use, as far as anybody knows."""
        if not self.db.setting(MAIN):
            return False
        if self._lost() or self._good is None:
            return self.main().get("lost") != "go"
        return not self._good or self._waits()

    def about(self) -> dict:
        """For the console. "steady" says that the main line is back, but not for long enough."""
        main = self.main()
        lost = self._lost()
        name = {"name": main.get("host"), "second": main["name"] or "any but the second"}.get(main["by"]) or main["name"] or main["ip"]
        return {"second": self.second(), "main": name, "now": "" if lost else self.name or self.ip,
                "lost": lost or (self._good is None and bool(self.db.setting(MAIN))),
                "steady": bool(not lost and self._good and self._waits())}  # fmt: skip

    def tell(self) -> None:
        """One alert when the line changes, and one when the main one is back, if somebody wants that."""
        main, x = self.main(), self.about()
        told = bool(self.db.setting("line_told"))
        if not main.get("alert") or x["lost"] or told == x["second"]:
            return
        self.db.set_setting("line_told", x["second"])
        if x["second"]:
            m = alerts.message("The internet runs over the second line", "warning",
                               [f"It is {x['now']} now, instead of {x['main']}. Offsite copies do what you chose for this."],
                               key="vmbackup line", mail={
                                   "verdict": "Your main line seems to be down, and the router switched over.",
                                   "facts": [["Line now", x["now"]], ["Main line", x["main"]], ["Noticed", letter.when(time.time())],
                                             ["Offsite copies", "Do what you chose for the second line"]],
                                   "steps": ["Check the main line or its modem.",
                                             "To change what offsite copies do meanwhile, open Settings, Internet line."]})  # fmt: skip
        else:
            m = alerts.message("The main internet line is back", "recovered", [f"It is {x['now']}. Offsite copies carry on."],
                               key="vmbackup line", mail={
                                   "verdict": "Offsite copies carry on.",
                                   "facts": [["Line now", x["now"]], ["Noticed", letter.when(time.time())]]})  # fmt: skip
        for r in alerts.send(self.db, m, "warning"):
            if r["error"]:
                print(f"The alert to {r['name']} was not sent. {r['error']}", flush=True)

    def run(self, stop: threading.Event, used) -> None:
        """used() tells whether anybody wants to know: None, or how often to look."""
        while not stop.wait(2):
            try:
                if every := used():
                    self.fresh(every)
                    self.tell()
            except Exception as e:  # noqa: BLE001 - the next look may work
                print(f"The internet line in use could not be read: {type(e).__name__}", flush=True)
