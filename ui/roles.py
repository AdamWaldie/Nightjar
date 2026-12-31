"""What the signed-in person's roles allow, on a team's server (docker/team.py, docs/cloud.md).

Only with COLI_UI_ROLES, which that server sets: a computer with its one user has no roles, and everything here says yes.
The roles come with each request from the proxy that signed the person in. A role allows powers (`can`) and may set
limits; the role `everyone` is everybody's. Powers add up; of a limit, the largest among the person's roles that set one.
Standard library only."""
import hashlib
import hmac
import json
import os
import re
import sys
import threading

POWERS = ("commands", "connectors", "plugins", "tasks", "soc")
EFFORT = {"off": (None, None), "low": ("low", 512), "medium": ("medium", 2048), "high": ("high", 8192), "max": ("xhigh", None)}
LIMITS = {"effort": list(EFFORT).index, "tokens": int, "threads": int}      # a limit -> its value as a number to compare
RANK = {"low": 1, "medium": 2, "high": 3, "xhigh": 4}
NAME = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}"
POLICY = None       # {role: {"can": [...], "effort": ..., "tokens": ..., "threads": ...}}, or None: no roles here
NOW = {"roles": [], "user": ""}
KEPT = {"file": "", "key": b""}
LOCK = threading.Lock()
SPACE = os.environ.get("COLI_UI_SPACE") or ""      # this container is several people's (docker/team.py): its name
HERE = threading.local()      # .user: who this thread's request is from; NOW is the last of anybody's


class Refused(PermissionError):
    pass


def check(policy):
    """the policy as team.ini or COLI_UI_ROLES gives it, or a ValueError that says what is wrong"""
    if not isinstance(policy, dict):
        raise ValueError("roles: an object")
    for role, r in policy.items():
        if not re.fullmatch(NAME, str(role)) or not isinstance(r, dict):
            raise ValueError("role %s: a name in letters, digits and . _ : -" % role)
        if set(r) - {"can"} - set(LIMITS) or set(r.get("can") or []) - set(POWERS):
            raise ValueError("role %s: `can` takes %s; the limits are %s" % (role, ", ".join(POWERS), ", ".join(LIMITS)))
        if r.get("effort", "off") not in EFFORT or any(type(r.get(k, 1)) is not int or r.get(k, 1) < 1 for k in ("tokens", "threads")):
            raise ValueError("role %s: effort is one of %s; tokens and threads are numbers from 1" % (role, ", ".join(EFFORT)))
    return policy


def start(text, file, key):
    """`text`: COLI_UI_ROLES. The roles last seen are kept in `file` for the tasks that start by themselves after a
    restart, with a mark made with `key`: the person can write files there, and does not know the key"""
    global POLICY
    POLICY = check(json.loads(text)) if text else None
    KEPT.update(file=file, key=key.encode())
    try:
        with open(file, encoding="utf-8") as f:
            d = json.load(f)
        if hmac.compare_digest(d["mark"], mark(d["now"])):
            NOW.update(roles=[str(r) for r in d["now"]["roles"]], user=str(d["now"]["user"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass


def mark(now):
    return hmac.new(KEPT["key"], json.dumps(now, sort_keys=True).encode(), hashlib.sha256).hexdigest()


def seen(roles, user):
    """a request the proxy passed on: its person and their roles, as the sign-in gave them"""
    now = {"roles": sorted({r for r in (x.strip() for x in (roles or "").split(",")) if re.fullmatch(NAME, r)}), "user": user or "?"}
    HERE.user = now["user"]
    with LOCK:
        if now == NOW:
            return
        NOW.update(now)
        if POLICY is None or not KEPT["file"]:
            return
        try:
            with open(KEPT["file"] + ".new", "w", encoding="utf-8") as f:
                json.dump({"now": now, "mark": mark(now)}, f)
            os.replace(KEPT["file"] + ".new", KEPT["file"])
        except OSError:
            pass


def mine():
    return [POLICY[r] for r in NOW["roles"] + ["everyone"] if r in POLICY]


def can(power):
    return POLICY is None or any(power in (r.get("can") or []) for r in mine())


def need(power):
    if not can(power):
        print("[roles] refused: %s needs a role that can %s (has: %s)" % (NOW["user"], power, ", ".join(NOW["roles"]) or "none"),
              file=sys.stderr, flush=True)
        raise Refused("Your role on this server does not allow %s. Ask its administrator." % power)


def limit(key):
    """the limit of this person, or None: there is none"""
    if POLICY is None:
        return None
    return max((r[key] for r in mine() if key in r), key=LIMITS[key], default=None)


def cap(body):
    """a request to the engine's chat API, within the person's limits"""
    effort, tokens = limit("effort"), limit("tokens")
    if tokens:
        for k in [k for k in ("max_tokens", "max_completion_tokens") if body.get(k)] or ["max_tokens"]:
            body[k] = min(int(body.get(k) or tokens), tokens)
    if effort:
        level, budget = EFFORT[effort]
        if level is None:
            body["enable_thinking"] = False
            body.pop("reasoning_effort", None)
            body.pop("thinking_budget", None)
        elif body.get("enable_thinking") is not False:
            if RANK.get(body.get("reasoning_effort"), 9) > RANK[level]:
                body["reasoning_effort"] = level
            if budget:
                body["thinking_budget"] = min(int(body.get("thinking_budget") or budget), budget)
    return body


def facts():
    """for the page: who, and what they can do here (`can` is None where there are no roles)"""
    return {"user": getattr(HERE, "user", NOW["user"]), "roles": NOW["roles"], "admin": "admin" in NOW["roles"],
            "space": SPACE, "spaces": bool(SPACE or os.environ.get("COLI_UI_SPACES")),
            "can": None if POLICY is None else [p for p in POWERS if can(p)]}
