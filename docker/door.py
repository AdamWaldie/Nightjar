#!/usr/bin/env python3
"""The sign-in of a team's server (docker/team.py writes its settings, docs/cloud.md): who somebody is, and their roles.

People sign in with the organization's identity provider (OpenID Connect: Microsoft Entra ID, Okta, Keycloak, ...), whose
ID token names their roles, or with a name and a password kept here. A session is a random cookie whose record is on
this server, so it can be listed and ended. Caddy asks /auth/check for every request and passes on what it answers.
On /auth/space a person enters a space they are one of the people of: /auth/check then names the space's container.

    python3 door.py                    serves, on port 4180
    python3 door.py password NAME      a password for once, for a person of [local]

Kept in NIGHTJAR_DOOR_DATA: sessions.json, passwords.json (scrypt) and audit.log. Standard library only."""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COOKIE, COOKIE_IN, COOKIE_SPACE = "__Host-nightjar", "__Host-nightjar-in", "__Host-nightjar-space"
ROLE = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}"      # as ui/roles.py reads them
PASSWORD_MIN, ONCE_S = 12, 24 * 3600
WINDOW_S, NAME_TRIES, ADDRESS_TRIES = 900, 5, 30
REFRESH_S = 1800         # the provider is asked again: someone disabled there is out at the next asking
CFG = {}
DATA = os.environ.get("NIGHTJAR_DOOR_DATA") or "/data"
LOCK = threading.RLock()
HASHING = threading.Semaphore(2)      # a password's hash takes 16 MB
SESSIONS, LAST = {}, {}  # a cookie's SHA-256 -> its session; a person's container -> their last sign-in
PENDING = {}             # a sign-in on its way to the provider: state -> (nonce, verifier, until)
FAILED = {}              # a name or an address -> when its wrong passwords came
KNOWN = {"at": 0, "found": None, "passwords": (None, {})}
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>%s</title><style>:root{color-scheme:light dark}body{font:16px system-ui,sans-serif;margin:0;padding:6vh 4vw;display:grid;
justify-content:center}main{display:grid;gap:14px;min-width:min(320px,86vw)}h1{font-size:22px;margin:0}form{display:grid;gap:10px}
input,button,.b{font:inherit;padding:10px 12px;border-radius:8px;border:1px solid #8888}button,.b{background:#283583;color:#fff;
border:0;cursor:pointer;text-align:center;text-decoration:none}td,th{padding:6px 10px;text-align:left;vertical-align:top}
td form{display:inline}td button{padding:4px 8px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12.5px}</style>
<main><h1>%s</h1>%s</main>"""


def stored(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def store(name, what):
    path = os.path.join(DATA, name)
    with open(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(what, f)
    os.replace(path + ".new", path)


def save():
    store("sessions.json", {"sessions": SESSIONS, "last": LAST})


def audit(what, who, **more):
    """who signed in, who could not, and what an administrator did here: a line each, kept and printed"""
    line = json.dumps(dict({"t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "what": what, "who": str(who)[:200]}, **more))
    print(line, flush=True)
    with LOCK, open(os.open(os.path.join(DATA, "audit.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def services():
    """every person's container -> (their name, whether their password is kept here)"""
    out = {p["at"]: (p["name"], False) for p in CFG["people"].values()}
    out.update({p["at"]: (name, True) for name, p in CFG["local"].items()})
    return out


# ---------------------------------------------------------------- passwords
def passwords():
    path = os.path.join(DATA, "passwords.json")
    try:
        at = os.stat(path).st_mtime_ns
    except OSError:
        return {}
    if KNOWN["passwords"][0] != at:      # `door.py password` writes it too
        KNOWN["passwords"] = (at, stored("passwords.json", {}))
    return KNOWN["passwords"][1]


def digest(password, salt):
    with HASHING:      # scrypt as OWASP's password storage sheet sets it for 16 MB
        return hashlib.scrypt(password.encode("utf-8", "replace"), salt=salt, n=1 << 14, r=8, p=5, dklen=32)


def set_password(name, password, once=False):
    salt = secrets.token_bytes(16)
    with LOCK:
        all_ = dict(passwords())
        all_[name] = {"salt": salt.hex(), "hash": digest(password, salt).hex(), "at": time.time(), "temp": time.time() + ONCE_S if once else 0}
        store("passwords.json", all_)
        FAILED.pop("n:" + name, None)


def once_password(name):
    """a password that signs in only to choose another, within a day. The person's sessions end: they began before it"""
    password = secrets.token_urlsafe(15)
    set_password(name, password, once=True)
    return password


def tries(key):
    FAILED[key] = [t for t in FAILED.get(key, []) if t > time.time() - WINDOW_S]
    return FAILED[key]


# ---------------------------------------------------------------- sessions
def begin(at, who, roles, address, **more):
    token, now = secrets.token_urlsafe(32), time.time()
    with LOCK:
        for old in [k for k, s in SESSIONS.items() if s["end"] < now]:
            del SESSIONS[old]
        SESSIONS[hashlib.sha256(token.encode()).hexdigest()] = dict(
            more, at=at, name=who, roles=roles, start=now, end=now + CFG["hours"] * 3600, seen=now, checked=now)
        LAST[at] = {"in": now, "roles": roles}
        save()
    audit("signed in", services()[at][0], **{"as": who, "roles": roles, "from": address})
    return "%s=%s; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=%d" % (COOKIE, token, CFG["hours"] * 3600)


def end(keep, why, by=""):
    """ends the sessions `keep` says no to"""
    with LOCK:
        gone = [(k, s) for k, s in SESSIONS.items() if not keep(k, s)]
        for k, _ in gone:
            del SESSIONS[k]
        if gone:
            save()
    for at in {s["at"] for _, s in gone}:
        audit(why, services().get(at, ("?",))[0], **({"by": by} if by else {}))
    return len(gone)


def clean_roles(found):
    found = [found] if isinstance(found, str) else found if isinstance(found, list) else []
    return sorted({r for r in found if isinstance(r, str) and re.fullmatch(ROLE, r)})[:50]


# ---------------------------------------------------------------- the provider (OpenID Connect, authorization code with PKCE)
def fetch(url, fields=None):
    data = urllib.parse.urlencode(fields).encode() if fields else None
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers={"Accept": "application/json"}), timeout=10) as r:
        return json.loads(r.read(1 << 20))


def provider():
    with LOCK:
        if KNOWN["found"] is None or KNOWN["at"] < time.time() - 86400:
            found = fetch(CFG["oidc"]["issuer"].rstrip("/") + "/.well-known/openid-configuration")
            if found.get("issuer") != CFG["oidc"]["issuer"]:
                raise ValueError("the provider calls itself %r, not the issuer of team.ini" % found.get("issuer"))
            KNOWN.update(found=found, at=time.time())
        return KNOWN["found"]


def claims_of(answer, nonce=None):
    """what the provider says of the person. shortcut: the token's signature is not checked, as OpenID Connect Core
    3.1.3.7 allows for one read from the token endpoint itself over TLS; check it before taking a token from anywhere else"""
    o = CFG["oidc"]
    try:
        part = answer["id_token"].split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        aud = c.get("aud")
        good = (c["iss"] == o["issuer"] and o["client"] in (aud if isinstance(aud, list) else [aud]) and c["exp"] > time.time()
                and (nonce is None or hmac.compare_digest(str(c.get("nonce")), nonce)))
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):
        good = False
    if not good:
        raise ValueError("the provider's ID token is not one for this server")
    return c


def redirect_uri():
    return "https://%s/oauth2/callback" % CFG["address"]


def asked_again(key, s):
    """a session of the provider's, when it is time: False ends it. A provider that does not answer changes nothing"""
    o, c, d = CFG["oidc"], None, None
    try:
        d = fetch(provider()["token_endpoint"], {"grant_type": "refresh_token", "refresh_token": s["refresh"],
                                                 "client_id": o["client"], "client_secret": o["secret"]})
        c = claims_of(d) if d.get("id_token") else None
        if c is not None and str(c.get(o["id"]) or "").lower() != s["id"]:
            return False
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403):
            return False
        d = None
    except (OSError, ValueError, AttributeError):
        d = None
    with LOCK:
        if d is None:
            s["checked"] = time.time() - REFRESH_S + 60
            return True
        s["refresh"] = d.get("refresh_token") or s["refresh"]
        if c is not None:
            s["roles"] = clean_roles(c.get(o["roles"]))
        if key in SESSIONS:
            save()
    return True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, fmt, *args):
        pass      # audit() says what matters; a request line would hold the provider's code

    def address(self):
        """Caddy, the only one that reaches this port, writes the caller's address last"""
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()[:64]

    def answer(self, code, body=b"", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if code >= 400:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def page(self, code, title, body, headers=()):
        """`body` is HTML: what a person or a provider wrote goes through html.escape first"""
        self.answer(code, (PAGE % (title, title, body)).encode(), list(headers) + [
            ("Content-Type", "text/html; charset=utf-8"),
            ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")])

    def to(self, where, cookies=()):
        self.answer(303, headers=[("Location", where)] + [("Set-Cookie", c) for c in cookies])

    def cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k == name:
                return v
        return ""

    def session(self):
        """(its key, the session) of this request's cookie, while it lasts"""
        token, now = self.cookie(COOKIE), time.time()
        key = hashlib.sha256(token.encode()).hexdigest()
        with LOCK:
            s = SESSIONS.get(key) if token else None
            if s is None:
                return None, None
            mine = passwords().get(s["name"], {}) if s.get("local") else {}
            if s["end"] < now or (s.get("local") and s["start"] < mine.get("at", now + 1)):
                del SESSIONS[key]
                return None, None
            due = bool(s.get("refresh")) and s["checked"] < now - REFRESH_S
            s["seen"], s["checked"] = now, now if due else s["checked"]
        if due and not asked_again(key, s):
            end(lambda k, _: k != key, "ended by the provider")
            return None, None
        return key, s

    def space(self, s):
        """(the name, the space) this browser chose, while the person is one of its people"""
        name = self.cookie(COOKIE_SPACE)
        sp = CFG["spaces"].get(name)
        return (name, sp) if sp and s["at"] in sp["people"] else ("", None)

    def form(self):
        """a form this server's own page sent, or None"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= 4096 or self.headers.get("Origin") != "https://" + CFG["address"]:
            self.close_connection = True
            self.page(403, "Not allowed", "<p>This form did not come from this server's page.</p>")
            return None
        return dict(urllib.parse.parse_qsl(self.rfile.read(n).decode("utf-8", "replace")))

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/auth/check":
            _, s = self.session()
            if s is None:
                return self.answer(401)
            sp = self.space(s)[1]      # in a space what is allowed is the space's: its runs are everybody's
            return self.answer(200, headers=[("X-Auth-Id", sp["at"] if sp else s["at"]), ("X-Auth-Name", s["name"]),
                                             ("X-Auth-Roles", ",".join(clean_roles(sp["roles"]) if sp else s["roles"]))])
        if path == "/auth/in":
            return self.to("/") if self.session()[1] else self.sign_in_page(200)
        if path == "/auth/out":
            key = self.session()[0]
            end(lambda k, _: k != key, "signed out")
            return self.to("/auth/in", [c + "=; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=0" for c in (COOKIE, COOKIE_SPACE)])
        if path == "/auth/start" and CFG["oidc"]:
            return self.start()
        if path == "/oauth2/callback" and CFG["oidc"]:
            return self.callback()
        if path == "/auth/team":
            return self.team()
        if path == "/auth/space":
            return self.spaces()
        self.page(404, "Not found", '<p><a href="/">Back</a></p>')

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/auth/in":
            return self.sign_in()
        if path == "/auth/team":
            return self.team()
        if path == "/auth/space":
            return self.spaces()
        self.close_connection = True
        self.page(404, "Not found", "")

    # ---------------------------------------------------------------- a name and a password
    def sign_in_page(self, code, said="", change=False):
        body = '<a class="b" href="/auth/start">Sign in with your organization</a>' if CFG["oidc"] else ""
        if CFG["local"]:
            body += """<form method="post" action="/auth/in"><label for="n">Name</label>
<input id="n" name="name" autocomplete="username" required><label for="p">Password</label>
<input id="p" name="password" type="password" autocomplete="current-password" required>
<details%s><summary>Change the password</summary><label for="w">The new one, at least %d characters</label>
<input id="w" name="new" type="password" autocomplete="new-password"></details><button>Sign in</button></form>""" % (
                " open" if change else "", PASSWORD_MIN)
        self.page(code, "Sign in", body + '<p role="alert">%s</p>' % html.escape(said))

    def sign_in(self):
        b = self.form()
        if b is None:
            return
        name, given, new, address = b.get("name", "").strip().lower()[:64], b.get("password", ""), b.get("new", ""), self.address()
        with LOCK:
            if len(tries("n:" + name)) >= NAME_TRIES or len(tries("a:" + address)) >= ADDRESS_TRIES:
                return self.sign_in_page(429, "Too many attempts. Wait 15 minutes, or ask the administrator for a new password.")
        rec = passwords().get(name) if name in CFG["local"] else None
        # someone who is not here takes as long as someone who is
        made = digest(given[:1000], bytes.fromhex(rec["salt"]) if rec else b"nobody of this name")
        good = bool(rec) and hmac.compare_digest(made.hex(), rec["hash"]) and not 0 < rec["temp"] < time.time()
        if not good:
            with LOCK:
                for key, most in (("n:" + name, NAME_TRIES), ("a:" + address, ADDRESS_TRIES)):
                    FAILED[key] = tries(key) + [time.time()]
                    if len(FAILED[key]) == most:
                        audit("locked for 15 minutes", key[2:], **{"from": address})
            audit("wrong name or password", name, **{"from": address})
            return self.sign_in_page(401, "Wrong name or password.")
        if rec["temp"] and not new:
            return self.sign_in_page(403, "This password is for once: choose your own below.", change=True)
        if new:
            if not PASSWORD_MIN <= len(new) <= 200 or new == given:
                return self.sign_in_page(400, "A new password has at least %d characters, and is not the old one." % PASSWORD_MIN, change=True)
            set_password(name, new)      # the person's other sessions began before it, and end
            audit("password changed", name, **{"from": address})
        with LOCK:
            FAILED.pop("n:" + name, None)
        p = CFG["local"][name]
        self.to("/", [begin(p["at"], name, clean_roles(p["roles"]), address, local=True)])

    # ---------------------------------------------------------------- the provider
    def start(self):
        try:
            where = provider()["authorization_endpoint"]
        except (OSError, ValueError, KeyError) as e:
            audit("the provider does not answer", "-", error=str(e)[:200])
            return self.page(502, "Sign in", '<p>The identity provider does not answer. <a href="/auth/in">Try again</a></p>')
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        with LOCK:
            for old in [k for k, v in PENDING.items() if v[2] < time.time()] + list(PENDING)[:max(0, len(PENDING) - 1000)]:
                PENDING.pop(old, None)
            PENDING[state] = (nonce, verifier, time.time() + 600)
        o = CFG["oidc"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        query = {"response_type": "code", "client_id": o["client"], "redirect_uri": redirect_uri(), "scope": o["scope"], "state": state,
                 "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
        self.to(where + ("&" if "?" in where else "?") + urllib.parse.urlencode(query),
                ["%s=%s; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=600" % (COOKIE_IN, state)])

    def callback(self):
        q, o, address = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query)), CFG["oidc"], self.address()
        forget = [COOKIE_IN + "=; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=0"]

        def failed(why, code=400, words='The sign-in did not complete. <a href="/auth/in">Try again</a>'):
            audit("sign-in not completed", "-", why=str(why)[:200], **{"from": address})
            self.page(code, "Sign in", "<p>%s</p>" % words, [("Set-Cookie", forget[0])])
        with LOCK:
            nonce, verifier, until = PENDING.pop(q.get("state", ""), ("", "", 0))
        # the browser that comes back is the one that left: a sign-in begun elsewhere is not finished here
        if until < time.time() or not hmac.compare_digest(q.get("state", "").encode(), self.cookie(COOKIE_IN).encode()):
            return failed("no such sign-in was begun in this browser")
        if not q.get("code"):
            return failed("the provider: " + q.get("error", "no code"))
        try:
            d = fetch(provider()["token_endpoint"], {
                "grant_type": "authorization_code", "code": q["code"], "redirect_uri": redirect_uri(), "client_id": o["client"],
                "client_secret": o["secret"], "code_verifier": verifier})
            c = claims_of(d, nonce)
        except (OSError, ValueError, KeyError) as e:
            return failed(e, 502)
        who = str(c.get(o["id"]) or "").lower()
        shown = re.sub(r"[^\x21-\x7e]", "?", str(c.get("preferred_username") or c.get("email") or c.get("name") or who))[:100]
        p = CFG["people"].get(who)
        if p is None:
            return failed("%s (%s) is not in the list of people" % (shown, who), 403,
                          "You are signed in, but not in this server's list of people. Ask its administrator.")
        self.to("/", forget + [begin(p["at"], shown, clean_roles(c.get(o["roles"])), address, id=who, refresh=str(d.get("refresh_token") or ""))])

    # ---------------------------------------------------------------- the spaces several people share
    def spaces(self):
        _, me = self.session()
        if me is None:
            self.close_connection = True
            return self.to("/auth/in")
        mine = sorted(n for n, sp in CFG["spaces"].items() if me["at"] in sp["people"])
        if self.command == "POST":
            b = self.form()
            if b is None:
                return
            to = b.get("to", "")
            if to and to not in mine:
                audit("refused: a space", me["name"], space=to[:64], **{"from": self.address()})
                return self.page(403, "Spaces", '<p>You are not one of the people of that space. <a href="/auth/space">Back</a></p>')
            audit("entered a space" if to else "left the spaces", me["name"], **({"space": to} if to else {}))
            return self.to("/", ["%s=%s; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=%d" % (COOKIE_SPACE, to, 31536000 if to else 0)])
        here, names = self.space(me)[0], services()
        rows = "".join(
            '<tr><td>%s</td><td>%s</td><td>%s</td></tr>' % (
                html.escape(n) if n else "Your own", html.escape(", ".join(sorted(names[at][0] for at in CFG["spaces"][n]["people"]))) if n
                else "only you", "here" if n == here else '<form method="post" action="/auth/space"><input type="hidden" name="to" value="%s">'
                '<button>Open</button></form>' % html.escape(n)) for n in [""] + mine)
        self.page(200, "Spaces", "<p>In a space, the projects, their threads and files are seen and changed by all its people. "
                  "Chats of the Chat tab stay in your browser.</p><table><tr><th>Space</th><th>People</th><th></th></tr>%s</table>"
                  '<p><a href="/">Back</a></p>' % rows)

    # ---------------------------------------------------------------- the administrator's page
    def team(self):
        _, me = self.session()
        if me is None:
            self.close_connection = True
            return self.to("/auth/in")
        if "admin" not in me["roles"]:
            self.close_connection = True
            audit("refused: the team's page", me["name"], **{"from": self.address()})
            return self.page(403, "Team", '<p>This page is for the role <code>admin</code>. <a href="/">Back</a></p>')
        said, people = "", services()
        if self.command == "POST":
            b = self.form()
            if b is None:
                return
            who = b.get("who", "")
            if b.get("op") == "out" and who in people:
                n = end(lambda _, s: s["at"] != who, "signed out by an administrator", me["name"])
                said = "%s: %d session%s ended." % (html.escape(people[who][0]), n, "" if n == 1 else "s")
            elif b.get("op") == "password" and who in CFG["local"]:
                said = "%s signs in once with <code>%s</code>, within a day, and chooses a password. It is not shown again." % (
                    html.escape(who), html.escape(once_password(who)))
                audit("password for once", who, by=me["name"])

        def when(t):
            return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t)) if t else "never"

        def button(op, who, words):
            return '<form method="post" action="/auth/team"><input type="hidden" name="op" value="%s"><input type="hidden" ' \
                   'name="who" value="%s"><button>%s</button></form> ' % (op, html.escape(who), words)
        rows = ""
        with LOCK:
            for at, (name, local) in sorted(people.items(), key=lambda x: x[1]):
                live = [s for s in SESSIONS.values() if s["at"] == at and s["end"] > time.time()]
                last = LAST.get(at, {})
                roles = live[-1]["roles"] if live else CFG["local"][name]["roles"] if local else last.get("roles", [])
                rows += "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%d</td><td>%s%s</td></tr>" % (
                    html.escape(name), "password" if local else "provider", html.escape(", ".join(roles)) or "none", when(last.get("in")),
                    when(max((s["seen"] for s in live), default=0)), len(live), button("out", at, "Sign out") if live else "",
                    button("password", name, "New password") if local else "")
        try:
            with open(os.path.join(DATA, "audit.log"), "rb") as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - 65536))
                log = f.read().decode("utf-8", "replace").splitlines()[-200:]
        except OSError:
            log = []
        self.page(200, "Team", '<p role="status">%s</p><table><tr><th>Person</th><th>Signs in with</th><th>Roles</th><th>Last sign-in</th>'
                  '<th>Last seen</th><th>Sessions</th><th></th></tr>%s</table><h2>Sign-ins and refusals</h2><pre>%s</pre><p><a href="/">Back</a></p>'
                  % (said, rows, html.escape("\n".join(reversed(log)))))


def load(text):
    CFG.clear()
    CFG.update(json.loads(text))
    CFG.setdefault("spaces", {})
    known = services()
    kept = stored("sessions.json", {})
    with LOCK:
        SESSIONS.clear()
        LAST.clear()
        SESSIONS.update({k: s for k, s in (kept.get("sessions") or {}).items() if s.get("at") in known})
        LAST.update({k: v for k, v in (kept.get("last") or {}).items() if k in known})


def main(argv):
    load(os.environ["NIGHTJAR_DOOR"])
    if argv[1:2] == ["password"] and len(argv) == 3:
        if argv[2] not in CFG["local"]:
            sys.exit("%s is not in [local] of team.ini" % argv[2])
        audit("password for once", argv[2], by="the server's administrator")
        return print("%s signs in once with this, within a day, and chooses a password:\n%s" % (argv[2], once_password(argv[2])))
    if argv[1:]:
        sys.exit(__doc__)
    server = ThreadingHTTPServer(("0.0.0.0", 4180), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main(sys.argv)
