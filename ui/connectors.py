"""Connectors: tools of other programs and services for the threads and the chats, over MCP (Model Context Protocol).

A connector is a web address (Streamable HTTP) or a command this computer runs (stdio). The user adds it on the page,
from the short list here, by address or command, or by pasting the `mcpServers` JSON other apps use. One that wants a
login gets it in the browser (OAuth 2.1 with PKCE; the app registers itself where the service lets it). Everything is
in <colibri's home>/connectors.json, readable by this user only; keys and tokens never go to the page.

A tool reaches the model as mcp__<connector>__<tool>. Each call is asked for like a command is, whatever the service
says of the tool. When all the tools together would fill a small context, the model gets two tools instead: one that
finds a tool, one that calls it. Standard library only."""
import base64
import collections
import hashlib
import html
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import roles
import tools

VERSION = "2025-06-18"
TIMEOUT = 120
ANSWER_MAX = 20 << 20
TOOLS_MAX = 200           # of one connector
LIST = [
    {"id": "microsoft-learn", "name": "Microsoft Learn", "url": "https://learn.microsoft.com/api/mcp",
     "about": "Microsoft and Azure documentation"},
    {"id": "github", "name": "GitHub", "url": "https://api.githubcopilot.com/mcp/", "needs": ["token"],
     "about": "Repositories, issues, pull requests, code scanning alerts"},
    {"id": "atlassian", "name": "Atlassian", "url": "https://mcp.atlassian.com/v1/mcp", "login": True,
     "about": "Jira and Confluence"},
    {"id": "sentinel", "name": "Microsoft Sentinel", "url": "https://sentinel.microsoft.com/mcp/data-exploration", "login": True,
     "needs": ["client_id"], "about": "Tables and KQL queries of the Sentinel data lake"},
    {"id": "falcon", "name": "CrowdStrike Falcon", "command": "uvx falcon-mcp==0.20.2", "about": "Detections, hosts, intelligence",
     "needs": ["FALCON_CLIENT_ID", "FALCON_CLIENT_SECRET", "FALCON_BASE_URL"]},
    {"id": "deepwiki", "name": "DeepWiki", "url": "https://mcp.deepwiki.com/mcp", "about": "Questions about public GitHub repositories"},
    {"id": "context7", "name": "Context7", "url": "https://mcp.context7.com/mcp", "about": "Up-to-date documentation of libraries"},
    {"id": "hugging-face", "name": "Hugging Face", "url": "https://huggingface.co/mcp", "about": "Models, datasets and papers"}]

LOCK = threading.RLock()
LIVE = {}                 # id -> the open Http or Stdio
LOGINS = {}               # an OAuth state -> what its code is exchanged with


# ---------------------------------------------------------------- what is kept
def _file():
    import brand
    return os.path.join(brand.home(), "connectors.json")


def load():
    try:
        with open(_file(), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def store(rows):
    path = _file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))      # mkstemp's files are this user's only
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def find(cid):
    c = next((c for c in load() if c["id"] == cid), None)
    if c is None:
        raise ValueError("no such connector")
    return c


def patch(cid, **fields):
    with LOCK:
        rows = load()
        for c in rows:
            if c["id"] == cid:
                c.update(fields)
        store(rows)


def listing():
    """what the page shows: no key, no token, only the names of the settings"""
    rows = load()
    return {"list": [p for p in LIST if all(p["id"] != c["id"] for c in rows)], "clients": tools.clients(), "connectors": [
        {"id": c["id"], "name": c["name"], "client": c.get("client") or "", "at": c.get("url") or c["command"], "local": "command" in c, "on": bool(c.get("on")),
         "from": c.get("from"), "env": sorted(c.get("env") or {}), "login": bool(c.get("login")), "ready": "tools" in c,
         "tools": [{"name": t["name"], "about": t["about"][:300], "on": t["name"] not in (c.get("off") or [])} for t in c.get("tools") or []]}
        for c in rows]}


# ---------------------------------------------------------------- the two ways to talk
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):      # it would take the key along to another host
        return None


OPEN = urllib.request.build_opener(NoRedirect)


def safe_url(url):
    u = urllib.parse.urlparse(str(url).strip())
    if u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1")) or not u.hostname:
        raise ValueError("an https address, or an http one of this computer")
    return u.geturl()


class LoginNeeded(ValueError):
    pass


class Http:
    def __init__(self, c):
        self.cid, self.url, self.session, self.n = c["id"], c["url"], None, 0

    def headers(self):
        c = find(self.cid)
        out = dict(c.get("headers") or {}, **{"Content-Type": "application/json", "User-Agent": "nightjar",
                                              "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": VERSION})
        key = token(c) if c.get("oauth") else c.get("token")
        if key:
            out["Authorization"] = "Bearer " + key
        if self.session:
            out["Mcp-Session-Id"] = self.session
        return out

    def send(self, message, again=True):
        try:
            r = OPEN.open(urllib.request.Request(self.url, json.dumps(message).encode(), self.headers()), timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            with e:
                if e.code == 401:
                    if again and find(self.cid).get("oauth", {}).get("refresh"):
                        refresh(find(self.cid))
                        return self.send(message, False)
                    patch(self.cid, login=True, challenge=(e.headers.get("WWW-Authenticate") or "")[:2000])
                    raise LoginNeeded("it wants a login") from None
                if e.code == 404 and self.session and again and message.get("method") != "initialize":      # its session ended
                    self.session = None
                    hello(self)
                    return self.send(message, False)
                raise ValueError("it answers %d: %s" % (e.code, e.read(500).decode("utf-8", "replace"))) from None
        with r:
            self.session = r.headers.get("Mcp-Session-Id") or self.session
            if "id" not in message:
                return None
            if "text/event-stream" not in (r.headers.get("Content-Type") or ""):
                return json.loads(r.read(ANSWER_MAX))
            data, size = [], 0
            for line in r:
                size += len(line)
                if size > ANSWER_MAX:
                    raise ValueError("the answer is too large")
                line = line.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line and data:
                    m, data = json.loads("\n".join(data)), []
                    if isinstance(m, dict) and m.get("id") == message["id"] and "method" not in m:
                        return m
            raise ValueError("the connection ended before the answer")

    def rpc(self, method, params):
        with LOCK:
            self.n += 1
            n = self.n
        return self.send({"jsonrpc": "2.0", "id": n, "method": method, "params": params})

    def note(self, method):
        self.send({"jsonrpc": "2.0", "method": method})

    def alive(self):
        return True

    def close(self):
        pass


class Stdio:
    def __init__(self, c):
        self.n, self.waits, self.said, self.lock = 0, {}, collections.deque(maxlen=20), threading.Lock()
        words = c["command"] if isinstance(c["command"], list) else shlex.split(c["command"], posix=os.name != "nt")
        program = shutil.which(words[0])      # npx is npx.cmd on Windows
        if not program:
            raise ValueError("the program %s is not installed here" % words[0])
        env = {k: v for k, v in os.environ.items() if k.upper() not in tools.SECRETS}
        own = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        self.proc = subprocess.Popen([program] + words[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=dict(env, **(c.get("env") or {})), cwd=c.get("cwd") or os.path.expanduser("~"), **own)
        threading.Thread(target=self.read, daemon=True).start()
        threading.Thread(target=lambda: [self.said.append(x.decode("utf-8", "replace").rstrip()[:300]) for x in self.proc.stderr],
                         daemon=True).start()

    def read(self):
        for line in self.proc.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if not isinstance(m, dict):
                continue
            if "method" in m:
                if "id" in m:      # it asks this side: it may only know that this side is there
                    try:
                        self.write(dict({"jsonrpc": "2.0", "id": m["id"]}, **({"result": {}} if m["method"] == "ping" else
                                   {"error": {"code": -32601, "message": "not supported"}})))
                    except OSError:
                        break
                continue
            wait = self.waits.pop(m.get("id"), None)
            if wait:
                wait[1] = m
                wait[0].set()
        for wait in list(self.waits.values()):
            wait[0].set()

    def write(self, m):
        with self.lock:
            self.proc.stdin.write(json.dumps(m).encode() + b"\n")
            self.proc.stdin.flush()

    def rpc(self, method, params):
        with LOCK:
            self.n += 1
            n, wait = self.n, [threading.Event(), None]
            self.waits[n] = wait
        try:
            self.write({"jsonrpc": "2.0", "id": n, "method": method, "params": params})
            wait[0].wait(TIMEOUT)
        except OSError:
            pass
        finally:
            self.waits.pop(n, None)
        if wait[1] is None:
            raise ValueError(("it did not answer in %d s" % TIMEOUT) if self.alive() else
                             "the program ended: " + (" ".join(list(self.said)[-5:]) or "it said nothing"))
        return wait[1]

    def note(self, method):
        self.write({"jsonrpc": "2.0", "method": method})

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        tools.kill(self.proc)
        self.proc.wait()


def result(m):
    if not isinstance(m, dict):
        raise ValueError("not an MCP server")
    if m.get("error"):
        raise ValueError(str((m["error"] or {}).get("message") or m["error"])[:600])
    return m.get("result") or {}


def hello(link):
    result(link.rpc("initialize", {"protocolVersion": VERSION, "capabilities": {}, "clientInfo": {"name": "nightjar", "version": "1"}}))
    link.note("notifications/initialized")


def link_of(cid):
    roles.need("connectors")
    with LOCK:
        link = LIVE.get(cid)
        if link and link.alive():
            return link
        c = find(cid)
        if not c.get("url"):
            roles.need("commands")      # this one is a program started here
        link = LIVE[cid] = Http(c) if c.get("url") else Stdio(c)
    try:
        hello(link)
    except BaseException:
        close(cid)
        raise
    return link


def close(cid):
    with LOCK:
        link = LIVE.pop(cid, None)
    if link:
        link.close()


def shutdown():
    for cid in list(LIVE):
        close(cid)


def refresh_tools(cid):
    """asks the connector for its tools and keeps the list: the model is told it without a connection being open"""
    close(cid)
    link, out, cursor = link_of(cid), [], None
    while len(out) < TOOLS_MAX:
        d = result(link.rpc("tools/list", {"cursor": cursor} if cursor else {}))
        for t in d.get("tools") or []:
            about = " ".join(str(t.get("description") or t.get("title") or "").split())
            params = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object", "properties": {}}
            out.append({"name": str(t["name"]), "about": about[:1024], "params": {k: v for k, v in params.items() if k != "$schema"},
                        "reads": (t.get("annotations") or {}).get("readOnlyHint") is True})
        cursor = d.get("nextCursor")
        if not cursor:
            break
    patch(cid, tools=out[:TOOLS_MAX], login=False)
    return len(out)


# ---------------------------------------------------------------- the login (OAuth 2.1, RFC 9728, 8414, 7591, PKCE)
def local(url):
    return urllib.parse.urlparse(url).hostname in ("127.0.0.1", "localhost", "::1")


def service_url(url, c):
    """an address a connector named: one on the web cannot send this computer to its own services"""
    if local(url) and not local(c["url"]):
        raise ValueError("this service names an address of this computer: refused")
    return safe_url(url)


def get_json(url, c):
    try:
        with OPEN.open(urllib.request.Request(service_url(url, c), headers={"Accept": "application/json", "User-Agent": "nightjar"}), timeout=20) as r:
            d = json.loads(r.read(1 << 20))
            return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def post_form(url, fields, as_json=False):
    body = json.dumps(fields).encode() if as_json else urllib.parse.urlencode(fields).encode()
    kind = "application/json" if as_json else "application/x-www-form-urlencoded"
    try:
        with OPEN.open(urllib.request.Request(safe_url(url), body, {"Content-Type": kind, "Accept": "application/json",
                                                                    "User-Agent": "nightjar"}), timeout=30) as r:
            return json.loads(r.read(1 << 20))
    except urllib.error.HTTPError as e:
        with e:
            raise ValueError("the login service answers %d: %s" % (e.code, e.read(300).decode("utf-8", "replace"))) from None


def login_service(c):
    """(the authorization server's metadata, the scopes, the resource) of a connector's address"""
    u = urllib.parse.urlparse(c["url"])
    top, path = "%s://%s" % (u.scheme, u.netloc), u.path.rstrip("/")
    said = re.search(r'resource_metadata="([^"]+)"', c.get("challenge") or "")
    about = next((d for d in map(lambda x: get_json(x, c), ([said[1]] if said else []) + [
        top + "/.well-known/oauth-protected-resource" + path, top + "/.well-known/oauth-protected-resource"]) if d), {})
    issuer = (about.get("authorization_servers") or [top])[0].rstrip("/")
    i = urllib.parse.urlparse(issuer)
    base = "%s://%s" % (i.scheme, i.netloc)
    meta = next((d for d in map(lambda x: get_json(x, c), (base + "/.well-known/oauth-authorization-server" + i.path,
                                           base + "/.well-known/openid-configuration" + i.path,
                                           issuer + "/.well-known/openid-configuration")) if d and d.get("authorization_endpoint")), None)
    if not meta:
        raise ValueError("it does not say where to log in: use a token instead")
    for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
        if meta.get(k):
            service_url(meta[k], c)
    r = urllib.parse.urlparse(str(about.get("resource") or top))
    if (r.scheme, r.netloc.lower()) != (u.scheme, u.netloc.lower()):      # RFC 9728: the token would be good for somebody else's service
        raise ValueError("it asks for a login to another service (%s): refused" % r.netloc)
    scope = re.search(r'scope="([^"]+)"', c.get("challenge") or "")
    return meta, scope[1] if scope else " ".join(about.get("scopes_supported") or []), about.get("resource") or c["url"]


def login(cid, origin):
    """the address the browser goes to; the service sends it back to /projects/login with a code"""
    c, back = find(cid), origin + "/projects/login"
    meta, scope, resource = login_service(c)
    client = {"client_id": c.get("client_id"), "client_secret": c.get("client_secret")}
    if not client["client_id"]:
        if not meta.get("registration_endpoint"):
            raise ValueError("this service needs an application of yours: register one with the address %s and give its client ID" % back)
        made = post_form(meta["registration_endpoint"], {
            "client_name": "Nightjar", "redirect_uris": [back], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"}, as_json=True)
        client = {k: made.get(k) for k in ("client_id", "client_secret")}
    if urllib.parse.urlparse(meta["authorization_endpoint"]).hostname == "login.microsoftonline.com":
        resource = None      # Entra takes the resource from the scope, and refuses both
        scope += " offline_access"
    state, proof = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    now = time.time()
    with LOCK:
        for old in [k for k, v in LOGINS.items() if v["t"] < now - 900]:
            del LOGINS[old]
        LOGINS[state] = dict(client, t=now, cid=cid, back=back, proof=proof, at=meta["token_endpoint"], resource=resource)
    ask = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": back, "state": state,
           "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).rstrip(b"=").decode(),
           "code_challenge_method": "S256", "scope": scope, "resource": resource}
    where = safe_url(meta["authorization_endpoint"])
    return where + ("&" if "?" in where else "?") + urllib.parse.urlencode({k: v for k, v in ask.items() if v})


def keep_token(cid, d, own):
    if not d.get("access_token"):
        raise ValueError("the login service gave no token")
    patch(cid, login=False, oauth=dict(own, access=d["access_token"], refresh=d.get("refresh_token") or own.get("refresh"),
                                       until=time.time() + int(d.get("expires_in") or 3600) - 60))


def logged_in(query):
    """the browser came back: the page to show. Reached without the app's own cookie: `state` is the proof, used once"""
    with LOCK:
        own = LOGINS.pop(query.get("state") or "", None)
    try:
        if not own or own["t"] < time.time() - 900:
            raise ValueError("this login is too old: start it again from the app")
        if not query.get("code"):
            raise ValueError(query.get("error_description") or query.get("error") or "no code")
        keep = {k: own[k] for k in ("client_id", "client_secret", "at", "resource") if own.get(k)}
        keep_token(own["cid"], post_form(own["at"], dict({k: v for k, v in keep.items() if k != "at"}, grant_type="authorization_code",
                                                       code=query["code"], redirect_uri=own["back"], code_verifier=own["proof"])), keep)
        refresh_tools(own["cid"])
        patch(own["cid"], on=True)
        said = "Connected. You can close this tab."
    except (OSError, ValueError, KeyError) as e:
        said = "Not connected: %s" % e
    return "<!doctype html><meta charset=utf-8><title>Nightjar</title><body style='font:16px system-ui;margin:15vh auto;max-width:32em'><p>%s</p>" % html.escape(said[:500])


def refresh(c):
    own = c["oauth"]
    ask = {k: own[k] for k in ("client_id", "client_secret", "resource") if own.get(k)}
    try:
        keep_token(c["id"], post_form(own["at"], dict(ask, grant_type="refresh_token", refresh_token=own["refresh"])), own)
    except ValueError:
        patch(c["id"], login=True)
        raise LoginNeeded("its login ended: log in again") from None


def token(c):
    with LOCK:      # two calls at once: a refresh token is often good for one use
        own = find(c["id"])["oauth"]
        if own.get("until", 0) < time.time() and own.get("refresh"):
            refresh(c)
            own = find(c["id"])["oauth"]
        return own["access"]


# ---------------------------------------------------------------- the page's requests
def new_id(name, rows):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "connector"
    return next(i for i in [base] + ["%s-%d" % (base, n) for n in range(2, 999)] if all(c["id"] != i for c in rows))


def strings(d):
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}


def from_json(whole):
    """the connectors in the JSON of Claude, Cursor, VS Code and others: {"mcpServers": {name: {command, args, env} or {url, headers}}}"""
    try:
        d = json.loads(whole) if isinstance(whole, str) else whole
    except ValueError:
        raise ValueError("not JSON") from None
    d = d.get("mcpServers") or d.get("servers") or d if isinstance(d, dict) else {}
    out = []
    for name, x in d.items():
        if isinstance(x, dict) and x.get("url"):
            out.append({"name": str(name), "url": safe_url(x["url"]), "headers": strings(x.get("headers"))})
        elif isinstance(x, dict) and x.get("command"):
            out.append({"name": str(name), "command": [str(x["command"])] + [str(a) for a in x.get("args") or []], "env": strings(x.get("env"))})
    if not out:
        raise ValueError('no connector in it: {"mcpServers": {"name": {"command": ...}}}')
    return out


def add(b):
    """one of the list (`id`, with `values` for what it needs), an address (`url`), a command (`command`), or `json`"""
    if b.get("json"):
        new = from_json(b["json"])
    elif b.get("id"):
        p = next((p for p in LIST if p["id"] == b["id"]), None)
        if p is None:
            raise ValueError("no such connector")
        given = strings(b.get("values"))
        if any(not given.get(k, "").strip() for k in p.get("needs") or []):
            raise ValueError("missing: " + ", ".join(k for k in p["needs"] if not given.get(k, "").strip()))
        given = {k: given[k].strip() for k in p.get("needs") or []}
        new = [{"name": p["name"], "id": p["id"], **({"url": p["url"], **given} if p.get("url") else {"command": p["command"], "env": given})}]
    else:
        at = str(b.get("at") or "").strip()
        if not at:
            raise ValueError("an address or a command is missing")
        web = re.match(r"https?://", at)
        name = str(b.get("name") or "").strip()[:60] or (urllib.parse.urlparse(at).hostname if web else os.path.basename(at.split()[-1]))
        new = [dict({"name": name, "url": safe_url(at)}, **{k: str(b[k]).strip() for k in ("token", "client_id") if b.get(k)}) if web
               else {"name": name, "command": at, "env": strings(b.get("env"))}]
    ids = keep(new)
    return dict({"ids": ids}, **test(ids[0])) if len(ids) == 1 else {"ids": ids}


def keep(new, **more):
    with LOCK:
        rows, ids = load(), []
        for c in new:
            cid = c["id"] if c.get("id") and all(x["id"] != c["id"] for x in rows) else new_id(c["name"], rows)
            rows.append(dict(c, id=cid, on=False, **more))
            ids.append(cid)
        store(rows)
    return ids


def test(cid):
    """opens it and reads its tools; one that answers is turned on"""
    try:
        n = refresh_tools(cid)
    except LoginNeeded:
        return {"id": cid, "login": True}
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {"id": cid, "error": str(e)[:400] or type(e).__name__}
    patch(cid, on=True)
    return {"id": cid, "tools": n}


def update(b):
    c = find(b.get("id"))
    if "on" in b:
        patch(c["id"], on=bool(b["on"]))
        if not b["on"]:
            close(c["id"])
        elif "tools" not in c:
            return test(c["id"])
    if "client" in b:
        if b["client"] and b["client"] not in tools.clients():
            raise ValueError("no such client")
        patch(c["id"], client=str(b["client"] or ""))
        close(c["id"])
    if isinstance(b.get("off"), list):
        patch(c["id"], off=[str(x) for x in b["off"]][:TOOLS_MAX])
    return {}


def remove(cid):
    find(cid)
    close(cid)
    with LOCK:
        store([c for c in load() if c["id"] != cid])
    return {}


# ---------------------------------------------------------------- what the model gets
def tool_id(cid, name):
    whole = "mcp__%s__%s" % (cid, re.sub(r"[^A-Za-z0-9_-]", "_", name))
    return whole if len(whole) <= 64 else whole[:55] + "_" + hashlib.sha256(whole.encode()).hexdigest()[:8]


def offered(only=None, reading=False, client=""):
    """{the tool's name for the model: (connector, tool)}; `only`: these connectors; `reading`: tools said to change nothing;
    `client`: with clients (COLI_CLIENTS_DIR), only the connectors given to this one, and none without one"""
    try:
        rows = load() if roles.can("connectors") else []
    except ValueError:
        return {}
    if tools.clients_root():
        rows = [c for c in rows if client and c.get("client") == client]
    return {tool_id(c["id"], t["name"]): (c, t) for c in rows if c.get("on") and (only is None or c["id"] in only)
            for t in c.get("tools") or [] if t["name"] not in (c.get("off") or []) and (t["reads"] or not reading)}


FIND = [tools.schema("find_connector_tool", "Find a tool of the connected services. Returns names, what they do and their parameters.",
                     query="words for what you want to do, or a service's name"),
        {"type": "function", "function": {"name": "use_connector_tool", "description": "Call a tool found with find_connector_tool.",
         "parameters": {"type": "object", "properties": {"tool": {"type": "string", "description": "its name, as found"},
                        "arguments": {"type": "object", "description": "its parameters"}}, "required": ["tool", "arguments"]}}}]


def schemas(context=0, only=None, reading=False, client=""):
    out = [{"type": "function", "function": {"name": k, "description": "%s: %s" % (c["name"], t["about"]), "parameters": t["params"]}}
           for k, (c, t) in offered(only, reading, client).items()]
    # about four characters a token: the tools may take an eighth of the context, 4000 tokens when it is not known
    if len(json.dumps(out)) > (context * 4 // 8 if context else 16000):
        names = sorted({c["name"] for c, _ in offered(only, reading, client).values()})
        first = dict(FIND[0], function=dict(FIND[0]["function"], description=FIND[0]["function"]["description"] + " Services: " + ", ".join(names)))
        return [first, FIND[1]]
    return out


def search(query, only=None, reading=False, client=""):
    words = re.findall(r"\w+", str(query).lower())
    rows = []
    for k, (c, t) in offered(only, reading, client).items():
        name, text = (c["name"] + " " + t["name"]).lower(), t["about"].lower()
        score = sum(3 * (w in name) + (w in text) for w in words)
        if score:
            rows.append((-score, k, t))
    return "\n\n".join("%s\n%s\nparameters: %s" % (k, t["about"][:400], json.dumps(t["params"].get("properties") or {})[:1500])
                       for _, k, t in sorted(rows, key=lambda r: r[:2])[:5]) or "Nothing found: try other words."


def words_of(d):
    """a tool's result as text"""
    out = []
    for x in d.get("content") or []:
        kind = x.get("type")
        if kind == "text":
            out.append(str(x.get("text") or ""))
        elif kind == "resource":
            r = x.get("resource") or {}
            out.append(str(r.get("text") or "[a file: %s]" % r.get("uri")))
        elif kind == "resource_link":
            out.append("%s: %s" % (x.get("name"), x.get("uri")))
        else:
            out.append("[%s not shown]" % kind)
    return "\n".join(out) or json.dumps(d.get("structuredContent") or {}, ensure_ascii=False)


def call(cid, name, args):
    d = result(link_of(cid).rpc("tools/call", {"name": name, "arguments": args}))
    text = words_of(d)
    if d.get("isError"):
        raise ValueError(text[:2000])
    return text


def prepare(name, args, only=None, reading=False, client=""):
    """a call as tools.prepare gives it, or None when it is not a connector's"""
    if name == "find_connector_tool":
        return tools.Call("read", lambda R: search(args.get("query") or "", only, reading, client), label=str(args.get("query") or "")[:200])
    if name == "use_connector_tool":
        name, args = str(args.get("tool") or ""), args.get("arguments")
        if isinstance(args, str):
            args = json.loads(args or "{}")
        if not isinstance(args, (dict, type(None))):
            raise ValueError("arguments: an object")
    elif not name.startswith("mcp__"):
        return None
    if name not in offered(only, reading, client):
        raise ValueError("there is no tool " + name)
    c, t = offered(only, reading, client)[name]

    def go(R):
        done = [None, None]

        def work():
            try:
                done[0] = call(c["id"], t["name"], args or {})
            except Exception as e:   # noqa: BLE001 - raised again below
                done[1] = e
        th = threading.Thread(target=work, daemon=True)
        th.start()
        while th.is_alive():      # a stop is heard while the service takes its time
            R.check()
            th.join(.1)
        if done[1]:
            raise done[1]
        shown.shown["output"] = tools.cut(done[0], tools.SHOWN_MAX)
        return done[0]
    shown = tools.Call("connector", go, key="%s/%s" % (c["id"], t["name"]), label="%s · %s" % (c["name"], t["name"]),
                       command=tools.cut(json.dumps(args or {}, ensure_ascii=False, indent=1), 20000))
    return shown
