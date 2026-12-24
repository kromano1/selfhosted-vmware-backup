"""Signing in with a directory: a real OpenLDAP server, a real Samba domain controller where asked for, and bad answers."""

import datetime
import os
import shutil
import socket
import subprocess
import threading
import time

import pytest
from test_api import Client, world  # noqa: F401

from vmbackup import directory as d

BASE = "dc=example,dc=lan"
LDIF = f"""dn: {BASE}
objectClass: dcObject
objectClass: organization
o: Example
dc: example

dn: cn=lookup,{BASE}
objectClass: organizationalRole
objectClass: simpleSecurityObject
cn: lookup
userPassword: lookup password

dn: ou=people,{BASE}
objectClass: organizationalUnit
ou: people

""" + "\n".join(f"""dn: uid={u},ou=people,{BASE}
objectClass: inetOrgPerson
cn: {u}
sn: {u}
uid: {u}
userPassword: {u} has a password
""" for u in ("sam", "olga", "vic", "nobody", "alex")) + f"""
dn: cn=backup-admins,{BASE}
objectClass: groupOfNames
cn: backup-admins
member: uid=sam,ou=people,{BASE}
member: uid=alex,ou=people,{BASE}

dn: cn=backup-operators,{BASE}
objectClass: groupOfNames
cn: backup-operators
member: uid=olga,ou=people,{BASE}
member: uid=sam,ou=people,{BASE}

dn: cn=viewers,{BASE}
objectClass: posixGroup
cn: viewers
gidNumber: 5000
memberUid: vic
"""  # fmt: skip


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def certificate(folder, name="localhost"):
    """A certificate authority, and a server certificate from it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    def make(subject, issuer, key, signer, ext, critical):
        now = datetime.datetime.now(datetime.UTC)
        n = lambda t: x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, t)])  # noqa: E731
        return (x509.CertificateBuilder().subject_name(n(subject)).issuer_name(n(issuer)).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=9))
                .add_extension(ext, critical).sign(signer, hashes.SHA256()))  # fmt: skip

    ca, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    root = make("Example CA", "Example CA", ca, ca, x509.BasicConstraints(ca=True, path_length=None), True)
    leaf = make(name, "Example CA", key, ca, x509.SubjectAlternativeName([x509.DNSName(name)]), False)
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(root.public_bytes(pem))
    (folder / "crt.pem").write_bytes(leaf.public_bytes(pem))
    (folder / "key.pem").write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return folder


@pytest.fixture(scope="module")
def slapd(tmp_path_factory):
    exe = shutil.which("slapd", path="/usr/sbin:/usr/lib/openldap")
    if not exe or not os.path.isdir("/etc/ldap/schema"):
        pytest.skip("OpenLDAP is not installed")
    t = certificate(tmp_path_factory.mktemp("slapd"))
    (t / "db").mkdir()
    schemas = "".join(f"include /etc/ldap/schema/{s}.schema\n" for s in ("core", "cosine", "nis", "inetorgperson"))
    (t / "conf").write_text(
        f"{schemas}modulepath /usr/lib/ldap\nmoduleload back_mdb\nTLSCACertificateFile {t}/ca.pem\nTLSCertificateFile {t}/crt.pem\n"
        f"TLSCertificateKeyFile {t}/key.pem\nsecurity simple_bind=128\ndatabase mdb\nsuffix {BASE}\ndirectory {t}/db\n"
        f"rootdn cn=root,{BASE}\nrootpw root\n"
        f"access to attrs=userPassword by anonymous auth by * none\naccess to * by dn.exact=cn=lookup,{BASE} read by * none\n"
    )
    (t / "ldif").write_text(LDIF)
    subprocess.run([shutil.which("slapadd", path="/usr/sbin"), "-f", t / "conf", "-l", t / "ldif"], check=True, capture_output=True)
    tls, plain = port(), port()
    p = subprocess.Popen([exe, "-d", "0", "-f", t / "conf", "-h", f"ldaps://127.0.0.1:{tls}/ ldap://127.0.0.1:{plain}/"])
    for _ in range(100):
        with socket.socket() as s:
            if not s.connect_ex(("127.0.0.1", plain)):
                break
        time.sleep(0.05)
    yield {"tls": tls, "plain": plain, "ca": (t / "ca.pem").read_text(), "dir": t}
    p.terminate()
    p.wait()


def config(s, **kw):
    return {"kind": "ldap", "servers": [f"localhost:{s['tls']}"], "security": "ldaps", "ca": s["ca"], "base": BASE,
            "user": f"cn=lookup,{BASE}", "password": "lookup password", "attribute": "uid",
            "groups": {"admin": "backup-admins", "operator": "backup-operators", "viewer": f"cn=viewers,{BASE}"}, **kw}  # fmt: skip


def root(s, ldif):
    subprocess.run(["ldapmodify", "-x", "-ZZ", "-H", f"ldap://localhost:{s['plain']}", "-D", f"cn=root,{BASE}", "-w", "root"],
                   input=ldif.encode(), check=True, capture_output=True,
                   env={"LDAPTLS_REQCERT": "never", **os.environ})  # fmt: skip


def person(app, name, password, status=200, code=""):
    c = Client(app)
    c("POST", "/api/login", {"name": name, "password": password, "code": code}, status)
    return c


def test_people_from_the_directory(world, slapd):  # noqa: F811
    app, db, engine, a, _ = world
    a.enrol()
    assert a("GET", "/api/ldap") == {"enabled": False, "has_password": False}
    person(app, "sam", "sam has a password", 401)
    r = a("POST", "/api/ldap/try", {**config(slapd), "try_name": "sam", "try_password": "sam has a password"})
    assert r["role"] == "admin" and r["password"] and r["groups"]["operator"] == f"cn=backup-operators,{BASE}"
    assert not a("POST", "/api/ldap/try", {**config(slapd), "try_name": "sam", "try_password": "wrong"})["password"]
    a("PUT", "/api/ldap", {**config(slapd), "proof": {"password": "wrong"}}, 403)
    a("PUT", "/api/ldap", {**config(slapd), "proof": a.proof(db)})
    shown = a("GET", "/api/ldap")
    assert shown["has_password"] and "sealed" not in shown and "lookup password" not in str(shown)
    assert "lookup password" not in str(db.setting("ldap"))

    sam = person(app, "SAM", "sam has a password")
    me = sam("GET", "/api/me")
    assert me["name"] == "sam" and me["role"] == "admin" and me["source"] == "ldap", "the strongest of two groups"
    assert person(app, "olga", "olga has a password")("GET", "/api/me")["role"] == "operator"
    assert person(app, "vic", "vic has a password")("GET", "/api/me")["role"] == "viewer"
    assert "not in a group" in Client(app)("POST", "/api/login", {"name": "nobody", "password": "nobody has a password"}, 403)["error"]
    for name, pw in (("sam", ""), ("sam", "x"), ("*", "x"), ("ghost", ""), ("sa*", "sam has a password"),
                     ("x)(uid=sam", "sam has a password")):
        person(app, name, pw, 401)
        db.x("DELETE FROM throttle")
    assert person(app, "olga", "olga has a password")("GET", "/api/users", status=403)

    # A local account always wins, whatever the directory says about that name.
    assert a("GET", "/api/me")["name"] == "alex" and a("GET", "/api/me")["source"] == "local"
    person(app, "alex", "alex has a password", 401)
    db.x("DELETE FROM throttle")

    # Confirming with the directory's password, and what belongs to the directory cannot be changed here.
    proof = {"password": "sam has a password"}
    sam("POST", "/api/users", {"name": "new", "role": "viewer", "password": "a fine password", "proof": {"password": "wrong"}}, 403)
    sam("POST", "/api/users", {"name": "new", "role": "viewer", "password": "a fine password", "proof": proof})
    assert "directory" in sam("POST", "/api/me/password", {"old": proof["password"], "new": "another password"}, 409)["error"]
    ids = {x["name"]: x["id"] for x in a("GET", "/api/users")}
    a("PATCH", f"/api/users/{ids['olga']}", {"role": "admin", "proof": a.proof(db)}, 409)
    sam("PATCH", f"/api/users/{ids['alex']}", {"role": "viewer", "proof": proof}, 409)  # the last one that works without the directory
    a("PATCH", f"/api/users/{ids['vic']}", {"disabled": True, "proof": a.proof(db)})
    person(app, "vic", "vic has a password", 401)

    # Two-factor sign-in works for them as well.
    import pyotp

    olga = person(app, "olga", "olga has a password")
    secret = olga("POST", "/api/me/mfa/begin", {"proof": {"password": "olga has a password"}})["secret"]
    olga("POST", "/api/me/mfa/finish", {"code": pyotp.TOTP(secret).now()})
    assert Client(app)("POST", "/api/login", {"name": "olga", "password": "olga has a password"}, 401)["code"] == "need_code"

    # A change in the directory reaches people who are signed in.
    root(slapd, f"dn: cn=backup-admins,{BASE}\nchangetype: modify\ndelete: member\nmember: uid=sam,ou=people,{BASE}\n")
    db.set_setting("ldap_next", 0)
    d.tick(db, time.time())
    assert sam("GET", "/api/me")["role"] == "operator"
    root(slapd, f"dn: uid=sam,ou=people,{BASE}\nchangetype: delete\n")
    d.tick(db, time.time())
    assert sam("GET", "/api/me")["role"] == "operator", "not asked every time"
    d.tick(db, time.time() + 700)
    sam("GET", "/api/me", status=401)

    # Somebody else who gets the name of a person who left does not inherit the account.
    root(slapd, f"dn: uid=sam,ou=people,{BASE}\nchangetype: add\nobjectClass: inetOrgPerson\ncn: sam\nsn: sam\nuid: sam\n"
                "userPassword: a different person\n")  # fmt: skip
    assert "Another account" in Client(app)("POST", "/api/login", {"name": "sam", "password": "a different person"}, 409)["error"]
    a("POST", f"/api/users/{ids['sam']}/delete", {"proof": a.proof(db)})
    person(app, "sam", "a different person")

    a("PUT", "/api/ldap", {**config(slapd), "enabled": False, "proof": a.proof(db)})
    olga("GET", "/api/me", status=401)
    person(app, "sam", "a different person", 401)


def test_the_connection_must_be_safe(world, slapd):  # noqa: F811
    app, db, _, a, tmp = world
    a.enrol()

    def attempt(status=200, **kw):
        return a("POST", "/api/ldap/try", {**config(slapd), **kw}, status)

    assert "not trusted" in attempt(409, ca="")["error"]
    assert "not trusted" in attempt(409, servers=[f"127.0.0.1:{slapd['tls']}"])["error"], "the name must match"
    other = tmp / "other"
    other.mkdir()
    assert "not trusted" in attempt(409, ca=(certificate(other) / "ca.pem").read_text())["error"]
    seen = a("POST", "/api/ldap/certificates", {"servers": [f"localhost:{slapd['tls']}"]})[0]
    assert "Example CA" in seen["issuer"] and attempt(ca="", fingerprints=[seen["fingerprint"]])["groups"]
    assert "certificate" in attempt(409, ca="", fingerprints=["0" * 64])["error"]
    start = {"servers": [f"localhost:{slapd['plain']}"], "security": "starttls"}
    assert attempt(**start)["groups"] and "not trusted" in attempt(409, **start, ca="")["error"]
    assert a("POST", "/api/ldap/certificates", start)[0]["fingerprint"] == seen["fingerprint"]
    attempt(409, servers=[f"localhost:{slapd['plain']}"])  # no TLS there

    assert "lookup account" in attempt(409, password="wrong")["error"]
    assert "not found" in attempt(409, groups={"admin": "ghosts"})["error"]
    assert "at least one role" in attempt(409, groups={"admin": " "})["error"]
    attempt(409, base="dc=wrong")
    assert attempt(servers=[f"localhost:{port()}", f"localhost:{slapd['tls']}"])["server"].endswith(str(slapd["tls"])), "the next one"
    for bad in ("ldap://x", "a b", "x:99999999", "-x", "x/y"):
        assert "not a server name" in attempt(409, servers=[bad])["error"]

    # The stored password never goes to a server it was not given for.
    a("PUT", "/api/ldap", {**config(slapd), "proof": a.proof(db)})
    assert attempt(password="")["groups"]
    assert "password again" in attempt(409, password="", servers=["evil.example.lan"])["error"]
    assert "password again" in attempt(409, password="", ca="", fingerprints=["0" * 64])["error"]


def test_a_directory_that_is_down_does_not_lock_the_local_administrator_out(world, slapd):  # noqa: F811
    app, db, engine, a, tmp = world
    a.enrol()
    a("PUT", "/api/ldap", {**config(slapd), "proof": a.proof(db)})
    olga = person(app, "olga", "olga has a password")
    db.set_setting("ldap", {**db.setting("ldap"), "servers": [f"localhost:{port()}"]})
    assert "cannot be reached" in Client(app)("POST", "/api/login", {"name": "olga", "password": "olga has a password"}, 503)["error"]
    d.tick(db, time.time() + 9999)
    assert olga("GET", "/api/me")["name"] == "olga", "an outage signs nobody out"
    a("POST", "/api/users", {"name": "second", "role": "viewer", "password": "a fine password", "proof": a.proof(db)})
    person(app, "second", "a fine password")


def test_the_settings_copy_takes_the_directory_along(world, slapd):  # noqa: F811
    from vmbackup.db import Database
    from vmbackup.watch import load_settings, save_settings

    _, db, engine, a, tmp = world
    a.enrol()
    rid = a("POST", "/api/repos", {"name": "r", "path": str(tmp / "r"), "passphrase": "a very secret passphrase"})["id"]
    a("PUT", "/api/ldap", {**config(slapd), "proof": a.proof(db)})
    save_settings(engine, rid)
    new = Database(tmp / "new.db", os.urandom(32))
    load_settings(next((tmp / "r" / "settings").glob("2*.json")), "a very secret passphrase", new)
    assert d.sign_in(new, "olga", "olga has a password")[0]["role"] == "operator"


def test_an_older_database_gets_the_new_columns(tmp_path):
    import sqlite3

    from vmbackup.auth import Auth
    from vmbackup.db import SCHEMA, Database

    c = sqlite3.connect(tmp_path / "db")
    c.executescript(SCHEMA)
    c.execute("INSERT INTO users(name,role,pwhash) VALUES('old','admin','x')")
    c.commit()
    c.close()
    for _ in range(2):
        db = Database(tmp_path / "db", b"k" * 32)
        assert db.one("SELECT source,ext FROM users") == {"source": "local", "ext": ""}
    Auth(db).set_password(1, "a fine password")


@pytest.mark.parametrize("answer", [b"HTTP/1.1 400 Bad\r\n\r\n", b"\x30\x84\xff\xff\xff\xff", b"\x30\x80", b"\x30\x03\x02\x01",
                                    b"\x30\x02\x02\x05", b"\x30\x00", b"", b"\x30\x0c\x02\x01\x07\x61\x07\x0a\x01\x00\x04\x00\x04\x00",
                                    b"\x30\x05\x02\x01\x01\x61\x00", b"\x30\x89" + b"\xff" * 20])  # fmt: skip
def test_nonsense_from_a_server_is_an_error_and_not_a_sign_in(answer):
    here, there = socket.socketpair()
    c = object.__new__(d.Client)
    c.id, c.buf, c.server, c.s = 0, b"", "x", here
    here.settimeout(2)
    threading.Thread(target=lambda: (there.recv(999), there.sendall(answer), there.close())).start()
    with pytest.raises(d.DirectoryError):
        c.bind("cn=x", "y")
    here.close()


def test_encoding():
    assert d.number(127) == b"\x02\x01\x7f" and d.number(128) == b"\x02\x02\x00\x80" and d.number(0) == b"\x02\x01\x00"
    for n in (0, 1, 127, 128, 255, 256, 70000):
        assert d.parts(d.tlv(4, b"x" * n)) == [(4, b"x" * n)]
    assert d.equal("uid", "a)(b*") == b"\xa3\x0c\x04\x03uid\x04\x05a)(b*", "typed text stays a value"
    assert d.explain("80090308: LdapErr: DSID-0C09044E, comment: AcceptSecurityContext error, data 775, v2580") == "the account is locked"
