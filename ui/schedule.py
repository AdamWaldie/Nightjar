"""Scheduled tasks: a prompt sent to a project, or to a new session, at its time, by this server while it runs.

    every   manual, once, hourly, daily, weekdays, weekly
    at      HH:MM on this computer's clock (hourly: only the minutes); `day` 0 is Monday; `date` YYYY-MM-DD for once

A time that passed while the server was off is run once when it is back, if it is not older than a week. What a task's
threads want to change or run is asked for as in any session, by the task's permissions. Kept in
<colibri's home>/schedule.json. Standard library only."""
import datetime
import json
import os
import re
import sys
import threading
import time
import uuid

import roles
import tools

EVERY = ("manual", "once", "hourly", "daily", "weekdays", "weekly")
LATE = datetime.timedelta(days=7)
CFG = {"file": None, "post": None}
LOCK = threading.RLock()
TASKS = []
WAKE = threading.Event()


def following(t, now):
    """the first time after `now` a task is due, or None"""
    hour, minute = map(int, t["at"].split(":"))
    if t["every"] == "manual":
        return None
    if t["every"] == "once":
        due = datetime.datetime.combine(datetime.date.fromisoformat(t["date"]), datetime.time(hour, minute))
        return due if due > now else None
    if t["every"] == "hourly":
        due = now.replace(minute=minute, second=0, microsecond=0)
        return due if due > now else due + datetime.timedelta(hours=1)
    for n in range(8):
        due = datetime.datetime.combine(now.date() + datetime.timedelta(days=n), datetime.time(hour, minute))
        if due > now and (t["every"] == "daily" or t["every"] == "weekdays" and due.weekday() < 5
                          or t["every"] == "weekly" and due.weekday() == t["day"]):
            return due


def plan(t, now=None):
    due = following(t, now or datetime.datetime.now()) if t["on"] else None
    t["next"] = due.isoformat(timespec="minutes") if due else None


def store():
    with open(os.open(CFG["file"] + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(TASKS, f, ensure_ascii=False, indent=1)
    os.replace(CFG["file"] + ".new", CFG["file"])


def start(file, post):
    """`post(op, body)` is projects.post"""
    CFG.update(file=file, post=post)
    with LOCK:
        TASKS.clear()
        try:
            with open(file, encoding="utf-8") as f:
                TASKS.extend(json.load(f))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            print("colibri UI: the scheduled tasks cannot be read (%s)" % e, file=sys.stderr)


def loop():
    while True:
        try:
            due_now()
        except Exception as e:   # noqa: BLE001 - one bad moment does not end the schedule
            print("colibri UI: scheduled tasks: %s" % e, file=sys.stderr)
        WAKE.wait(20)
        WAKE.clear()


def due_now(now=None):
    now = now or datetime.datetime.now()
    with LOCK:
        due = [t for t in TASKS if t["on"] and t.get("next") and datetime.datetime.fromisoformat(t["next"]) <= now]
        for t in due:
            late = now - datetime.datetime.fromisoformat(t["next"])
            plan(t, now)      # first, so that one that fails is not run again and again
            if t["every"] == "once":
                t["on"] = False
            if late < LATE:
                run(t)
        if due:
            store()


def run(t):
    """starts it; the caller holds LOCK and stores"""
    row = {"t": int(time.time() * 1000)}
    try:
        roles.need("tasks")
        pid, new = t.get("project"), {k: t[k] for k in ("folder", "mode", "soc", "effort", "model") if t.get(k)}
        if not pid and tools.clients_root() and os.path.realpath(os.path.expanduser(t.get("folder") or ".")) == tools.clients_root():
            pid = CFG["post"]("hunt", new | {"title": t["title"], "prompt": t["prompt"], "opts": t.get("opts") or {}})["id"]   # the clients' folder itself: every client
        else:
            if not pid:
                title = "%s · %s" % (t["title"][:60], datetime.datetime.now().strftime("%d/%m %H:%M"))
                pid = CFG["post"]("create", new | {"title": title})["id"]
            CFG["post"]("send", {"id": pid, "message": {"content": t["prompt"]}, "opts": t.get("opts") or {}})
        row["id"] = pid
    except Exception as e:   # noqa: BLE001 - shown beside the task
        row["error"] = str(e.args[0] if isinstance(e, KeyError) and e.args else e)[:300]
    t["runs"] = ([row] + (t.get("runs") or []))[:20]
    return row


def listing():
    with LOCK:
        return {"tasks": json.loads(json.dumps(TASKS)), "now": datetime.datetime.now().isoformat(timespec="minutes")}


def save(b, dry=False):
    """a new task, or the changed one with this `id`; `dry` only says whether it could be"""
    roles.need("tasks")

    def text(k, most):
        return str(b.get(k) or "").strip()[:most]
    t = {"title": text("title", 80), "prompt": text("prompt", 20000), "every": b.get("every"), "at": text("at", 5) or "09:00",
         "project": text("project", 40), "folder": text("folder", 4000), "mode": text("mode", 10) or "ask", "model": text("model", 4000),
         "effort": text("effort", 10), "soc": bool(b.get("soc")), "on": b.get("on") is not False, "opts": b.get("opts") if isinstance(b.get("opts"), dict) else {}}
    if not t["title"] or not t["prompt"]:
        raise ValueError("a name and what to do are needed")
    if t["every"] not in EVERY:
        raise ValueError("every: one of " + ", ".join(EVERY))
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t["at"]):
        raise ValueError("at: HH:MM")
    if t["every"] == "weekly":
        t["day"] = int(b.get("day") or 0) % 7
    if t["every"] == "once":
        t["date"] = datetime.date.fromisoformat(text("date", 10)).isoformat()
    plan(t)
    if t["every"] == "once" and t["on"] and not t["next"]:
        raise ValueError("this time has passed")
    if dry:
        return t
    with LOCK:
        old = next((x for x in TASKS if x["id"] == b.get("id")), None)
        if old:
            runs = old.get("runs") or []
            old.clear()
            old.update(t, id=b["id"], runs=runs)
        else:
            t.update(id=uuid.uuid4().hex[:12], runs=[])
            TASKS.append(t)
        store()
    return {"id": b["id"] if old else t["id"]}


def handle(op, b):
    if op == "task_save":
        return save(b)
    with LOCK:
        t = next((x for x in TASKS if x["id"] == b.get("id")), None)
        if t is None:
            raise ValueError("no such task")
        if op == "task_run":
            row = run(t)
            store()
            if row.get("error"):
                raise ValueError(row["error"])
            return row
        if op == "task_delete":
            TASKS.remove(t)
        elif op == "task_on":
            t["on"] = bool(b.get("on"))
            plan(t)
            if t["on"] and t["every"] == "once" and not t["next"]:
                t["on"] = False
                raise ValueError("this time has passed")
        else:
            raise KeyError("no such operation")
        store()
    return {}
