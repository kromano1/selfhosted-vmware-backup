"""Which internet line is in use, so that an offsite copy can stay off a second one.

A router that switches to a second line gives this server another public address, mostly of another provider. That is all there is to
see from here, and it is enough: whatever is not the main line counts as another one. If it cannot be found out, that counts as another
one too, because the second line is often the one that costs money. Nothing is asked before somebody turns this on.
"""

from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
import urllib.error
import urllib.request

MAIN = "line"  # how the main line is recognized: by the provider or the address, and what those are
ADDRESS = ("https://1.1.1.1/cdn-cgi/trace", "https://api.ipify.org")  # who tells this server its public address
PROVIDER = "https://ipinfo.io/{}/json"  # and to which provider an address belongs. Asked only when the address has changed
BUSY, IDLE = 20, 60  # seconds between two looks, with and without a copy that is running
STEADY = 120  # the main line has to be back for this long. A line that comes and goes would start and stop a copy all the time
PATIENCE = 180  # without an answer for this long, it is not the main line


NOT_SAID = "ipinfo.io did not say to which provider {} belongs. Try again later, or recognize the line by its address."


class LineError(Exception):
    pass


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "VMware-Backup", "Accept": "application/json, text/plain"})  # noqa: S310
    with urllib.request.urlopen(req, timeout=6) as r:  # noqa: S310 # nosec B310 - only the addresses above
        return r.read(20_000).decode("utf-8", "replace")


class Line:
    def __init__(self, db):
        self.db = db
        self.ip = self.name = ""
        self.asn = ""
        self._looking = threading.Lock()
        self._tried = self._answer = self._back = None  # when it was last looked, last answered, and since when the main line is back
        self._good: bool | None = None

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

    def _provider(self, ip: str) -> tuple[str, str]:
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
            ip, main = self._address(), self.db.setting(MAIN) or {}
            self._tried = now
            if not ip:
                return
            if ip != self.ip or not self.asn:
                known = ip == main.get("ip") and main.get("asn")
                self.asn, self.name = (main["asn"], main["name"]) if known else self._provider(ip)
                if ip != self.ip:
                    print(f"The internet line in use has the address {ip}{f', {self.name}' if self.name else ''}", flush=True)
                self.ip = ip
            self._answer = now
            self._judge(main, now)

    def _judge(self, main: dict, now: float) -> None:
        good = bool(main) and (self.ip == main["ip"] or (main["by"] == "provider" and bool(self.asn) and self.asn == main["asn"]))
        if good and self._good is False:
            self._back = now
        self._good = good
        if good and self.ip != main["ip"]:  # the provider gave out a new address. Knowing it saves asking next time
            self.db.set_setting(MAIN, {**main, "ip": self.ip})

    def fresh(self, age: float = 30) -> None:
        if self._tried is None or time.monotonic() - self._tried > age:
            self.look()

    def learn(self, by: str) -> None:
        """The line in use now is the main one."""
        self.look()
        if self._answer != self._tried:
            raise LineError("This server cannot find out its public address, so it would not notice another line. "
                            "Does the firewall let it reach 1.1.1.1 or api.ipify.org?")  # fmt: skip
        if by == "provider" and not self.asn:
            raise LineError(NOT_SAID.format(self.ip))
        self.db.set_setting(MAIN, {"by": by, "ip": self.ip, "asn": self.asn, "name": self.name, "at": time.time()})
        self._good, self._back = True, None

    def recognize(self, by: str) -> None:
        """Tell the same main line apart in another way from now on."""
        main = self.db.setting(MAIN)
        if main["by"] == by:
            return
        if by == "provider" and not main["asn"]:
            asn, name = self._provider(main["ip"])
            if not asn:
                raise LineError(NOT_SAID.format(main["ip"]))
            main |= {"asn": asn, "name": name}
        self.db.set_setting(MAIN, {**main, "by": by})
        self.look()

    # ------------------------------------------------------------------ what it means

    def second(self) -> bool:
        """Whether something else than the main line is in use, as far as anybody knows."""
        if not self.db.setting(MAIN):
            return False
        now = time.monotonic()
        if self._answer is None or now - self._answer > PATIENCE:
            return True
        return not self._good or (self._back is not None and now - self._back < STEADY)

    def about(self) -> dict:
        """For the console. "steady" says that the main line is back, but not for long enough."""
        main = self.db.setting(MAIN) or {}
        lost = self._answer is None or time.monotonic() - self._answer > PATIENCE
        return {"second": self.second(), "main": main.get("name") or main.get("ip", ""), "now": "" if lost else self.name or self.ip,
                "lost": lost, "steady": bool(not lost and self._good and self.second())}  # fmt: skip

    def run(self, stop: threading.Event, used) -> None:
        """used() tells whether anybody wants to know: None, or how often to look."""
        while not stop.wait(2):
            try:
                if every := used():
                    self.fresh(every)
            except Exception as e:  # noqa: BLE001 - the next look may work
                print(f"The internet line in use could not be read: {type(e).__name__}", flush=True)
