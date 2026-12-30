"""Commands of a project that go on in the background: a development server, a watcher, a long build. A thread starts one
with run_command, after the same yes as any command; it ends when the thread or the user stops it, when its project is
closed, or with this server. Standard library only."""
import os
import re
import tempfile
import threading
import time
import uuid

import tools

LOG_MAX = 50 << 20       # a job that has written this much is ended
SHOWN = 20000            # of its output, the end
JOBS_MAX = 8             # of one project at once
JOBS = {}                # id -> the job
CHANGED = []             # what to call with a project's id when its jobs change
LOCK = threading.Lock()
ADDRESS = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):(\d{2,5})(/[^\s\x1b\"'<>)]*)?")


def changed(pid):
    for f in CHANGED:
        f(pid)


def start(command, folder, pid):
    handle, log = tempfile.mkstemp(prefix="nightjar-job-")
    try:
        with LOCK:
            if sum(j["pid"] == pid for j in JOBS.values() if j["proc"].poll() is None) >= JOBS_MAX:
                raise ValueError("%d commands already run in the background: stop one first" % JOBS_MAX)
            job = {"id": uuid.uuid4().hex[:6], "pid": pid, "command": command, "log": log, "url": "",
                   "proc": tools.popen(command, folder, handle)}
            JOBS[job["id"]] = job
    except BaseException:
        os.close(handle)
        os.remove(log)
        raise
    os.close(handle)      # the command has its own
    threading.Thread(target=watch, args=(job,), daemon=True).start()
    changed(pid)
    return job


def watch(job):
    """its address, once it says one; its end"""
    while job["proc"].poll() is None:
        time.sleep(.3)
        try:
            if os.path.getsize(job["log"]) > LOG_MAX:
                tools.kill(job["proc"])
            elif not job["url"]:
                found = ADDRESS.search(re.sub(r"\x1b\[[\d;]*m", "", output(job)))
                if found:
                    job["url"] = "http%s://localhost:%s%s" % ("s" if found[0].startswith("https") else "", found[1], found[2] or "/")
                    changed(job["pid"])
        except OSError:
            pass
    changed(job["pid"])


def output(job):
    with open(job["log"], "rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - SHOWN))
        return f.read().decode("utf-8", "replace").strip()


def find(jid, pid):
    job = JOBS.get(str(jid or "").strip())
    if job is None or job["pid"] != pid:
        raise ValueError("no such command. In the background: " + (", ".join(
            "%s (%s)" % (j["id"], j["command"][:60]) for j in list(JOBS.values()) if j["pid"] == pid) or "none"))
    return job


def state(job):
    code = job["proc"].poll()
    return "%s, %s%s" % (job["id"], "running" if code is None else "ended with exit code %s" % code,
                         " at " + job["url"] if job["url"] and code is None else "")


def running(pid):
    return [{k: j[k] for k in ("id", "command", "url")} for j in list(JOBS.values()) if j["pid"] == pid and j["proc"].poll() is None]


def stop(job):
    if job["proc"].poll() is None:      # shortcut: what a command left behind when it ended by itself stays; a cgroup would hold it
        tools.kill(job["proc"])
    job["proc"].wait(10)


def end(pid=None):
    """all of a project's, or of this server's, and their output"""
    for j in [j for j in list(JOBS.values()) if pid in (None, j["pid"])]:
        JOBS.pop(j["id"], None)
        try:
            stop(j)
            os.remove(j["log"])
        except Exception:   # noqa: BLE001 - the others are to end as well
            pass
