"""API models and remote compute: a service that answers the chat API (`/chat/completions`, as OpenAI's does) at an
address of its own, used beside the engine: a provider's API, or a server on a GPU cluster (vLLM, llama.cpp, colibri).
A model of one is named `api:<service>/<model>` wherever a conversation names its model.

The conversations and the projects stay where they are, on this computer; what a conversation holds is sent to the
service with each request. The services and their keys are kept in `<colibri's home>/providers.json`, readable by its
owner only, and the keys are not sent to the page. Standard library only."""
import ipaddress
import json
import os
import re
import tempfile
import threading
import urllib.parse
import urllib.request

import connectors

PREFIX = "api:"
ENGINE_ONLY = ("enable_thinking", "thinking_budget", "cache_slot", "skills", "context_compaction")   # fields only colibri reads
MODEL = r"[\w.:/@-]{1,200}"
LOCK = threading.Lock()


def _file():
    import brand
    return os.path.join(brand.home(), "providers.json")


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


def safe_base(url):
    """https, or http to this computer or to a private address written in numbers (a cluster on your own network):
    the key and the conversation cross it in the clear"""
    u = urllib.parse.urlparse(str(url).strip())
    try:
        private = u.hostname == "localhost" or ipaddress.ip_address(u.hostname or "").is_private
    except ValueError:
        private = False
    if not u.hostname or u.scheme != "https" and not (u.scheme == "http" and private):
        raise ValueError("an https address, or an http one of this computer or of a private network (by its numbers)")
    return u.geturl().rstrip("/")


def is_api(model):
    return isinstance(model, str) and model.startswith(PREFIX)


def listing():
    """what the page shows: no key"""
    return {"providers": [{"id": p["id"], "name": p["name"], "base": p["base"],
                           "models": [{"path": PREFIX + p["id"] + "/" + m, "name": m} for m in p["models"]]} for p in load()]}


def target(model):
    """(the service's address, its key, the model's name there) of `api:<service>/<model>`"""
    pid, _, name = str(model)[len(PREFIX):].partition("/")
    p = next((p for p in load() if p["id"] == pid), None)
    if not is_api(model) or p is None or name not in p["models"]:
        raise ValueError("model: not one of the API models added here")
    return urllib.parse.urlparse(p["base"]), p.get("key") or "", name


def known(model):
    try:
        return bool(target(model))
    except ValueError:
        return False


def outgoing(body):
    """a chat request for an API model: (the address, the path, the key, the body the service gets)"""
    u, key, name = target(body.get("model"))
    return u, u.path.rstrip("/") + "/chat/completions", key, dict({k: v for k, v in body.items() if k not in ENGINE_ONLY}, model=name)


def fetch(base, key):
    req = urllib.request.Request(base + "/models", headers=dict(
        {"User-Agent": "nightjar"}, **({"Authorization": "Bearer " + key} if key else {})))
    try:
        with connectors.OPEN.open(req, timeout=20) as r:
            rows = json.loads(r.read(4 << 20)).get("data") or []
        return sorted(str(m.get("id")) for m in rows if re.fullmatch(MODEL, str(m.get("id") or "")))[:200]
    except (OSError, ValueError, AttributeError) as e:
        raise ValueError("the service did not list its models (%s): write their names" % str(e)[:200])


def add(b):
    """{name, base, key, models}: `models` a list or names between commas; without it the service is asked"""
    base = safe_base(b.get("base") or "")
    key = str(b.get("key") or "").strip()
    name = str(b.get("name") or "").strip()[:60] or urllib.parse.urlparse(base).hostname
    models = b.get("models") or []
    models = [m for m in dict.fromkeys(re.split(r"[,\s]+", models) if isinstance(models, str) else map(str, models)) if m][:200]
    if any(not re.fullmatch(MODEL, m) for m in models):
        raise ValueError("models: names in letters, digits and . : / @ _ -")
    models = models or fetch(base, key)
    if not models:
        raise ValueError("the service lists no models: write their names")
    pid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "api"
    with LOCK:
        store([p for p in load() if p["id"] != pid] + [{"id": pid, "name": name, "base": base, "key": key, "models": models}])
    return {"id": pid, "models": len(models)}


def remove(pid):
    with LOCK:
        store([p for p in load() if p["id"] != pid])
    return {"ok": True}
