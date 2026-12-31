"""docker/door.py: the sign-in of a team's server keeps out who it should, and its sessions can be ended"""
import base64
import http.client
import importlib.util
import json
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

spec = importlib.util.spec_from_file_location("door", Path(__file__).resolve().parents[2] / "docker" / "door.py")
door = importlib.util.module_from_spec(spec)
spec.loader.exec_module(door)

HOME = "https://nightjar.test"


class Provider(BaseHTTPRequestHandler):
    """an OpenID Connect provider: it says of whoever comes what `claims` holds"""
    claims, refuse, asked = {}, False, []

    def log_message(self, *a):
        pass

    def reply(self, code, d):
        b = json.dumps(d).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        me = "http://127.0.0.1:%d" % self.server.server_port
        self.reply(200, {"issuer": me, "authorization_endpoint": me + "/authorize", "token_endpoint": me + "/token"})

    def do_POST(self):
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        Provider.asked.append(form)
        if Provider.refuse:
            return self.reply(400, {"error": "invalid_grant"})
        claims = dict({"iss": "http://127.0.0.1:%d" % self.server.server_port, "aud": "nightjar", "exp": time.time() + 600}, **Provider.claims)
        token = "e30." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".sig"
        self.reply(200, {"id_token": token, "refresh_token": "r" + str(len(Provider.asked))})


class DoorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        door.DATA = tmp.name
        self.ports = []
        for handler in (Provider, door.Handler):
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            self.ports.append(server.server_port)
        Provider.claims, Provider.refuse, Provider.asked = {}, False, []
        door.FAILED.clear()
        door.PENDING.clear()
        door.KNOWN.update(found=None, passwords=(None, {}))
        self.cfg = json.dumps({
            "address": "nightjar.test", "hours": 12,
            "oidc": {"issuer": "http://127.0.0.1:%d" % self.ports[0], "client": "nightjar", "secret": "s", "id": "oid", "roles": "roles",
                     "scope": "openid"},
            "people": {"id-of-alex": {"at": "p-alex-1", "name": "alex"}},
            "local": {"sam": {"at": "p-sam-local", "roles": ["analyst", "admin"]}, "kim": {"at": "p-kim-local", "roles": []}},
            "spaces": {"soc": {"at": "t-soc", "people": ["p-sam-local"], "roles": ["analyst"]}}})
        door.load(self.cfg)

    def call(self, path, form=None, cookie="", origin=HOME):
        conn = http.client.HTTPConnection("127.0.0.1", self.ports[1], timeout=20)
        self.addCleanup(conn.close)
        headers = dict({"Cookie": cookie}, **({"Origin": origin} if origin and form is not None else {}))
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request("POST" if form is not None else "GET", path, urllib.parse.urlencode(form) if form is not None else None, headers)
        r = conn.getresponse()
        return r.status, r, r.read().decode()

    def cookies(self, r):
        return "; ".join(v.split(";")[0] for k, v in r.getheaders() if k == "Set-Cookie")

    def local(self, name, new="a password of my own"):
        once = door.once_password(name)
        code, r, _ = self.call("/auth/in", {"name": name, "password": once, "new": new})
        self.assertEqual(code, 303)
        self.assertIn("HttpOnly", r.getheader("Set-Cookie"))
        self.assertIn("Secure", r.getheader("Set-Cookie"))
        return self.cookies(r)

    def provider(self, **claims):
        Provider.claims = claims
        code, r, _ = self.call("/auth/start")
        self.assertEqual(code, 303)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(r.getheader("Location")).query))
        self.assertEqual((q["code_challenge_method"], q["redirect_uri"]), ("S256", HOME + "/oauth2/callback"))
        Provider.claims = dict(claims, nonce=claims.get("nonce", q["nonce"]))
        return q["state"], self.cookies(r)

    def test_a_password_for_once_then_their_own(self):
        self.assertEqual(self.call("/auth/in", {"name": "sam", "password": "nothing was set"})[0], 401)
        once = door.once_password("sam")
        self.assertNotIn(once, Path(door.DATA, "passwords.json").read_text())
        self.assertEqual(self.call("/auth/in", {"name": "sam", "password": once})[0], 403)                      # only to choose another
        self.assertEqual(self.call("/auth/in", {"name": "sam", "password": once, "new": "short"})[0], 400)
        code, r, _ = self.call("/auth/in", {"name": "SAM ", "password": once, "new": "a password of my own"})
        self.assertEqual(code, 303)
        code, r, _ = self.call("/auth/check", cookie=self.cookies(r))
        self.assertEqual((code, r.getheader("X-Auth-Id"), r.getheader("X-Auth-Roles")), (200, "p-sam-local", "admin,analyst"))
        self.assertEqual(self.call("/auth/in", {"name": "sam", "password": once})[0], 401)
        self.assertEqual(self.call("/auth/in", {"name": "sam", "password": "a password of my own"})[0], 303)
        self.assertEqual(self.call("/auth/check")[0], 401)
        self.assertEqual(self.call("/auth/check", cookie=door.COOKIE + "=made-up")[0], 401)

    def test_wrong_passwords_lock_the_name_and_a_form_from_elsewhere_is_refused(self):
        mine = self.local("sam")
        for _ in range(door.NAME_TRIES):
            self.assertEqual(self.call("/auth/in", {"name": "sam", "password": "wrong"})[0], 401)
        self.assertEqual(self.call("/auth/in", {"name": "sam", "password": "a password of my own"})[0], 429)
        self.assertEqual(self.call("/auth/in", {"name": "kim", "password": "x"})[0], 401)      # the others are not locked with it
        self.assertIn("locked for 15 minutes", Path(door.DATA, "audit.log").read_text())
        for origin in ("https://evil.example", ""):
            self.assertEqual(self.call("/auth/in", {"name": "kim", "password": "x"}, origin=origin)[0], 403)
            self.assertEqual(self.call("/auth/team", {"op": "out", "who": "p-sam-local"}, mine, origin)[0], 403)
        self.assertEqual(self.call("/auth/check", cookie=mine)[0], 200)

    def test_the_provider_says_who_and_which_roles(self):
        state, browser = self.provider(oid="ID-of-Alex", preferred_username="alex@example.com", roles=["analyst", "bad role!", 7])
        self.assertEqual(self.call("/oauth2/callback?code=c&state=" + state)[0], 400)      # another browser's sign-in
        state, browser = self.provider(oid="ID-of-Alex", preferred_username="alex@example.com", roles=["analyst", "bad role!", 7])
        code, r, _ = self.call("/oauth2/callback?code=c&state=" + state, cookie=browser)
        self.assertEqual(code, 303)
        self.assertEqual(Provider.asked[-1]["grant_type"], "authorization_code")
        self.assertTrue(Provider.asked[-1]["code_verifier"])
        mine = self.cookies(r).split("; ")[-1]
        code, r, _ = self.call("/auth/check", cookie=mine)
        self.assertEqual((code, r.getheader("X-Auth-Id"), r.getheader("X-Auth-Name"), r.getheader("X-Auth-Roles")),
                         (200, "p-alex-1", "alex@example.com", "analyst"))
        self.assertEqual(self.call("/oauth2/callback?code=c&state=" + state, cookie=browser)[0], 400)      # a state serves once
        for claims, code in (({"oid": "somebody-else"}, 403), ({"oid": "id-of-alex", "nonce": "not ours"}, 502),
                             ({"oid": "id-of-alex", "aud": "another-app"}, 502), ({"oid": "id-of-alex", "exp": 1}, 502)):
            state, browser = self.provider(**claims)
            self.assertEqual(self.call("/oauth2/callback?code=c&state=" + state, cookie=browser)[0], code, claims)
        # asked again when it is time: the roles follow, and someone the provider refuses is out
        key = next(k for k, s in door.SESSIONS.items() if s["at"] == "p-alex-1")
        Provider.claims = {"oid": "id-of-alex", "roles": ["admin"]}
        door.SESSIONS[key]["checked"] = 0
        self.assertEqual(self.call("/auth/check", cookie=mine)[1].getheader("X-Auth-Roles"), "admin")
        door.load(self.cfg)      # a restart keeps the sessions
        self.assertEqual(self.call("/auth/check", cookie=mine)[0], 200)
        Provider.refuse, door.SESSIONS[key]["checked"] = True, 0
        self.assertEqual(self.call("/auth/check", cookie=mine)[0], 401)
        self.assertEqual(self.call("/auth/check", cookie=mine)[0], 401)

    def test_the_administrator_sees_and_ends_sessions(self):
        sam, kim = self.local("sam"), self.local("kim")
        self.assertEqual(self.call("/auth/team", cookie=kim)[0], 403)
        self.assertEqual(self.call("/auth/team", {"op": "out", "who": "p-sam-local"}, kim)[0], 403)
        self.assertEqual(self.call("/auth/team")[0], 303)
        code, _, page = self.call("/auth/team", cookie=sam)
        self.assertEqual(code, 200)
        self.assertIn("alex", page)
        self.assertIn("signed in", page)
        self.assertEqual(self.call("/auth/team", {"op": "out", "who": "p-kim-local"}, sam)[0], 200)
        self.assertEqual(self.call("/auth/check", cookie=kim)[0], 401)
        self.assertEqual(self.call("/auth/check", cookie=sam)[0], 200)
        code, _, page = self.call("/auth/team", {"op": "password", "who": "kim"}, sam)
        once = page.split("<code>")[1].split("</code>")[0]
        self.assertEqual(self.call("/auth/in", {"name": "kim", "password": "a password of my own"})[0], 401)
        self.assertEqual(self.call("/auth/in", {"name": "kim", "password": once, "new": "another of my own"})[0], 303)
        self.assertEqual(self.call("/auth/out", cookie=sam)[0], 303)
        self.assertEqual(self.call("/auth/check", cookie=sam)[0], 401)

    def test_a_space_only_for_its_people(self):
        sam, kim = self.local("sam"), self.local("kim")
        code, r, _ = self.call("/auth/space", {"to": "soc"}, sam)
        self.assertEqual(code, 303)
        there = sam + "; " + self.cookies(r)
        r = self.call("/auth/check", cookie=there)[1]
        self.assertEqual((r.getheader("X-Auth-Id"), r.getheader("X-Auth-Name"), r.getheader("X-Auth-Roles")), ("t-soc", "sam", "analyst"))
        self.assertIn("here", self.call("/auth/space", cookie=there)[2])
        self.assertEqual(self.call("/auth/space", {"to": "soc"}, kim)[0], 403)
        self.assertNotIn("soc", self.call("/auth/space", cookie=kim)[2])
        # the cookie alone, written by somebody who is not of the space, opens nothing
        self.assertEqual(self.call("/auth/check", cookie=kim + "; __Host-nightjar-space=soc")[1].getheader("X-Auth-Id"), "p-kim-local")
        self.assertEqual(self.call("/auth/space", {"to": "soc"}, sam, origin="https://evil.example")[0], 403)
        code, r, _ = self.call("/auth/space", {"to": ""}, there)
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))
        self.assertEqual(self.call("/auth/check", cookie=sam)[1].getheader("X-Auth-Id"), "p-sam-local")


if __name__ == "__main__":
    unittest.main()
