"""API models and remote compute: a service that answers the chat API (`/chat/completions`, as OpenAI's does) at an
address of its own, used beside the engine: a provider's API, or a server on a GPU cluster (vLLM, llama.cpp, colibri).
Claude is asked through Anthropic's own Messages API (`kind: anthropic`): the request and the streamed answer are
translated here, so the page and the projects go on speaking the chat API.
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
import tools

PREFIX = "api:"
ENGINE_ONLY = ("enable_thinking", "thinking_budget", "cache_slot", "skills", "context_compaction")   # fields only colibri reads
MODEL = r"[\w.:/@-]{1,200}"
LOCK = threading.Lock()
VERSION = "2026-10-21"      # of the Messages API (the anthropic-version header)
# the models whose declined request Anthropic can run again on another model, inside the same call
FALLBACK = re.compile(r"claude-(fable-5-[12]|opus-5(-[56])?|sonnet-5-[56])")
FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls"}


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


def private(host):
    """this computer, or a private address written in numbers"""
    try:
        return host == "localhost" or ipaddress.ip_address(host or "").is_private
    except ValueError:
        return False


def stays(base):
    """with clients (COLI_CLIENTS_DIR), what a conversation holds is not sent to a service outside your own network"""
    if tools.clients_root() and not private(urllib.parse.urlparse(base).hostname):
        raise ValueError("with clients, a model's service must be on this computer or at a private address written in numbers: "
                         "a client's data is not sent to others")


def safe_base(url):
    """https, or http to this computer or to a private address written in numbers (a cluster on your own network):
    the key and the conversation cross it in the clear"""
    u = urllib.parse.urlparse(str(url).strip())
    if not u.hostname or u.scheme != "https" and not (u.scheme == "http" and private(u.hostname)):
        raise ValueError("an https address, or an http one of this computer or of a private network (by its numbers)")
    return u.geturl().rstrip("/")


def is_api(model):
    return isinstance(model, str) and model.startswith(PREFIX)


def listing():
    """what the page shows: no key"""
    return {"providers": [{"id": p["id"], "name": p["name"], "base": p["base"],
                           "models": [{"path": PREFIX + p["id"] + "/" + m, "name": m} for m in p["models"]]} for p in load()]}


def target(model):
    """(the service, the model's name there) of `api:<service>/<model>`"""
    pid, _, name = str(model)[len(PREFIX):].partition("/")
    p = next((p for p in load() if p["id"] == pid), None)
    if not is_api(model) or p is None or name not in p["models"]:
        raise ValueError("model: not one of the API models added here")
    stays(p["base"])
    return p, name


def heads(kind, key):
    if kind == "anthropic":
        return {"Content-Type": "application/json", "User-Agent": "nightjar", "x-api-key": key, "anthropic-version": VERSION}
    return dict({"Content-Type": "application/json", "User-Agent": "nightjar"}, **({"Authorization": "Bearer " + key} if key else {}))


def same(r):
    return r


def known(model):
    try:
        return bool(target(model))
    except ValueError:
        return False


def outgoing(body):
    """a chat request for an API model: (the address, the path, the headers, the body the service gets, what makes
    its answer the chat API's)"""
    p, name = target(body.get("model"))
    u, h = urllib.parse.urlparse(p["base"]), heads(p.get("kind"), p.get("key") or "")
    if p.get("kind") == "anthropic":
        out = claude(body, name)
        if "fallbacks" in out:
            h["anthropic-beta"] = "server-side-fallback-2026-07-01"
        return u, u.path.rstrip("/") + "/messages", h, out, Claude
    return u, u.path.rstrip("/") + "/chat/completions", h, dict({k: v for k, v in body.items() if k not in ENGINE_ONLY}, model=name), same


# ---------------------------------------------------------------- Claude: the Messages API, to and from the chat API
def blocks(content):
    """a chat message's content as the Messages API's blocks; an empty text is refused there, so it is left out"""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content.strip() else []
    out = []
    for part in content or []:
        if part.get("type") == "text" and (part.get("text") or "").strip():
            out.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "image_url":
            url = (part.get("image_url") or {}).get("url") or ""
            m = re.fullmatch(r"data:([\w/+.-]+);base64,(.*)", url, re.S)
            out.append({"type": "image", "source": {"type": "base64", "media_type": m[1], "data": m[2]} if m else {"type": "url", "url": url}})
    return out


def claude(body, name):
    """the chat request `body` as a Messages request. Always streamed: the callers here stream. The reasoning of
    earlier turns is not sent back.
    shortcut: thinking blocks are not kept between turns, so Claude reasons afresh after each tool result; keep and
    replay them unchanged (with their signatures) if that costs quality in long tool loops"""
    system, msgs = [], []
    for m in body.get("messages") or []:
        role = m.get("role")
        if role == "system":
            system += [b["text"] for b in blocks(m.get("content")) if b["type"] == "text"]
        elif role == "tool":      # the results of one turn's calls go back together, in one message
            result = {"type": "tool_result", "tool_use_id": m.get("tool_call_id"), "content": blocks(m.get("content")) or "(empty)"}
            if msgs and msgs[-1]["role"] == "user" and msgs[-1]["content"][-1]["type"] == "tool_result":
                msgs[-1]["content"].append(result)
            else:
                msgs.append({"role": "user", "content": [result]})
        else:
            content = blocks(m.get("content"))
            for call in m.get("tool_calls") or [] if role == "assistant" else []:
                f = call.get("function") or {}
                try:
                    args = json.loads(f.get("arguments") or "{}")
                except ValueError:
                    args = {}
                content.append({"type": "tool_use", "id": call.get("id"), "name": f.get("name"), "input": args if isinstance(args, dict) else {}})
            if content:
                msgs.append({"role": "assistant" if role == "assistant" else "user", "content": content})
    out = {"model": name, "max_tokens": int(body.get("max_completion_tokens") or body.get("max_tokens") or 64000), "stream": True,
           "messages": msgs, "cache_control": {"type": "ephemeral"}}       # what was read before costs a tenth the next time
    if system:
        out["system"] = "\n\n".join(system)
    tools = [t.get("function") or {} for t in body.get("tools") or []]
    if tools:
        out["tools"] = [{"name": f.get("name"), "description": f.get("description") or "",
                         "input_schema": f.get("parameters") or {"type": "object", "properties": {}}} for f in tools]
    # no temperature: the current models refuse one. Without an effort the model's own default is used, which is
    # also what an older model that knows neither field gets when the caller asks again without it (Claude.frames)
    if body.get("reasoning_effort") and body.get("enable_thinking") is not False:
        out.update(thinking={"type": "adaptive", "display": "summarized"}, output_config={"effort": body["reasoning_effort"]})
    if FALLBACK.fullmatch(name):
        out["fallbacks"] = "default"
    return out


def frame(obj):
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


def delta(d, finish=None, **more):
    return frame(dict({"choices": [{"index": 0, "delta": d, "finish_reason": finish}]}, **more))


class Claude:
    """an answer of the Messages API (an http.client response), read as the chat API's stream: one `data:` frame for
    each `read1` or step of a loop, `[DONE]` last. An error is the chat API's error object."""

    def __init__(self, r):
        self.r, self.status, self.reason, self.it = r, r.status, r.reason, None

    def __getattr__(self, name):
        return getattr(self.r, name)

    def getheaders(self):
        return [("Content-Type", "text/event-stream" if self.status == 200 else "application/json")]

    def __iter__(self):
        self.it = self.it or self.frames()
        return self.it

    def read1(self, n=-1):
        return next(iter(self), b"")

    def read(self, n=-1):
        return b"".join(iter(self))

    def frames(self):
        if self.status != 200:
            raw = self.r.read(65536)
            try:
                msg = json.loads(raw)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                msg = raw.decode("utf-8", "replace")[:600]
            # a model that knows no adaptive thinking or no effort: the caller asks again without the effort
            param = {"param": "reasoning_effort"} if self.status == 400 and re.search("thinking|effort|output_config", str(msg)) else {}
            yield json.dumps({"error": dict({"message": msg}, **param)}).encode()
            return
        calls, said, used, stop, why = {}, set(), {}, None, None      # calls: a block's index -> its place among the tool calls
        for line in self.r:
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            try:
                ev = json.loads(line[5:])
            except ValueError:
                continue
            kind, i = ev.get("type"), ev.get("index")
            if kind == "message_start":
                u = (ev.get("message") or {}).get("usage") or {}
                used["prompt_tokens"] = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            elif kind == "content_block_start" and (ev.get("content_block") or {}).get("type") == "tool_use":
                b = ev["content_block"]
                calls[i] = len(calls)
                yield delta({"tool_calls": [{"index": calls[i], "id": b.get("id"), "type": "function",
                                             "function": {"name": b.get("name"), "arguments": ""}}]})
            elif kind == "content_block_delta":
                d = ev.get("delta") or {}
                if d.get("type") == "text_delta":
                    yield delta({"content": d.get("text") or ""})
                elif d.get("type") == "thinking_delta":
                    yield delta({"reasoning_content": d.get("thinking") or ""})
                elif d.get("type") == "input_json_delta" and i in calls and d.get("partial_json"):
                    said.add(i)
                    yield delta({"tool_calls": [{"index": calls[i], "function": {"arguments": d["partial_json"]}}]})
            elif kind == "content_block_stop" and i in calls and i not in said:      # a call without arguments
                yield delta({"tool_calls": [{"index": calls[i], "function": {"arguments": "{}"}}]})
            elif kind == "message_delta":
                stop = (ev.get("delta") or {}).get("stop_reason") or stop
                why = (ev.get("delta") or {}).get("stop_details") or ev.get("stop_details") or why
                used["completion_tokens"] = (ev.get("usage") or {}).get("output_tokens") or 0
            elif kind == "error":
                yield frame({"error": {"message": str((ev.get("error") or {}).get("message") or "the service stopped the answer")}})
                return
            elif kind == "message_stop":
                break
        if stop == "refusal":
            about = (why or {}).get("category")
            yield frame({"error": {"message": "Claude declined this request" + (" (%s)" % about if about else "") + "."}})
            return
        used["total_tokens"] = used.get("prompt_tokens", 0) + used.get("completion_tokens", 0)
        yield delta({}, FINISH.get(stop, "stop"), usage=used)
        yield b"data: [DONE]\n\n"


def fetch(base, key, kind=None):
    h = heads(kind, key)
    h.pop("Content-Type")
    req = urllib.request.Request(base + "/models" + ("?limit=1000" if kind == "anthropic" else ""), headers=h)
    try:
        with connectors.OPEN.open(req, timeout=20) as r:
            rows = json.loads(r.read(4 << 20)).get("data") or []
        return sorted(str(m.get("id")) for m in rows if re.fullmatch(MODEL, str(m.get("id") or "")))[:200]
    except (OSError, ValueError, AttributeError) as e:
        raise ValueError("the service did not list its models (%s): write their names" % str(e)[:200])


def add(b):
    """{name, base, key, models, kind}: `models` a list or names between commas; without it the service is asked.
    `kind` "anthropic" is Claude's own API (the Messages API, at https://api.anthropic.com/v1 unless `base` says)"""
    base = safe_base(b.get("base") or ("https://api.anthropic.com/v1" if b.get("kind") == "anthropic" else ""))
    stays(base)
    kind = "anthropic" if b.get("kind") == "anthropic" or urllib.parse.urlparse(base).hostname == "api.anthropic.com" else ""
    key = str(b.get("key") or "").strip()
    if kind and not key:
        raise ValueError("key: Claude's API needs one")
    name = str(b.get("name") or "").strip()[:60] or urllib.parse.urlparse(base).hostname
    models = b.get("models") or []
    models = [m for m in dict.fromkeys(re.split(r"[,\s]+", models) if isinstance(models, str) else map(str, models)) if m][:200]
    if any(not re.fullmatch(MODEL, m) for m in models):
        raise ValueError("models: names in letters, digits and . : / @ _ -")
    models = models or fetch(base, key, kind)
    if not models:
        raise ValueError("the service lists no models: write their names")
    pid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "api"
    with LOCK:
        store([p for p in load() if p["id"] != pid] + [dict({"id": pid, "name": name, "base": base, "key": key, "models": models}, **({"kind": kind} if kind else {}))])
    return {"id": pid, "models": len(models)}


def remove(pid):
    with LOCK:
        store([p for p in load() if p["id"] != pid])
    return {"ok": True}
