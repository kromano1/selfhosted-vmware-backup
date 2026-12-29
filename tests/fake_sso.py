"""A vCenter with a sign-on service that means it: the simulator for /sdk, and this in front of it for names and passwords.

The simulator has a sign-on service too, but it takes any password there and forgets password changes.
"""

import http.client
import re
import socket
import ssl
import threading
import time
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from vmbackup.vcenter_account import TRUST

ENV = '<?xml version="1.0"?><e:Envelope xmlns:e="http://schemas.xmlsoap.org/soap/envelope/"><e:Body>{}</e:Body></e:Envelope>'
SERVICES = {"sessionManager": "SessionManager", "principalDiscoveryService": "Discovery", "principalManagementService": "Management",
            "passwordPolicyService": "Policy"}  # fmt: skip
POLICY = ("<passwordFormat><lengthRestriction><minLength>8</minLength><maxLength>20</maxLength></lengthRestriction><alphabeticRestriction>"
          "<minAlphabeticCount>2</minAlphabeticCount><minUppercaseCount>1</minUppercaseCount><minLowercaseCount>1</minLowercaseCount>"
          "</alphabeticRestriction><minNumericCount>1</minNumericCount><minSpecialCharCount>1</minSpecialCharCount>"
          "</passwordFormat>")  # fmt: skip


def one(name: str, text: str) -> str:
    m = re.search(rf"<(?:\w+:)?{name}(?:\s[^>]*)?>(.*?)</(?:\w+:)?{name}>", text, re.S)
    return unescape(m[1]) if m else ""


class Sso:
    def __init__(self, vcsim: int, cert, key):
        self.users = {"administrator": "Admin&<1>"}
        self.days, self.state, self.calls, self.broken, self.skew = 90, {}, [], "", 0
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def handle(self):
                try:
                    super().handle()
                except (OSError, ssl.SSLError):
                    pass

            def say(self, status, body, headers=()):
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.pass_on(b"")

            def pass_on(self, body):
                c = http.client.HTTPSConnection("127.0.0.1", vcsim, context=ssl._create_unverified_context())
                keep = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "accept-encoding")}
                c.request(self.command, self.path, body, keep)
                r = c.getresponse()
                data = r.read()
                self.say(r.status, data, [(k, v) for k, v in r.getheaders() if k.lower() not in ("content-length", "transfer-encoding")])
                c.close()

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                text = raw.decode()
                if self.path.startswith("/sdk"):
                    if "<Login " in text and not me.right(one("userName", text), one("password", text)):
                        return self.say(500, ENV.format('<e:Fault><faultcode>ServerFaultCode</faultcode><faultstring>Cannot complete login '
                            'due to an incorrect user name or password.</faultstring><detail><InvalidLoginFault xmlns="urn:vim25" '
                            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="InvalidLogin"/></detail></e:Fault>').encode(),
                            [("Content-Type", "text/xml")])  # fmt: skip
                    return self.pass_on(raw)
                try:
                    status, out, more = me.answer(self.path, text, self.headers.get("Cookie") or "")
                except Fault as e:
                    status, more = 500, []
                    out = f"<e:Fault><faultcode>ns0:{e.args[0]}</faultcode><faultstring>{e.args[1]}</faultstring></e:Fault>"
                if status:
                    self.say(status, ENV.format(out).encode(), more)
                else:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def right(self, user: str, password: str) -> bool:
        name, _, domain = user.lower().partition("@")
        return domain == "vsphere.local" and name not in self.state and self.users.get(name) == password

    def answer(self, path: str, text: str, cookie: str):
        if path.startswith("/sts/"):
            assert path == "/sts/STSService/vsphere.local" and f"{TRUST}/Bearer" in text
            made = time.mktime(time.strptime(one("Created", text)[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
            if abs(made - time.time() - self.skew) > 100:
                raise Fault("MessageExpired", "The time now does not fall in the request lifetime extended with clock tolerance")
            who = one("Username", text)
            if (name := who.lower().partition("@")[0]) in self.state:
                raise Fault("FailedAuthentication", self.state[name])
            if not self.right(who, one("Password", text)):
                raise Fault("FailedAuthentication", "Invalid credentials")
            out = f'<s:Assertion xmlns:s="urn:oasis:names:tc:SAML:2.0:assertion" ID="_1"><s:NameID>{name}</s:NameID></s:Assertion>'
            for t in ("RequestedSecurityToken", "RequestSecurityTokenResponse", "RequestSecurityTokenResponseCollection"):
                out = f'<r:{t} xmlns:r="{TRUST}">{out}</r:{t}>'
            return 200, out, []
        assert path == "/sso-adminserver/sdk/vsphere.local"
        method = re.search(r"Body><(\w+) ", text)[1]
        self.calls.append(method)
        me = (re.search(r"sso=([\w-]+)", cookie) or [0, ""])[1]
        out, more = "", []
        if method == "SsoAdminServiceInstance":
            out = "<returnval>" + "".join(f'<{k} type="Sso{v}">{v}</{k}>' for k, v in SERVICES.items()) + "</returnval>"
        elif method == "Login":
            more = [("Set-Cookie", f"sso={one('NameID', text)}; Path=/; HttpOnly")]
        elif not me:
            raise Fault("NotAuthenticated", "Not signed in")
        elif method == "ResetSelfLocalPersonUserPassword":
            if self.broken == "before":
                return 0, "", []
            if self.broken == "no":
                raise Fault("InvalidPasswordPolicyFault", "Too soon")
            self.users[me] = one("newPassword", text)
            if self.broken == "after":
                return 0, "", []
        elif method not in ("Logout", "GetLocalPasswordPolicy") and me != "administrator":
            raise Fault("NoPermission", "Access denied")
        elif method == "FindPersonUser":
            out = "<returnval><id/></returnval>" if one("name", text).lower() in self.users else ""
        elif method == "CreateLocalPersonUser":
            self.users[one("userName", text).lower()] = one("password", text)
        elif method == "ResetLocalPersonUserPassword":
            self.users[one("userName", text).lower()] = one("newPassword", text)
            self.state.pop(one("userName", text).lower(), None)
        elif method == "GetLocalPasswordPolicy":
            out = f"<returnval>{POLICY}<passwordLifetimeDays>{self.days}</passwordLifetimeDays></returnval>"
        return 200, f'<{method}Response xmlns="urn:sso">{out}</{method}Response>', more


class Fault(Exception):
    pass
