#!/usr/bin/env python3
"""The server of colibri's chat UI: serves index.html and passes the API calls
through to a colibri gateway (`coli serve`), so the page and the API share one
origin (the gateway sends no CORS headers). Standard library only.

    python3 ui/server.py [--port 8790] [--backend http://127.0.0.1:8000]
    coli ui                       (the same, the backend `coli serve`'s default)

Besides the proxy it answers /agents (ui/agents.py: a coding agent opened in a
new terminal window, pointed at colibri) and /v1/responses (ui/responses_shim.py:
the Responses API over the gateway's chat API, for agents that speak only that).
/web/ is the chat's web search (ui/web.py: SearXNG with --searx, else DuckDuckGo).
/models/ is the Models page (ui/models.py): in this process when the gateway is on
this machine, else a models service on the engine's machine (--models-backend);
with neither it answers 404 and the page says the feature is not available.
/projects/ is the coordinator and its worker threads (ui/projects.py): they change files and run
commands, so they answer only a caller on this machine or one that gave the password.
/brand and /brand/logo are the build's name and logo (ui/brand.py), /speech the speech and translation models (ui/speech.py).
COLI_UI_PASSWORD puts a login in front of everything here, for a server reached over a network.
/app/ is what `colibri launch` does, for the page (ui/app.py): a model chosen, set up,
served and shared on this machine, without a terminal (the desktop app's screens). It
answers only this page on this machine, and only when the gateway is on this machine.

Streams (chat in SSE) are passed through chunk by chunk. A confirmed client reset
or failed response write closes upstream. A client that only closes its request
write side can still read its response."""
import argparse, base64, hashlib, hmac, ipaddress, json, os, re, secrets, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agents, apimodels, brand, connectors, docs, office, projects, responses_shim, roles, schedule, speech, web   # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PROXIED = ("/v1/", "/health", "/profile", "/experts", "/power")
MODELS = "/models/"   # the Models page: what fits this machine, search, download and switch models
PROJECTS = "/projects/"   # the coordinator and its threads (ui/projects.py)
APP = "/app/"         # the launch, the access and the apps, as `colibri launch` and `colibri connect` do them
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authorization", "proxy-authenticate", "host", "content-length"}
LOOPBACK = ("127.0.0.1", "localhost", "::1")
SESSION_COOKIE = "coli_ui_session"
LOGIN_COOKIE = "coli_ui_login"
LOGIN_S = 12 * 3600
PASSWORD_MIN = 12
# what a reverse proxy adds to the requests it relays (#3382)
BODY_MAX = max(64 << 20, int(os.environ.get("COLI_MAX_BODY") or 0))     # of a request passed on; the gateway has its own, smaller for JSON
# The page may run only its own scripts, so text of a model that got into it as HTML could not press a button of the
# user's. connect-src is open: the engine's address can be typed in Settings
PAGE_CSP = ("default-src 'self'; script-src %s; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' data: "
            "https://fonts.gstatic.com; img-src 'self' data: blob:; media-src 'self' data: blob:; connect-src 'self' http: https:; "
            "frame-src 'self' http: https:; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
# /frame shows a page a model wrote, as a browser would: any script, picture, library or request. It has no origin of
# ours, so it cannot use this page's login or press its buttons; what a page keeps is kept until it is shown again
FRAME_CSP = ("sandbox allow-scripts allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox allow-downloads "
             "allow-pointer-lock; frame-ancestors 'self'")
FRAME = """<!doctype html><script>
for(const k of ['localStorage','sessionStorage'])Object.defineProperty(window,k,{value:Object.create({
  getItem(k){return Object.hasOwn(this,k)?this[k]:null},setItem(k,v){this[k]=String(v)},removeItem(k){delete this[k]},
  clear(){for(const k of Object.keys(this))delete this[k]},key(i){return Object.keys(this)[i]??null},get length(){return Object.keys(this).length}})});
Object.defineProperty(document,'cookie',{value:'',writable:true});
onmessage=e=>{if(e.source===parent){onmessage=null;document.open();document.write(e.data);document.close()}};
parent.postMessage('ready','*')</script>"""
PROXY_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP")


def host_name(value):
    """the name in a Host header, lower case: `name`, `name:port`, `ipv4:port` or `[ipv6]:port`"""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    if value.count(":") == 1:
        return value.rsplit(":", 1)[0]
    return value


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    backend = None
    models_backend = None   # a models service elsewhere (--models-backend)
    models = None           # ui/models.py in this process (the gateway is on this machine)
    app = None              # ui/app.py in this process (the gateway is on this machine)
    port = 8790
    bind_host = "127.0.0.1"  # what this server listens on (--host)
    allowed_hosts = ()       # more Host names the API paths accept (--allowed-host)
    allow_remote = False     # let a peer on another machine use the page-only routes (--allow-remote-ui)
    proxied_local = False    # a request a reverse proxy relays counts as this machine's (--proxied-as-local)
    proxy_logged = False     # _caller_local's refusal is logged once
    api_key = ""             # gateway API key (COLI_API_KEY); never sent to the browser (#2063)
    session_token = secrets.token_urlsafe(32)   # per-process HttpOnly cookie token for local dashboard loads
    password = ""            # COLI_UI_PASSWORD: one password for everyone who may use this server
    proxy_key = ""           # COLI_UI_PROXY_KEY: what a proxy that has signed the user in proves itself with (docker/team.py)
    logins = {}              # a login cookie's value -> when it ends
    failed = {}              # an address -> when its last wrong passwords came
    login_lock = threading.Lock()
    bench_lock = threading.Lock()   # one speed test at a time: two would measure each other

    def _gateway_key(self):
        if self.api_key:
            return self.api_key
        if self.models is not None and self.backend and (self.backend.hostname or "").lower() in LOOPBACK:
            try:
                return (self.models.gateway_proc() or {}).get("key") or ""
            except Exception:   # noqa: BLE001
                return ""
        return ""

    def _cookie_value(self, name):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k.strip() == name:
                return v.strip()
        return ""

    def _session_auth_header(self):
        """Loopback-only session cookie -> gateway Bearer header (#2063). Keeps the real API
        key out of browser JS/storage while letting the bundled local dashboard talk to an
        API-key-protected gateway on this machine. Never overrides explicit credentials and
        never grants access to remote peers or cross-site origins."""
        if self.headers.get("Authorization") or self.headers.get("x-api-key"):
            return None
        if self.password:       # _route let only a logged-in caller, or one with a key of its own, come here
            key = self._gateway_key() if self._logged_in() else ""
            return ("Bearer " + key) if key else None
        if not self._caller_local():
            return None
        if host_name(self.headers.get("Host")) not in LOOPBACK:
            return None
        origin = self.headers.get("Origin")
        if origin is not None:
            try:
                o = urllib.parse.urlparse(origin)
            except ValueError:
                return None
            if (o.hostname or "").lower() not in LOOPBACK:
                return None
            if o.netloc.lower() != (self.headers.get("Host") or "").strip().lower():
                return None
        tok = self._cookie_value(SESSION_COOKIE)
        if not tok or not self.session_token:
            return None
        if not hmac.compare_digest(tok.encode("utf-8", "surrogateescape"),
                                    self.session_token.encode("utf-8", "surrogateescape")):
            return None
        key = self._gateway_key()
        return ("Bearer " + key) if key else None

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        if code >= 400:   # a refusal may leave the body unread; kept alive, it would parse as the next request (#3381)
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(b)

    def _by_proxy(self):
        given = self.headers.get("X-Nightjar-Proxy-Key") or ""
        return bool(self.proxy_key) and hmac.compare_digest(given.encode("utf-8", "replace"), self.proxy_key.encode())

    def _logged_in(self):
        if self._by_proxy():
            return True
        token = self._cookie_value(LOGIN_COOKIE)
        return bool(self.password and token) and self.logins.get(token, 0) > time.time()

    def _login(self):
        """/login: the password for a cookie. One password, no accounts: whoever has it can do everything here"""
        peer, now = self.client_address[0], time.time()
        if self.command != "POST":
            body = LOGIN_PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.end_headers()
            return self.wfile.write(body)
        n = responses_shim.body_length(self)
        if n is None:
            return
        if n > 4096 or not self._same_origin():
            self.close_connection = True
            return self._json(403, {"error": "not allowed"})
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
            given = str(b.get("password") or "") if isinstance(b, dict) else ""
        except ValueError:
            given = ""
        with self.login_lock:       # many at once count one by one
            for old in [a for a, tries in self.failed.items() if tries[-1] < now - 60]:
                del self.failed[old]
            tries = [t for t in self.failed.get(peer, []) if t > now - 60]
            if len(tries) >= 10:
                return self._json(429, {"error": "Too many attempts. Wait a minute."})
            good = hmac.compare_digest(given.encode("utf-8", "replace"), self.password.encode("utf-8", "replace"))
            if not good:
                self.failed[peer] = tries + [now]
        if not good:
            self.log_error("wrong password")
            return self._json(401, {"error": "Wrong password."})
        self.log_message("logged in")
        for old in [t for t, end in list(self.logins.items()) if end < now]:
            self.logins.pop(old, None)
        token = secrets.token_urlsafe(32)
        self.logins[token] = now + LOGIN_S
        https = (self.headers.get("Origin") or "").startswith("https:")
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.send_header("Set-Cookie", "%s=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d%s" % (
            LOGIN_COOKIE, token, LOGIN_S, "; Secure" if https else ""))
        self.end_headers()

    def _logout(self):
        self.logins.pop(self._cookie_value(LOGIN_COOKIE), None)
        self.log_message("logged out")
        self.close_connection = True      # a body may be unread
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.send_header("Set-Cookie", LOGIN_COOKIE + "=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
        self.end_headers()

    def _same_origin(self):
        """a browser's request names the page it comes from: this server's own, by the name it was reached by"""
        origin = self.headers.get("Origin")
        try:
            return origin is None or urllib.parse.urlparse(origin).netloc.lower() == (self.headers.get("Host") or "").strip().lower()
        except ValueError:
            return False

    def _peer_local(self):
        """the caller is on this machine: its address, which a client cannot choose, and not a header"""
        try:
            ip = ipaddress.ip_address(str(self.client_address[0]).split("%")[0])
            if ip.version == 6 and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            return ip.is_loopback
        except (ValueError, IndexError, TypeError):
            return False

    def _caller_local(self):
        """_peer_local, with no reverse proxy in between (#3382). A proxy on this machine shows a
        loopback peer for every user it serves, and nginx's default Host ($proxy_host) is loopback too,
        so a request carrying a proxy's forwarding headers is a remote user's: no session cookie (it
        sends COLI_API_KEY upstream) and no page-only routes, unless the operator says that proxy
        serves only this machine's users (--proxied-as-local, or COLI_UI_PROXIED_AS_LOCAL=1)"""
        if not self._peer_local():
            return False
        found = [name for name in PROXY_HEADERS if name in self.headers]
        if not found or self.proxied_local:
            return True
        if not Handler.proxy_logged:
            Handler.proxy_logged = True
            self.log_error("a request relayed by a reverse proxy (%s) is not treated as this machine's: no session "
                           "cookie, no gateway key from it, no page-only routes. --proxied-as-local (or "
                           "COLI_UI_PROXIED_AS_LOCAL=1) lifts it, only if everyone who reaches that proxy may use "
                           "them (logged once)", ", ".join(found))
        return False

    def _local_ok(self, post):
        """/agents only for this page: its own Host and Origin (no DNS rebinding, no other site),
        and on a POST a header of its own, which a page elsewhere cannot send without a CORS
        preflight this server never grants. A login cookie is sent only to the name it was given by,
        so a logged-in caller needs only the Origin and the POST's header. The caller must also be on this machine: those
        headers are the caller's to write, so once the server listens beyond loopback a remote
        client sends them too (--allow-remote-ui lifts this, for a UI reached through Docker's
        port mapping or a reverse proxy, where the peer is not loopback)"""
        if self._logged_in():
            return self._same_origin() and (not post or self.headers.get("X-Colibri-UI") == "1"
                                            and (self.headers.get("Content-Type") or "").startswith("application/json"))
        if not (self.allow_remote or self._caller_local()):
            self.log_error("page-only route refused for %s: this server answers only a caller on this machine "
                           "(--allow-remote-ui, or COLI_UI_ALLOW_REMOTE=1, lifts it)", self.client_address[0])
            return False
        hosts = {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port}
        host_raw = (self.headers.get("Host") or "").strip()
        hname = host_name(host_raw)
        if not (host_raw.lower() in hosts or "*" in self.allowed_hosts or (hname and hname in self.allowed_hosts)):
            self.log_error("page-only route refused for Host %r: add it with --allowed-host (or COLI_ALLOWED_HOSTS)",
                           host_raw)
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {"http://" + h for h in hosts}:
            try:
                o = urllib.parse.urlparse(origin)
            except ValueError:
                self.log_error("page-only route refused for Origin %r", origin)
                return False
            oname = (o.hostname or "").lower()
            if not (o.scheme in ("http", "https") and oname and
                    (oname in self.allowed_hosts or ("*" in self.allowed_hosts and o.netloc.lower() == host_raw.lower()))):
                self.log_error("page-only route refused for Origin %r", origin)
                return False
        if post and (self.headers.get("X-Colibri-UI") != "1" or not (self.headers.get("Content-Type") or "").startswith("application/json")):
            return False
        return True

    def _api_host_ok(self):
        """DNS-rebinding guard for the paths this server passes on to the gateway. The gateway
        refuses a Host that is not loopback, but it sees only the Host this proxy writes (the
        client's is dropped, see HOP), so without this a page on another site that re-points its
        name at 127.0.0.1 reaches the gateway through the UI port. Applies only to a server bound
        to this machine: once it listens on 0.0.0.0 or a LAN address the exposure is already
        chosen, as in the gateway's own guard."""
        if (self.bind_host or "").strip("[]").lower() not in LOOPBACK:
            return True
        name = host_name(self.headers.get("Host"))
        return name in LOOPBACK or name in self.allowed_hosts or "*" in self.allowed_hosts

    def _origin_ok(self):
        """A page on another site can POST to the API paths without a preflight, and this proxy drops
        the Origin before the gateway could look at it. So a request that names an Origin runs only
        for this machine's names, this request's own Host or one added with --allowed-host."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        try:
            name = (urllib.parse.urlparse(origin).hostname or "").lower()
        except ValueError:
            return False
        return bool(name) and (name == host_name(self.headers.get("Host")) or name in LOOPBACK
                               or name in self.allowed_hosts or "*" in self.allowed_hosts)

    def _origin_refused(self):
        origin = self.headers.get("Origin")
        self.close_connection = True   # a body may be unread
        self._json(403, {"error": "Origin %r not allowed. Add its host with --allowed-host (or COLI_ALLOWED_HOSTS) "
                                  "if a page there should call this server." % origin})

    def _host_refused(self):
        name = host_name(self.headers.get("Host"))
        self.close_connection = True   # a body may be unread
        self._json(403, {"error": "Host header %r not allowed. Add it with --allowed-host %s (or COLI_ALLOWED_HOSTS), "
                                  "or --allowed-host '*' to accept any host when the UI is reached by a name it "
                                  "cannot predict." % (name, name)})

    def _agents(self, path):
        post = self.command == "POST"
        if not self._local_ok(post):
            return self._json(403, {"error": "solo dalla pagina di colibri su questa macchina"})
        if path == "/agents" and not post:
            return self._json(200, agents.detect())
        if path == "/agents/refresh" and post:
            # the page sends '{}': read it, or it becomes the next request line on this connection
            n = responses_shim.body_length(self)
            if n is None:
                return
            if 0 < n <= 4096:
                self.rfile.read(n)
            else:
                self.close_connection = n > 0
            return self._json(200, agents.detect(force=True))
        if path == "/agents/launch" and post and not roles.can("commands"):
            self.close_connection = True
            return self._json(403, {"ok": False, "message": "Your role on this server does not allow commands."})
        if path == "/agents/launch" and post:
            n = responses_shim.body_length(self)
            if n is None:
                return
            if n <= 0 or n > 4096:
                return self._json(400, {"ok": False, "message": "richiesta non valida"})
            try:
                req = json.loads(self.rfile.read(n))
                assert isinstance(req, dict)
            except (ValueError, AssertionError):
                return self._json(400, {"ok": False, "message": "richiesta non valida"})
            backend = "%s://%s" % (self.backend.scheme, self.backend.netloc)
            # the page's key, else the gateway's own (#3475): the agent talks to that gateway with it
            ok, msg = agents.launch(req.get("agent"), req.get("model"), req.get("folder"),
                                    req.get("key") or self._gateway_key() or "", backend, "http://127.0.0.1:%d" % self.port)
            return self._json(200 if ok else 400, {"ok": ok, "message": msg})
        return self._json(404, {"error": "no such route"})

    def log_message(self, fmt, *args):
        line = re.sub(r"(/projects/login\?)\S*", r"\1...", fmt % args)      # the code and the state of a connector's login
        line = re.sub(r"[\x00-\x1f\x7f-\x9f]", lambda m: "\\x%02x" % ord(m[0]), line)      # a caller does not write to the terminal
        sys.stderr.write("[ui] %s - %s\n" % (self.address_string(), line))

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _static(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/frame":
            body, policy = FRAME.encode(), FRAME_CSP
        elif path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                body = f.read().replace(b"\r\n", b"\n")      # as the browser reads it, or the hashes differ
            policy = PAGE_CSP % " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(s).digest()).decode()
                                         for s in re.findall(rb"<script>(.*?)</script>", body, re.S))
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", policy)
        self.send_header("Referrer-Policy", "same-origin")
        self._session_cookie()
        self.end_headers()
        self.wfile.write(body)

    def _session_cookie(self):
        """the page's session cookie (see _session_auth_header), when the gateway takes a key"""
        if (self._caller_local() and host_name(self.headers.get("Host")) in LOOPBACK
                and self.session_token and self._gateway_key()):
            self.send_header("Set-Cookie",
                             "%s=%s; HttpOnly; SameSite=Strict; Path=/" % (SESSION_COOKIE, self.session_token))

    def _proxy(self, u=None):
        is_gateway = u is None
        u = u or self.backend
        length = responses_shim.body_length(self)
        if length is None:
            return
        if length > BODY_MAX:
            self.close_connection = True
            return self._json(413, {"error": {"message": "too large"}})
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in HOP and k.lower() not in ("origin", "cookie", "x-nightjar-proxy-key", "x-nightjar-user", "x-nightjar-roles")}
        if is_gateway and body and self.command == "POST" and (roles.limit("effort") or roles.limit("tokens")):
            try:      # the Chat tab asks the engine itself: its request is brought within the role's limits here
                asked = json.loads(body)
                body = json.dumps(roles.cap(asked)).encode() if isinstance(asked, dict) else body
            except (ValueError, TypeError):
                return self._json(400, {"error": {"message": "not JSON, or a limit that is not a number"}})
        if is_gateway:
            auth = self._session_auth_header()
            if auth:
                headers["Authorization"] = auth
        path, wrap = self.path, apimodels.same
        if is_gateway and body and self.command == "POST" and path.split("?")[0] == "/v1/chat/completions" and b'"api:' in body:
            try:      # a chat with an API model (apimodels.py): to its service, with the key kept here
                asked = json.loads(body)
                if isinstance(asked, dict) and apimodels.is_api(asked.get("model")):
                    # the key is spent for whoever asks: only this machine or a login, as for the projects
                    if not (self._local_ok(True) and (self._logged_in() or self._caller_local())):
                        self.close_connection = True
                        return self._json(403, {"error": {"message": "API models answer only this machine, or a login"}})
                    u, path, headers, asked, wrap = apimodels.outgoing(asked)
                    body = json.dumps(asked).encode()
            except (ValueError, TypeError) as error:
                return self._json(400, {"error": {"message": str(error)[:400]}})
        conn = responses_shim.gateway_connection(u)

        def unavailable(error):
            msg = ('{"error":{"message":"colibri does not answer at %s: %s"}}' % (u.netloc, error)).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

        try:
            conn.request(self.command, path, body=body, headers=headers)
        except OSError as error:
            conn.close()
            return unavailable(error)
        with responses_shim._cancel_on_disconnect(self, conn) as disconnected:
            try:
                resp = wrap(conn.getresponse())
            except OSError as error:
                if disconnected.is_set():
                    self.close_connection = True
                    return
                return unavailable(error)
            try:
                self.send_response(resp.status, resp.reason)
                for k, v in resp.getheaders():
                    if k.lower() not in HOP and k.lower() not in ("server", "date"):   # send_response wrote ours
                        self.send_header(k, v)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except ConnectionError:
                self.close_connection = True
            finally:
                resp.close()
        if disconnected.is_set():
            self.close_connection = True

    def _web(self, path):
        """the chat's web search: /web/status, /web/search?q=&n=, /web/page?url=&max="""
        if not self._local_ok(False):
            return self._json(403, {"error": "solo dalla pagina di colibri su questa macchina"})
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        try:
            if path == "/web/status":
                return self._json(200, web.status())
            if path == "/web/search":
                return self._json(200, web.search(q.get("q", ""), int(q.get("n", 6))))
            if path == "/web/page":
                return self._json(200, web.page(q.get("url", ""), int(q.get("max", 5000))))
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:   # noqa: BLE001 - the network's errors, said to the page
            return self._json(502, {"error": "%s: %s" % (type(e).__name__, e)})
        return self._json(404, {"error": "no such route"})

    def _models(self):
        """the Models page: only for this page, like /agents (it downloads and restarts the server)"""
        post = self.command == "POST"
        if not self._local_ok(post):
            return self._json(403, {"error": "solo dalla pagina di colibri su questa macchina"})
        if self.models_backend is not None:
            return self._proxy(self.models_backend)
        if self.models is None:
            return self._json(404, {"error": {"message": "no models service on this server (--models-backend)"}})
        n = responses_shim.body_length(self)
        if n is None:
            return
        if n > 65536:
            return self._json(413, {"error": "richiesta troppo grande"})
        u = urllib.parse.urlparse(self.path)
        code, obj = self.models.handle(self.command, u.path, u.query, self.rfile.read(n) if n else b"")
        return self._json(code, obj)

    def _bench(self):
        """/bench: the chat page's /benchmark, coli speedtest (speedtest.py) against the gateway. A
        stream of progress lines, then the report and its issue link. Only this page, and only a
        gateway on this machine: the report describes the hardware the test runs on. Closing the
        page ends the test at its next step (the stream's write fails)."""
        # The request's body is read first, whatever the answer: a connection closed with bytes still unread is
        # reset by the system, and the client loses the answer it was reading (macOS CI, ConnectionResetError).
        n = responses_shim.body_length(self)
        if n is None:
            return
        if n > 1 << 20:
            self.close_connection = True
            return self._json(413, {"error": "richiesta troppo grande"})
        if n:
            self.rfile.read(n)
        if not self._local_ok(True) or self.headers.get("X-Colibri-UI") != "1":
            return self._json(403, {"error": "solo dalla pagina di colibri su questa macchina"})
        if (self.backend.hostname or "").lower() not in LOOPBACK:
            return self._json(400, {"error": "Il test misura questa macchina: il motore deve girare qui."})
        try:
            import models     # noqa: F401 - puts colibri's own modules on the path
            import speedtest
        except ImportError as e:
            return self._json(404, {"error": "no speed test in this tree (%s)" % e})
        if not Handler.bench_lock.acquire(blocking=False):
            return self._json(409, {"error": "Un test di velocità è già in corso."})
        try:
            full = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("full") == ["1"]
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            def emit(obj):
                self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
                self.wfile.flush()
            base = "%s://%s" % (self.backend.scheme, self.backend.netloc)
            try:
                report = speedtest.run(base, self._gateway_key() or None, full=full,
                                       progress=lambda m: emit({"progress": m}))
                emit({"text": speedtest.render(report),
                      "url": speedtest.issue_url(report, "/benchmark in the chat page")})
            except (OSError, ValueError) as e:
                try:
                    emit({"error": str(e) or type(e).__name__})
                except OSError:
                    pass   # the page is gone
        finally:
            Handler.bench_lock.release()

    def _app(self):
        """what `colibri launch` does (ui/app.py): only for this page on this machine, like /models"""
        post = self.command == "POST"
        if not self._local_ok(post):
            return self._json(403, {"error": "solo dalla pagina di colibri su questa macchina"})
        if self.app is None:
            return self._json(404, {"error": "no launch control on this server (the gateway is on another machine)"})
        n = responses_shim.body_length(self)
        if n is None:
            return
        if n > 65536:
            return self._json(413, {"error": "richiesta troppo grande"})
        u = urllib.parse.urlparse(self.path)
        code, obj = self.app.handle(self.command, u.path, u.query, self.rfile.read(n) if n else b"")
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        if u.path == "/app/state":   # a launch may have set a key since the page loaded
            self._session_cookie()
        self.end_headers()
        self.wfile.write(b)

    def _projects(self, path):
        """the projects: they run commands, so never for another machine without the password (--allow-remote-ui
        alone does not open them)"""
        post = self.command == "POST"
        if not (self._local_ok(post) and (self._logged_in() or self._caller_local())):
            self.close_connection = True
            return self._json(403, {"error": "projects answer only this machine, or a login (COLI_UI_PASSWORD)"})
        n = responses_shim.body_length(self)
        if n is None:
            return
        if n > 32 << 20:
            self.close_connection = True
            return self._json(413, {"error": "too large"})
        u = urllib.parse.urlparse(self.path)
        auth = self.headers.get("Authorization") or ""
        code, obj = projects.handle(self.command, path, dict(urllib.parse.parse_qsl(u.query)),
                                    self.rfile.read(n) if n else b"", auth[7:] if auth.startswith("Bearer ") else "")
        try:
            return self._json(code, obj)
        except ConnectionError:      # the page left while it waited for news
            self.close_connection = True

    def _brand(self, path):
        """/brand (its name: the login page shows it too; a POST changes it), /brand/logo and /speech"""
        if self.command == "GET":
            if path == "/brand":
                who = roles.facts() if self._by_proxy() else {"login": True} if self._logged_in() else {}
                return self._json(200, dict(brand.brand(), **who))
            if path == "/speech":
                return self._json(200, speech.status())
            if path != "/brand/logo":
                return self._json(404, {"error": "no such route"})
            with open(brand.LOGO, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        n = responses_shim.body_length(self)
        if n is None:
            return
        if (n > 65536 or not self._local_ok(False) or self.headers.get("X-Colibri-UI") != "1"
                or not (self._logged_in() or self._caller_local())):
            self.close_connection = True
            return self._json(413 if n > 65536 else 403, {"error": "not allowed, or too large"})
        try:
            d = json.loads(self.rfile.read(n))
            d = d if isinstance(d, dict) else {}
            return self._json(200, speech.install(d.get("kind")) if path == "/speech" else brand.set_brand(d))
        except (ValueError, OSError) as e:
            return self._json(400, {"error": str(e)[:400]})

    def _doc(self):
        """/doc/extract: a document's text for the chat (docs.py); /doc/make: the Word, Excel or PowerPoint file, by the
        name's ending, of the text sent (office.py). Only this page, which sends X-Colibri-UI (a
        page elsewhere cannot without a CORS preflight this server never grants)"""
        if not self._local_ok(False) or self.headers.get("X-Colibri-UI") != "1":
            # a small body is read before the refusal, as _bench does: a connection closed with bytes unread is
            # reset by the system and the client loses the 403 (Windows CI, ConnectionAbortedError)
            size = (self.headers.get("Content-Length") or "0").strip()
            if size.isdigit() and int(size) <= 1 << 20 and not self.headers.get("Transfer-Encoding"):
                self.rfile.read(int(size))
            else:
                self.close_connection = True
            return self._json(403, {"error": "solo dalla pagina di colibri su questa macchina"})
        n = responses_shim.body_length(self)
        if n is None:
            return
        if n <= 0:
            return self._json(400, {"error": "file vuoto"})
        if n > docs.MAX_BYTES:
            self.close_connection = True   # the body stays unread
            return self._json(413, {"error": "file troppo grande (al massimo %d MB)" % (docs.MAX_BYTES >> 20)})
        data = self.rfile.read(n)
        name = urllib.parse.unquote(self.headers.get("X-File-Name") or "documento")
        try:
            if urllib.parse.urlparse(self.path).path == "/doc/make":
                body = office.MAKE[os.path.splitext(name)[1]](data.decode("utf-8"))
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            return self._json(200, docs.extract(name, data))
        except Exception as e:   # noqa: BLE001 - a file it cannot read, said to the page
            return self._json(400, {"error": str(e) or type(e).__name__})

    def _route(self):
        path = urllib.parse.urlparse(self.path).path
        if self._by_proxy():
            roles.seen(self.headers.get("X-Nightjar-Roles"), self.headers.get("X-Nightjar-User"))
            # a tab opened in one space, after another tab changed it: what was written for one does not land in the other
            if self.headers.get("X-Nightjar-Space", roles.SPACE) != roles.SPACE:
                self.close_connection = True
                return self._json(409, {"error": "This tab was opened in another space: reload it."})
        if self.password:
            if path == "/login" and self._by_proxy():
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            if path == "/login":
                return self._login()
            # the browser back from a connector's login brings no cookie (SameSite), but the login's own secret
            open_ = self.command == "GET" and path in ("/brand", "/brand/logo", "/projects/login")
            # a program with the gateway's key: the gateway checks it. Without a key set there, nobody would
            keyed = path.startswith("/v1/") and self.headers.get("Authorization") and self._gateway_key()
            if not (open_ or keyed or self._logged_in()):
                self.close_connection = True
                if self.command == "GET" and path in ("/", "/index.html"):
                    self.send_response(303)
                    self.send_header("Location", "/login")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                return self._json(401, {"error": "log in first"})
            if self._logged_in() and self.command != "GET" and not self._same_origin():
                return self._origin_refused()
            if path == "/logout" and self.command == "POST":
                return self._logout()
        elif path == "/login":
            self.path = path = "/"
        if (path.startswith(PROXIED) or path == "/v1/responses") and not (self.password or self._api_host_ok()):
            return self._host_refused()
        if ((path.startswith(PROXIED) or path == "/v1/responses") and self.command not in ("GET", "HEAD")
                and not self._origin_ok()):
            return self._origin_refused()
        if path in ("/doc/extract", "/doc/make") and self.command == "POST":
            self._doc()
        elif path == "/bench" and self.command == "POST":
            self._bench()
        elif path.startswith("/web/") and self.command == "GET":
            self._web(path)
        elif path == "/v1/responses" and self.command == "POST" and (roles.limit("effort") or roles.limit("tokens")):
            self.close_connection = True      # the shim reads its own body: a role with limits uses the chat API
            self._json(403, {"error": "Your role on this server has limits: use the chat API."})
        elif path == "/v1/responses" and self.command == "POST":
            responses_shim.serve(self, self.backend, auth=self._session_auth_header())   # Codex: the Responses API over colibri's chat API
        elif path == "/agents" or path.startswith("/agents/"):
            self._agents(path)
        elif path.startswith(PROXIED):
            self._proxy()
        elif path.startswith(MODELS):
            self._models()
        elif path.startswith(APP):
            self._app()
        elif path == "/projects/login" and self.command == "GET" and (self.password or self._api_host_ok()):
            body = connectors.logged_in(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif path.startswith(PROJECTS):
            self._projects(path)
        elif path.split("/")[1] in ("brand", "speech"):
            self._brand(path)
        elif self.command == "GET":
            self._static()
        else:
            self.send_error(405)

    do_GET = do_POST = do_DELETE = do_PUT = _route

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()


LOGIN_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Sign in</title><style>:root{color-scheme:light dark}body{font:16px system-ui,sans-serif;display:grid;place-items:center;
min-height:100vh;margin:0}form{display:grid;gap:14px;width:min(320px,86vw)}img{max-height:64px;max-width:100%;justify-self:start}
h1{font-size:22px;margin:0}input,button{font:inherit;padding:10px 12px;border-radius:8px;border:1px solid #8888}
button{background:#283583;color:#fff;border:0;cursor:pointer}p{margin:0;min-height:1.4em}</style>
<form><img src="/brand/logo" alt=""><h1 id="n">Sign in</h1><label for="p">Password</label>
<input id="p" type="password" autocomplete="current-password" autofocus required><button>Sign in</button><p id="e" role="alert"></p></form>
<script>const $=i=>document.getElementById(i);
fetch('/brand').then(r=>r.json()).then(b=>{$('n').textContent=document.title=b.name});
document.forms[0].onsubmit=async e=>{e.preventDefault();$('e').textContent='';
try{const r=await fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:$('p').value})});
if(r.ok)location.href='/';else $('e').textContent=(await r.json()).error}catch(x){$('e').textContent='The server does not answer.'}}</script>"""


def _server_moved(base, key):
    """ui/app.py launched a model: the page's API goes to it now, with its key"""
    Handler.backend = urllib.parse.urlparse(base)
    Handler.api_key = key or ""
    if Handler.models is not None:
        u = Handler.backend
        Handler.models.CFG.gateway = "%s://%s" % (u.scheme or "http", u.netloc)
        Handler.models.CFG.host, Handler.models.CFG.port = u.hostname or "127.0.0.1", u.port or 80


def _alive(pid):
    """a process that runs: the gateway a model switch started is this process's child, and once
    it exits it stays in /proc as a zombie until reaped"""
    try:
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        return False
    if os.path.isdir("/proc/self"):
        return os.path.exists("/proc/%d" % pid)
    try:   # macOS: no /proc; a child that ended was reaped just above
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _parent_watch(pid):
    """a function that returns once the process pid has ended. Windows: a handle to the process
    taken now and waited on (a pid reused later is another process); elsewhere this process's
    parent polled, which changes when pid ends (this UI is its child)"""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        h = k32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE

        def gone():
            while h:
                r = k32.WaitForSingleObject(h, 1000)
                if r == 0:   # WAIT_OBJECT_0: it ended
                    return
                if r != 0x102:   # not WAIT_TIMEOUT: the wait failed, its pid decides
                    break
            while _pid_runs(pid):   # no handle (gone already, or not ours to wait on)
                time.sleep(1)
        return gone

    def gone():
        while os.getppid() == pid:
            time.sleep(1)
    return gone


def _pid_runs(pid):
    """Windows: the process pid still runs (a handle with the least access, its exit code)"""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_uint32(0)
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == 259   # STILL_ACTIVE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--backend", default=os.environ.get("COLIBRI_BACKEND", "http://127.0.0.1:8000"),
                    help="the colibri gateway (coli serve)")
    ap.add_argument("--models-backend", default=os.environ.get("COLIBRI_MODELS_BACKEND", ""),
                    help="the models service on the engine's machine (python3 ui/models.py there), "
                         "when the gateway is elsewhere")
    ap.add_argument("--models-dir", action="append", default=[],
                    help="where models are, for the Models page (default: colibri's own folder)")
    ap.add_argument("--searx", default=os.environ.get("COLIBRI_SEARX", ""),
                    help="a SearXNG instance for web search (default: DuckDuckGo's HTML results)")
    ap.add_argument("--allowed-host", action="append",
                    default=[h.strip() for h in os.environ.get("COLI_ALLOWED_HOSTS", "").split(",") if h.strip()],
                    help="a Host name the gateway's API paths accept besides loopback, for a UI reached through a "
                         "reverse proxy or a tunnel name (repeatable; or COLI_ALLOWED_HOSTS; '*' accepts any)")
    ap.add_argument("--allow-remote-ui", action="store_true",
                    default=os.environ.get("COLI_UI_ALLOW_REMOTE") == "1",
                    help="let a caller on another machine use the page-only routes (/agents, /models, /web, "
                         "/doc/extract): they download and switch models and open agents, and are answered "
                         "only to this machine unless this is set (or COLI_UI_ALLOW_REMOTE=1)")
    ap.add_argument("--proxied-as-local", action="store_true",
                    default=os.environ.get("COLI_UI_PROXIED_AS_LOCAL") == "1",
                    help="treat a request that a reverse proxy on this machine relays (X-Forwarded-For, Forwarded, "
                         "X-Real-IP, ...) as this machine's: the dashboard session cookie, which sends COLI_API_KEY "
                         "to the gateway, and the page-only routes. Set it (or COLI_UI_PROXIED_AS_LOCAL=1) only if "
                         "everyone who can reach that proxy may use them")
    ap.add_argument("--exit-with-parent", type=int, default=0, metavar="PID",
                    help="exit when the process PID (`coli web`, this UI's parent) ends, however it ends "
                         "(coli stop, Ctrl-C, a crash)")
    ap.add_argument("--exit-with-stdin", action="store_true",
                    help="exit when stdin closes (an older `coli web`; on Windows: when the parent ends)")
    a = ap.parse_args()
    if a.exit_with_parent or a.exit_with_stdin:
        if a.exit_with_parent or os.name == "nt":
            # No read of stdin: on Windows a read that waits on the pipe holds it, and what else
            # touches that pipe waits with it, a child process that inherits it among them.
            gone = _parent_watch(a.exit_with_parent or os.getppid())
        else:
            def gone():
                try:
                    while sys.stdin.read(4096):
                        pass
                except (OSError, ValueError):
                    pass

        def watch():
            gone()
            # `coli web` is gone. The Models page may have stopped it to start the gateway on
            # another model (models.LIFE): then this UI follows the new gateway's process instead
            life = getattr(Handler.models, "LIFE", None) or {}
            while life.get("switching") or life.get("pid"):
                if not life.get("switching") and not _alive(life["pid"]):
                    break
                time.sleep(1)
            projects.shutdown()
            os._exit(0)
        threading.Thread(target=watch, daemon=True).start()
    web.SEARX = a.searx
    Handler.backend = urllib.parse.urlparse(a.backend)
    Handler.models_backend = urllib.parse.urlparse(a.models_backend) if a.models_backend else None
    Handler.port = a.port
    Handler.bind_host = a.host
    Handler.allowed_hosts = tuple(h.strip().lower() for h in a.allowed_host if h and h.strip())
    if "*" in Handler.allowed_hosts:
        print("WARNING: --allowed-host '*' accepts ANY Host header (DNS-rebinding guard disabled)", file=sys.stderr)
    Handler.allow_remote = a.allow_remote_ui
    Handler.proxied_local = a.proxied_as_local
    Handler.api_key = os.environ.get("COLI_API_KEY") or ""
    Handler.session_token = secrets.token_urlsafe(32)
    Handler.proxy_key = os.environ.get("COLI_UI_PROXY_KEY") or ""
    if Handler.proxy_key and len(Handler.proxy_key) < 32:
        ap.error("COLI_UI_PROXY_KEY: at least 32 characters")
    Handler.password = os.environ.get("COLI_UI_PASSWORD") or Handler.proxy_key
    if Handler.password and len(Handler.password) < PASSWORD_MIN:
        ap.error("COLI_UI_PASSWORD: at least %d characters" % PASSWORD_MIN)
    if a.allow_remote_ui and not Handler.password and a.host.strip("[]").lower() not in LOOPBACK:
        print("WARNING: --allow-remote-ui: any machine that can reach %s:%d can download and switch models and "
              "open agents here, with no key" % (a.host, a.port), file=sys.stderr)
    if not a.models_backend and Handler.backend.hostname in ("127.0.0.1", "localhost", "::1"):
        try:   # the gateway is on this machine: the Models page is served from here
            import models
            models.start(a.backend, a.models_dir)
            Handler.models = models
        except Exception as e:   # noqa: BLE001 - a tree without colibri's setup modules: no Models page
            print("colibri UI: no Models page (%s: %s)" % (type(e).__name__, e), file=sys.stderr)
        try:   # and the launch: a model set up, served and shared from the page
            import app
            app.start(_server_moved, lambda: Handler.backend)
            Handler.app = app
            if not Handler.api_key:
                Handler.api_key = app.configured_key()
        except Exception as e:   # noqa: BLE001 - a tree without colibri's launch modules: no launch control
            print("colibri UI: no launch control (%s: %s)" % (type(e).__name__, e), file=sys.stderr)
    try:      # only a team's server has roles (docker/team.py): its proxy says who the person is
        roles.start(os.environ.get("COLI_UI_ROLES") if Handler.proxy_key else "", os.path.join(brand.home(), "roles.json"), Handler.proxy_key)
    except ValueError as e:
        ap.error("COLI_UI_ROLES: %s" % e)
    projects.start(os.path.join(brand.home(), "projects"),
                   lambda: (Handler.backend, Handler._gateway_key(Handler)), Handler.models)
    schedule.start(os.path.join(brand.home(), "schedule.json"), projects.do)
    threading.Thread(target=schedule.loop, daemon=True).start()

    class UIServer(ThreadingHTTPServer):
        request_queue_size = 64
    srv = UIServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print("colibri UI: http://%s:%d  (the gateway: %s)" % (a.host, a.port, a.backend), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        projects.shutdown()


if __name__ == "__main__":
    main()
