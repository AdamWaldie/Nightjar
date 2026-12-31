"""ui/projects.py and ui/tools.py: a coordinator and its worker threads, run by the page's server, with files,
commands and the user's yes; the login (COLI_UI_PASSWORD) and the name (ui/brand.py); and the page on top.

The browser tests need Playwright and Chromium; run from c/:
  COLI_TEST_BROWSER=1 python3 -m unittest discover -s tests -p test_ui_projects.py
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl, urlparse

PAGE = Path(__file__).resolve().parents[2] / "ui" / "index.html"
sys.path.insert(0, str(PAGE.parent))
try:
    import brand
    import connectors
    import gitwork
    import plugins
    import projects
    import schedule
    import skillbook
    import speech
    import tools
    from server import Handler
finally:
    sys.path.remove(str(PAGE.parent))


class SourceTest(unittest.TestCase):
    def test_the_words_of_the_projects_are_in_every_language(self):
        page = PAGE.read_text(encoding="utf-8")
        start = page.index("/* the words of the projects and the skills")
        rows = [json.loads(r) for r in re.findall(r'^  (\[".*?"\]),?(?:\]\).*)?$', page[start:page.index("const LANG=", start)], re.M)]
        words = {r[0] for r in rows}
        self.assertTrue(all(len(r) == 9 and all(r) for r in rows))
        for name in ("STATEW", "STEPW"):
            table = re.search(rf"const {name}=\{{(.*?)\}};", page, re.S)[1]
            self.assertLessEqual(set(re.findall(r":'([^']+)'", table)), words)


def text_of(message):
    c = message.get("content") or ""
    return c if isinstance(c, str) else "".join(p.get("text", "") for p in c)


class Backend(BaseHTTPRequestHandler):
    """an engine with two slots whose coordinator starts threads, and whose workers wait for `gate`"""
    lock = threading.Lock()

    @classmethod
    def reset(cls):
        cls.requests, cls.now, cls.most, cls.gate, cls.refuses = [], 0, 0, threading.Event(), None

    def log_message(self, *a):
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self.send_json({"status": "ok", "model": "fake-colibri", "kv_slots": 2, "skills": True})
        if self.path.startswith("/v1/models"):
            return self.send_json({"object": "list", "data": [{"id": "fake-colibri", "object": "model"}]})
        if self.path.startswith("/v1/skills"):
            return self.send_json({"data": [{"name": "house-style", "description": "How we write", "source": "user"}]
                                   + tools.skills().listing()["data"]})
        self.send_json({})

    def chunk(self, delta, finish=None):
        event = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        self.wfile.flush()

    def do_POST(self):
        cls = Backend
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if "/chat/completions" not in self.path:
            return self.send_json({})
        if cls.refuses in body:      # a family without this setting
            return self.send_json({"error": {"message": "not taken", "param": cls.refuses}}, 400)
        with cls.lock:
            cls.requests.append(body)
            cls.now += 1
            cls.most = max(cls.most, cls.now)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            self.answer(body["messages"])
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass   # the page stopped the answer
        finally:
            with cls.lock:
                cls.now -= 1

    def answer(self, messages):
        system = text_of(messages[0]) if messages[0]["role"] == "system" else ""
        last = messages[-1]
        asks_tool = re.search(r"(?m)^tool .*", text_of(last)) if last["role"] == "user" else None
        if asks_tool and ("You are the coordinator" not in system or asks_tool[0].split()[1] in ("remember", "schedule_task")):
            _, name, args = asks_tool[0].split(" ", 2)
            self.chunk({"tool_calls": [{"index": 0, "id": "w", "type": "function", "function": {"name": name, "arguments": args}}]})
            return self.chunk({}, "tool_calls")
        elif system.startswith("You are a worker thread") and last["role"] == "tool":
            self.chunk({"content": "It said: " + text_of(last)})
        elif system.startswith("You are a worker thread"):
            self.chunk({"content": "Working "})
            Backend.gate.wait(20)
            self.chunk({"content": "on: " + text_of(last)})
        elif last["role"] == "user" and text_of(last).startswith("Plan"):
            self.chunk({"tool_calls": [
                {"index": i, "id": f"c{i}", "type": "function", "function": {"name": "start_thread", "arguments": json.dumps(
                    {"title": f"Part {n}", "prompt": f"write part {n}"})}} for i, n in enumerate(("one", "two", "three"))]})
            return self.chunk({}, "tool_calls")
        elif last["role"] == "tool":
            self.chunk({"content": "Three threads started."})
        elif "[Thread t1" in text_of(last):
            self.chunk({"content": "Everything is finished."})
        else:
            self.chunk({"content": "Plain: " + text_of(last)})
        self.chunk({}, "stop")


class Served(unittest.TestCase):
    """the page's server in front of the fake engine, its data in a folder of its own"""
    password = ""

    def setUp(self):
        Backend.reset()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, COLI_SETUP_HOME=str(self.home / "home"), COLI_SKILLS_DIRS=str(self.home / "skills"))
        env.start()
        self.addCleanup(env.stop)
        backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        backend.daemon_threads = True

        class PageHandler(Handler):
            pass
        PageHandler.backend = urlparse(f"http://127.0.0.1:{backend.server_port}")
        PageHandler.password, PageHandler.logins, PageHandler.failed = self.password, {}, {}
        server = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
        server.block_on_close = False
        server.daemon_threads = True
        self.port = PageHandler.port = server.server_port
        for s in (backend, server):
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        projects.start(str(self.home / "home" / "projects"), lambda: (PageHandler.backend, ""))
        projects.ENGINE.update(used=0, switching=False, at=0, id=None)
        self.addCleanup(self.end)

    def end(self):
        Backend.gate.set()
        with projects.COND:
            for c in list(projects.CONVS.values()):
                projects.stop(c)
        self.until(lambda: not projects.RUNS)
        projects.CONVS.clear()

    def until(self, check):
        end = time.time() + 10
        while not check():
            self.assertLess(time.time(), end, "timed out")
            time.sleep(.02)

    def call(self, path, body=None, headers=None):
        """(status, JSON) of a request as the page makes it; a body makes it a POST"""
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data, dict(
            {"X-Colibri-UI": "1", "Content-Type": "application/json"}, **(headers or {})))
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                self.headers, raw = r.headers, r.read()
                return r.status, json.loads(raw) if raw.startswith((b"{", b"[")) else raw.decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")


class EngineTest(Served):
    def ok(self, op, **body):
        code, d = self.call("/projects/" + op, body)
        self.assertEqual(code, 200, d)
        return d

    def project(self, **more):
        return self.ok("create", title="Book", instructions="Write in plain words.", **more)["id"]

    def state(self, cid):
        return projects.CONVS[cid].get("state")

    def rest(self, *ids):
        self.until(lambda: not any(i in projects.RUNS for i in ids))

    def worker(self, text, **more):
        """a project with a folder and a thread that was told `text`"""
        self.folder = self.home / "work"
        self.pid = self.project(folder=str(self.folder), **more)
        self.tid = self.ok("thread", id=self.pid, title="T")["id"]
        self.ok("send", id=self.tid, message={"content": text})
        return projects.CONVS[self.tid]

    def asked(self, t):
        self.until(lambda: self.state(t["id"]) == "ask")
        return t["messages"][-1]["steps"][-1]

    def test_threads_report_to_the_coordinator(self):
        pid = self.project()
        self.ok("send", id=pid, message={"content": "Plan the book"})
        states = lambda: sorted(t["state"] for t in projects.threads_of(projects.CONVS[pid]))      # noqa: E731
        self.until(lambda: Backend.now == 2 and states() == ["queued", "run", "run"])      # two slots: the third waits
        with projects.COND:
            threads = projects.threads_of(projects.CONVS[pid])
            self.assertEqual(sorted(t["state"] for t in threads), ["queued", "run", "run"])
        rev = self.call("/projects/watch?rev=0")[1]["rev"]
        Backend.gate.set()
        p = projects.CONVS[pid]
        self.until(lambda: not projects.RUNS and len([r for m in p["messages"] for r in m.get("reports", [])]) == 3
                   and not projects.unread(p))
        self.assertEqual(Backend.most, 2)      # each was posted here, and answered
        final = Backend.requests[-1]["messages"]
        self.assertEqual([m["role"] for m in final[:7]], ["system", "user", "assistant", "tool", "tool", "tool", "assistant"])
        self.assertTrue(all(a["role"] != b["role"] for a, b in zip(final[6:], final[7:])))
        said = "".join(text_of(m) for m in final[7:] if m["role"] == "user")     # the stand-in repeats what it hears
        for n in ("one", "two", "three"):
            self.assertEqual(said.count("Working on: write part " + n), 1)
        workers = [r for r in Backend.requests if text_of(r["messages"][0]).startswith("You are a worker")]
        self.assertTrue(all("start_thread" not in json.dumps(r.get("tools", [])) and "Write in plain words." in
                            text_of(r["messages"][0]) for r in workers))
        self.assertEqual(len({text_of(r["messages"][0]) for r in workers}), 1)      # the engine reads it once
        d = self.call(f"/projects/watch?rev={rev}&conv={pid}:0")[1]
        self.assertTrue(d["convs"][pid]["messages"][-1][1]["content"])
        self.assertNotIn("trace", d["convs"][pid]["messages"][1][1])
        self.assertEqual(self.call(f"/projects/watch?rev={rev}&conv={pid}:{d['rev'] - 1}")[1]["convs"][pid]["n"], len(p["messages"]))
        # it is all on the disk, for this user only, and a restart reads it back
        file = self.home / "home" / "projects" / (pid + ".json")
        if os.name != "nt":
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        projects.CONVS.clear()
        projects.start(str(file.parent), projects.CFG["gateway"])
        self.assertEqual(projects.last_answer(projects.CONVS[pid]), projects.last_answer(p))

    def test_a_result_does_not_wait_for_the_other_threads(self):
        pid = self.project()
        a, b = (self.ok("thread", id=pid, title=t)["id"] for t in ("A", "B"))
        p = projects.CONVS[pid]
        with projects.COND:
            for x in (a, b):
                projects.tell(projects.CONVS[x], "write", "")
        self.until(lambda: Backend.now == 2)
        self.ok("stop", id=a)
        self.rest(a)
        self.assertEqual([(r["title"], r["state"]) for r in projects.unread(p)], [("A", "stopped")])   # posted, wakes nobody
        with projects.COND:
            projects.finish(projects.Run(projects.CONVS[a]), len(projects.CONVS[a]["messages"]) - 1, "done")
            self.assertNotIn(pid, projects.RUNS)        # its result was given already
            projects.CONVS[a]["notify"] = True
            projects.finish(projects.Run(projects.CONVS[a]), len(projects.CONVS[a]["messages"]) - 1, "done")
        self.until(lambda: pid not in projects.RUNS and not projects.unread(p))
        self.assertIn(b, projects.RUNS)
        self.assertIn("[Still at work: t2]", text_of(Backend.requests[-1]["messages"][-1]))

    def test_the_user_s_own_thread_and_the_pause(self):
        t = self.worker("write")
        p = projects.CONVS[self.pid]
        Backend.gate.set()
        self.rest(self.tid)
        self.assertEqual([r["quiet"] for r in projects.unread(p)], [True])      # the coordinator can read it, and is not woken
        self.assertNotIn(self.pid, projects.RUNS)
        self.ok("update", id=self.pid, paused=True)
        with projects.COND:
            projects.tell(t, "more", "")
        self.rest(self.tid)
        self.assertNotIn(self.pid, projects.RUNS)
        self.ok("update", id=self.pid, paused=False)
        self.until(lambda: self.pid not in projects.RUNS and not projects.unread(p))
        self.ok("update", id=self.tid, archived=True)
        self.ok("send", id=self.tid, message={"content": "again"})              # a resolved thread opens again
        self.assertNotIn("archived", t)

    def test_a_question_a_plan_and_the_steps(self):
        t = self.worker('tool ask_user {"question": "Which log?", "options": "proxy | firewall"}')
        step = self.asked(t)
        self.assertEqual((step["risk"], step["options"]), ("question", ["proxy", "firewall"]))
        shown = next(c for c in self.call("/projects/watch?rev=0")[1]["projects"] if c["id"] == self.tid)
        self.assertEqual(shown["asks"]["label"], "Which log?")
        self.ok("answer", id=self.tid, ask=step["ask"], answer="allow", note="proxy")
        self.rest(self.tid)
        self.assertIn("The user says: proxy", projects.last_answer(t))
        self.ok("update", id=self.tid, mode="plan")
        self.ok("send", id=self.tid, message={"content": 'tool write_file {"path": "a.txt", "content": "x"}'})
        self.rest(self.tid)
        self.assertIn("there is no tool write_file", projects.last_answer(t))
        offered = [f["function"]["name"] for f in Backend.requests[-1]["tools"]]
        self.assertIn("present_plan", offered)
        self.assertNotIn("run_command", offered)
        self.ok("send", id=self.tid, message={"content": 'tool present_plan {"plan": "1. write a.txt"}'})
        self.ok("answer", id=self.tid, ask=self.asked(t)["ask"], answer="always")
        self.rest(self.tid)
        self.assertEqual((t["mode"], projects.CONVS[self.pid]["mode"]), ("edits", "ask"))      # this thread's alone
        self.assertIn("write_file", [f["function"]["name"] for f in Backend.requests[-1]["tools"]])
        self.ok("send", id=self.tid, message={"content": 'tool update_tasks {"tasks": "[x] read\\n[>] write\\n- [ ] check"}'})
        self.rest(self.tid)
        self.assertEqual([x["s"] for x in t["todos"]], ["done", "now", "todo"])

    def test_changes_files_and_rewind(self):
        t = self.worker('tool write_file {"path": "a.txt", "content": "one"}', mode="edits")
        self.rest(self.tid)
        d = self.call(f"/projects/changes?id={self.pid}")[1]["files"]
        self.assertEqual([(f["path"], f["changes"][0]["new"]) for f in d], [("a.txt", True)])
        self.assertEqual(projects.unread(projects.CONVS[self.pid])[0]["files"], ["a.txt"])
        self.assertEqual(self.call(f"/projects/files?id={self.pid}&q=a")[1]["files"], ["a.txt"])
        self.assertEqual(self.call(f"/projects/file?id={self.pid}&path=a.txt")[1]["text"], "one")
        self.assertEqual(self.call(f"/projects/file?id={self.pid}&path=../home/brand.json")[0], 400)
        self.assertEqual(self.call(f"/projects/file?id={self.pid}&path=a.txt", None, {"X-Forwarded-For": "8.8.8.8"})[0], 403)
        self.assertEqual(self.call("/projects/rewind", {"id": self.tid, "i": 1})[0], 400)
        self.ok("rewind", id=self.tid, i=0)
        self.assertEqual((t["messages"], t["state"]), ([], "idle"))

    def test_a_rewind_puts_the_files_back(self):
        work = self.home / "work"
        work.mkdir()
        (work / "a.txt").write_text("before")
        self.worker('tool write_file {"path": "a.txt", "content": "one"}', mode="edits")
        self.rest(self.tid)
        for path in ("a.txt", "b.txt", "c.txt"):
            self.ok("send", id=self.tid, message={"content": 'tool write_file {"path": "%s", "content": "two"}' % path})
            self.rest(self.tid)
        (work / "c.txt").write_text("mine")      # changed by somebody else since: left alone
        self.assertEqual(self.call(f"/projects/undo?id={self.tid}&i=2")[1]["files"], ["a.txt", "b.txt", "c.txt"])
        self.assertEqual(self.ok("rewind", id=self.tid, i=2, files=True), {"restored": ["a.txt", "b.txt"], "left": ["c.txt"]})
        self.assertEqual(((work / "a.txt").read_text(), (work / "b.txt").exists(), (work / "c.txt").read_text()), ("one", False, "mine"))
        self.ok("rewind", id=self.tid, i=0, files=True)
        self.assertEqual((work / "a.txt").read_text(), "before")

    def test_files_sent_to_a_thread_at_work(self):
        t = self.worker("write")
        self.until(lambda: Backend.now == 1)
        self.ok("send", id=self.tid, message={"content": "use this", "docs": [{"name": "n.txt", "text": "the note"}]})
        self.assertEqual(projects.summary(t)["queue"], ["use this"])
        Backend.gate.set()
        self.until(lambda: len(t["messages"]) == 4)
        self.rest(self.tid)
        self.assertIn("the note", text_of(Backend.requests[-1]["messages"][-1]))

    def test_a_model_that_only_repeats_itself(self):
        told = []

        def model(R, msgs, schemas, a, i):
            told.append(msgs[-1]["content"])
            return ("", "", [{"id": "", "name": "list_files", "args": "{}"}]) if schemas else ("Nothing here.", "", [])
        with mock.patch.object(projects, "call_model", model):
            t = self.worker("Look")
            self.rest(t["id"])
        self.assertEqual((len(told), t["state"]), (8, "done"))      # one call, six repeats, then an answer without tools
        self.assertEqual([x.endswith("say what is missing.]") for x in told], [False] * 3 + [True] * 5)

    def test_the_folder_s_own_instructions(self):
        (self.home / "work" / ".claude" / "skills" / "own").mkdir(parents=True)
        (self.home / "work" / ".claude" / "skills" / "own" / "SKILL.md").write_text("---\nname: own\ndescription: x\n---\nDo it so.")
        (self.home / "work" / "AGENTS.md").write_text("Use tabs.")
        t = self.worker('tool use_skill {"name": "own"}')
        self.rest(self.tid)
        self.assertIn("Use tabs.", text_of(Backend.requests[0]["messages"][0]))
        self.assertIn("Do it so.", projects.last_answer(t))

    def test_a_skill_is_saved_after_a_yes(self):
        call = json.dumps({"name": "log-notes", "description": "Notes: on logs", "instructions": "# Notes\nBe brief."})
        t = self.worker("tool save_skill " + call, mode="all")
        self.rest(self.tid)
        self.assertNotIn("save_skill", [x["function"]["name"] for x in Backend.requests[0]["tools"]])      # only beside skill-creator
        self.ok("send", id=self.tid, message={"content": 'tool use_skill {"name": "skill-creator"}'})
        self.rest(self.tid)
        self.assertIn("save_skill", [x["function"]["name"] for x in Backend.requests[-1]["tools"]])
        self.ok("send", id=self.tid, message={"content": "tool save_skill " + call})
        self.rest(self.tid)
        self.assertEqual(self.state(self.tid), "done", t)
        self.assertEqual(self.call("/projects/skills")[1]["data"][-1]["name"][:0], "")
        found = projects.tools.skills().discover()["log-notes"]
        self.assertEqual(found["description"], "Notes: on logs")
        self.ok("update", id=self.pid, mode="edits")
        self.ok("send", id=self.tid, message={"content": "tool save_skill " + call.replace("brief", "short")})
        self.assertIn("+Be short.", self.asked(t)["diff"])
        self.ok("answer", id=self.tid, ask=t["messages"][-1]["steps"][-1]["ask"], answer="deny")
        self.rest(self.tid)
        self.ok("send", id=self.tid, message={"content": "tool save_skill " + call.replace("log-notes", "../x")})
        self.rest(self.tid)
        self.assertIn("lower case words", projects.last_answer(t))
        with mock.patch.dict(os.environ, COLI_SKILLS_DIRS=os.pathsep.join((str(self.home / "first"), str(self.home / "skills")))):
            self.ok("update", id=self.pid, mode="all")      # one that is elsewhere is changed there
            self.ok("send", id=self.tid, message={"content": "tool save_skill " + call.replace("brief", "exact")})
            self.rest(self.tid)
        self.assertIn("Be exact.", Path(found["path"]).read_text(encoding="utf-8"))
        self.assertEqual(list((self.home / "first").rglob("*.md")), [])

    def test_a_command_waits_for_the_yes(self):
        t = self.worker('tool run_command {"command": "echo made> f.txt && echo hello"}')
        step = self.asked(t)
        self.assertEqual(step["command"], "echo made> f.txt && echo hello")
        self.assertFalse((self.folder / "f.txt").exists())
        self.ok("answer", id=self.tid, ask=step["ask"], answer="always")
        self.rest(self.tid)
        self.assertTrue((self.folder / "f.txt").exists())
        self.assertIn("Exit code 0\nhello", projects.last_answer(t))
        self.ok("send", id=self.tid, message={"content": 'tool run_command {"command": "echo made> f.txt && echo hello"}'})
        self.rest(self.tid)                           # this one is allowed now
        self.assertEqual(self.state(self.tid), "done")
        self.ok("send", id=self.tid, message={"content": 'tool run_command {"command": "echo other"}'})
        self.ok("answer", id=self.tid, ask=self.asked(t)["ask"], answer="deny", note="use make")   # another one is not
        self.rest(self.tid)
        self.assertIn("The user refused this. They said: use make", projects.last_answer(t))

    def test_edits_by_mode(self):
        t = self.worker('tool write_file {"path": "a.txt", "content": "one"}', mode="edits")
        self.rest(self.tid)
        self.assertEqual((self.folder / "a.txt").read_text(), "one")
        self.assertIn("+one", t["messages"][-1]["steps"][0]["diff"])
        self.ok("send", id=self.tid, message={"content": 'tool write_file {"path": ".git/hooks/pre-commit", "content": "x"}'})
        self.ok("answer", id=self.tid, ask=self.asked(t)["ask"], answer="deny")    # git would run that one
        self.rest(self.tid)
        self.ok("send", id=self.tid, message={"content": 'tool read_file {"path": "../secret"}'})
        self.rest(self.tid)
        self.assertIn("outside the project's folder", projects.last_answer(t))

    def test_stop_ends_the_command(self):
        slow = json.dumps({"command": f'"{sys.executable}" -c "import time; time.sleep(60)"'})
        t = self.worker("tool run_command " + slow, mode="all")
        self.until(lambda: self.tid in projects.RUNS and projects.RUNS[self.tid].procs)
        proc = next(iter(projects.RUNS[self.tid].procs))
        self.ok("stop", id=self.pid, all=True)
        self.rest(self.tid)
        self.assertEqual(t["state"], "stopped")
        self.assertIsNotNone(proc.poll())

    def test_delete_while_it_works_and_queue(self):
        t = self.worker("write")
        self.until(lambda: Backend.now == 1)
        self.ok("send", id=self.tid, message={"content": "and shorter"})
        Backend.gate.set()
        self.until(lambda: len(t["messages"]) == 4)
        self.rest(self.tid)
        self.assertEqual(projects.last_answer(t), "Working on: and shorter")
        Backend.gate.clear()
        self.ok("send", id=self.tid, message={"content": "again"})
        self.ok("delete", id=self.pid)
        self.rest(self.tid)
        self.assertEqual((projects.CONVS, list((self.home / "home" / "projects").iterdir()), projects.ENGINE["used"]), ({}, [], 0))

    def test_effort_is_the_thread_s_or_the_project_s_or_the_page_s(self):
        t, b = self.worker("tool list_files {}"), lambda: {k: Backend.requests[-1].get(k) for k in
                                                          ("enable_thinking", "reasoning_effort", "thinking_budget")}
        self.rest(t["id"])
        self.assertEqual(b(), {"enable_thinking": True, "reasoning_effort": "medium", "thinking_budget": 2048})

        def again(**opts):
            self.ok("send", id=t["id"], message={"content": "tool list_files {}"}, opts=opts)
            self.rest(t["id"])
            return b()
        self.assertEqual(again(effort="off"), {"enable_thinking": False, "reasoning_effort": None, "thinking_budget": None})
        self.ok("update", id=self.pid, effort="max")
        self.assertEqual(again(effort="off"), {"enable_thinking": True, "reasoning_effort": "xhigh", "thinking_budget": None})
        self.ok("update", id=t["id"], effort="low")
        Backend.refuses = "thinking_budget"          # a family that knows levels and no limit
        self.assertEqual(again(), {"enable_thinking": True, "reasoning_effort": "low", "thinking_budget": None})
        self.assertEqual(self.call("/projects/update", {"id": t["id"], "effort": "huge"})[0], 400)

    def test_each_conversation_gets_its_model(self):
        """the runs on the model in use go first, then the engine changes model once"""
        class Models:
            now, switched, chosen = "A", [], ""

            def default_model(self):
                return Models.chosen

            def set_default(self, path):
                Models.chosen = path

            def under_roots(self, path):
                return True

            def gateway_model_dir(self):
                return Models.now

            def gw_idle(self):
                return True

            def switch_model(self, path):
                self.switched.append(path)
                Models.now = path
                return {"state": "done"}
        with mock.patch.dict(projects.CFG, models=Models()):
            pid = self.project()
            projects.CONVS[pid].update(model="A", worker_model="B")
            Backend.gate.set()
            self.ok("send", id=pid, message={"content": "Plan the book"})
            self.until(lambda: projects.last_answer(projects.CONVS[pid]) == "Everything is finished." and not projects.RUNS)
            self.assertEqual((Models.switched, Models.chosen), (["B", "A"], "A"))
            tid = next(t["id"] for t in projects.threads_of(projects.CONVS[pid]))
            self.ok("update", id=tid, model="C")                    # a thread's own model comes first
            self.assertEqual(projects.wanted_model(projects.CONVS[tid]), projects.CONVS[tid]["model"])
            self.assertTrue(projects.wanted_model(projects.CONVS[tid]).endswith("C"))
            other = self.project()
            self.assertEqual(projects.wanted_model(projects.CONVS[other]), "A")          # the default of all
            # a chat of the page has the engine changed for it, and holds it until it is through
            self.ok("engine", id="chat1", model="D")
            self.assertTrue(Models.now.endswith("D"))
            self.assertEqual(projects.ENGINE["used"], 1)
            self.ok("send", id=other, message={"content": "Hi"})
            time.sleep(.3)
            self.assertEqual(self.state(other), "queued")
            self.ok("release", id="chat1")
            self.rest(other)
            self.assertEqual((Models.now, projects.ENGINE["used"]), ("A", 0))

    def test_only_this_page(self):
        self.assertEqual(self.call("/projects/create", {"title": "x"}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("/projects/create", {"title": "x"}, {"X-Colibri-UI": "0"})[0], 403)
        self.assertEqual(self.call("/projects/watch?rev=0", None, {"X-Forwarded-For": "8.8.8.8"})[0], 403)
        self.assertEqual(self.call("/projects/create", {"folder": os.path.expanduser("~")})[0], 400)

    SERVER = ("import socket,time; s=socket.create_server(('127.0.0.1',0)); "
              "print('ready on http://127.0.0.1:%d/app' % s.getsockname()[1], flush=True); time.sleep(60)")

    def tool(self, name, **args):
        self.ok("send", id=self.tid, message={"content": "tool %s %s" % (name, json.dumps(args))})
        self.rest(self.tid)
        return projects.CONVS[self.tid]["messages"][-1]["steps"][-1]

    def test_a_command_in_the_background(self):
        (self.home / "work").mkdir(exist_ok=True)
        (self.home / "work" / "srv.py").write_text(self.SERVER)
        Backend.gate.set()
        self.worker("hello", mode="all")
        self.rest(self.tid)
        self.addCleanup(projects.jobs.end)
        step = self.tool("run_command", command='"%s" srv.py' % sys.executable, background=True)
        self.assertEqual(step["state"], "ok", step)
        jobs = lambda: projects.summary(projects.CONVS[self.pid])["jobs"]      # noqa: E731
        self.until(lambda: jobs() and jobs()[0]["url"])
        self.assertRegex(jobs()[0]["url"], r"^http://localhost:\d+/app$")
        jid = jobs()[0]["id"]
        self.assertIn("ready on", self.tool("read_output", job=jid)["output"])
        other = self.project()
        self.assertEqual(self.call("/projects/job_stop", {"id": other, "job": jid})[0], 400)      # not that project's
        self.tool("stop_command", job=jid)
        self.assertEqual(jobs(), [])
        self.tool("run_command", command='"%s" srv.py' % sys.executable, background=True)
        proc = projects.jobs.JOBS[jobs()[0]["id"]]["proc"]
        self.ok("delete", id=self.pid)
        self.assertIsNotNone(proc.poll())

    def test_a_command_the_user_types(self):
        Backend.gate.set()
        t = self.worker("hello")
        self.rest(self.tid)
        self.ok("shell", id=self.tid, command="echo typed")
        self.assertEqual((t["messages"][-1]["role"], t["messages"][-1]["content"]), ("user", "!echo typed"))
        self.assertNotIn(self.tid, projects.RUNS)       # the model hears of it with the next message
        self.ok("send", id=self.tid, message={"content": "go on"})
        self.rest(self.tid)
        self.assertIn("typed\n</document>", text_of(Backend.requests[-1]["messages"][-1]))
        self.assertEqual(self.call("/projects/shell", {"id": self.project(), "command": "echo x"})[0], 400)

    def test_what_is_remembered(self):
        folder = str(self.home / "work")
        a, b, other = self.project(folder=folder), self.project(folder=folder), self.project()
        self.ok("send", id=a, message={"content": 'tool remember {"note": "tests run with make"}'})
        self.rest(a)
        self.assertIn("tests run with make", projects.system_text(projects.CONVS[b]))      # a session on the same folder
        self.assertNotIn("tests run", projects.system_text(projects.CONVS[other]))
        self.assertEqual(projects.summary(projects.CONVS[b])["notes"], "- tests run with make")
        self.assertEqual(self.call("/projects/update", {"id": a, "notes": "x" * 4001})[0], 400)
        self.ok("update", id=a, notes="")
        self.assertEqual(json.loads((self.home / "home" / "notes.json").read_text()), {})

    def test_a_task_the_coordinator_proposes(self):
        pid = self.project(mode="all")
        projects.schedule.CFG["file"] = str(self.home / "home" / "schedule.json")
        self.addCleanup(projects.schedule.TASKS.clear)
        ask = 'tool schedule_task {"title": "Digest", "prompt": "Read the log", "every": "daily", "at": "07:30"}'
        for answer, n in (("deny", 0), ("allow", 1)):
            self.ok("send", id=pid, message={"content": ask})
            step = self.asked(projects.CONVS[pid])      # also where nothing else is asked
            self.assertEqual((step["risk"], step["command"]), ("task", "Read the log"))
            self.ok("answer", id=pid, ask=step["ask"], answer=answer)
            self.rest(pid)
            self.assertEqual(len(projects.schedule.TASKS), n)
        self.assertEqual(projects.schedule.TASKS[0]["mode"], "ask")


class ToolsTest(unittest.TestCase):
    def test_a_link_out_of_the_folder_is_not_followed(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            Path(b, "secret").write_text("needle")
            try:
                os.symlink(b, os.path.join(a, "out"))
                os.symlink(os.path.join(b, "secret"), os.path.join(a, "file"))
            except OSError:
                self.skipTest("no links here")
            for name, args in (("read_file", {"path": "out/secret"}), ("write_file", {"path": "out/x", "content": ""}),
                               ("read_file", {"path": "file"})):
                with self.assertRaisesRegex(ValueError, "outside"):
                    tools.prepare(name, args, a, False, True)
            run = mock.Mock(check=lambda: None)
            self.assertEqual(tools.prepare("search_files", {"text": "needle"}, a, False, True).go(run), "Nothing found.")

    def test_what_the_user_is_shown_hides_nothing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        call = tools.prepare("run_command", {"command": "echo ok \u202e#\r rm x"}, tmp.name, False, True)
        self.assertEqual(call.shown["command"], "echo ok <U+202E>#<U+000D> rm x")
        for path in (".claude/settings.json", ".mcp.json", "sub/.git::$DATA/x"):
            self.assertEqual(tools.prepare("write_file", {"path": path, "content": "x"}, tmp.name, False, True).risk, "guard", path)

    def test_a_coordinator_only_reads(self):
        for name in ("write_file", "edit_file", "run_command"):
            with self.assertRaisesRegex(ValueError, "no tool"):
                tools.prepare(name, {}, "/tmp", False, False)

    def test_windows_line_ends_are_kept(self):
        with tempfile.TemporaryDirectory() as a:
            Path(a, "f").write_bytes(b"one\r\ntwo\r\n")
            tools.prepare("edit_file", {"path": "f", "old_text": "one\ntwo", "new_text": "1\n2"}, a, False, True).go(mock.Mock())
            self.assertEqual(Path(a, "f").read_bytes(), b"1\r\n2\r\n")

    def test_security_tools(self):
        def do(name, **args):
            return tools.prepare(name, args, None, True, True).go(None)
        out = do("extract_iocs", text="hxxps://evil[.]example/a 8.8.8.8 10.0.0.1 cmd.exe CVE-2021-44228")
        for word in ("hxxps://evil[.]example/a", "8[.]8[.]8[.]8", "internal ips (1):\n10.0.0.1", "CVE-2021-44228"):
            self.assertIn(word, out)
        self.assertNotIn("cmd", out)
        self.assertIn("iex 'hi there'", do("decode_text", text="powershell -enc aQBlAHgAIAAnAGgAaQAgAHQAaABlAHIAZQAnAA=="))
        mail = "From: a@corp.example\nReply-To: b@evil.example\nSubject: s\nContent-Type: text/html\n\n<a href='http://evil.example'>http://corp.example</a>"
        out = do("parse_email", text=mail)
        self.assertIn("Reply-To is at another domain", out)
        self.assertIn("shows corp[.]example and goes to evil[.]example", out)


class LoginTest(Served):
    password = "a long enough password"

    def test_nothing_without_the_password(self):
        for path in ("/projects/watch?rev=0", "/health", "/v1/models", "/models/catalog", "/web/status"):
            self.assertEqual(self.call(path)[0], 401, path)
        self.assertEqual(self.call("/v1/models", None, {"Authorization": "Bearer x"})[0], 401)   # no key there: nobody checks it
        self.assertIn("Sign in", self.call("/")[1])
        self.assertEqual(self.call("/brand")[1]["name"], brand.NAME)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/brand/logo") as r:
            self.assertTrue(r.read().startswith(b"\x89PNG"))
        self.assertEqual(self.call("/brand", {"name": "x"})[0], 401)
        self.assertEqual(self.call("/login", {"password": "wrong"})[0], 401)
        self.assertEqual(self.call("/login", {"password": self.password}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("/login", {"password": self.password})[0], 204)
        cookie = self.headers["Set-Cookie"]
        self.assertIn("HttpOnly; SameSite=Strict", cookie)
        me = {"Cookie": cookie.split(";")[0], "X-Forwarded-For": "8.8.8.8", "Host": "colibri.example"}   # behind a proxy
        self.assertEqual(self.call("/projects/create", {"title": "x"}, me)[0], 200)
        self.assertEqual(self.call("/v1/models", None, me)[0], 200)
        self.assertEqual(self.call("/projects/create", {"title": "x"}, dict(me, Origin="http://evil.example"))[0], 403)
        self.assertTrue(self.call("/brand", None, me)[1]["login"])
        self.assertEqual(self.call("/logout", {}, dict(me, Origin="http://evil.example"))[0], 403)
        self.assertEqual(self.call("/logout", {}, me)[0], 204)
        self.assertEqual(self.call("/v1/models", None, me)[0], 401)      # the cookie, kept by somebody, is worth nothing
        for _ in range(10):
            self.call("/login", {"password": "wrong"})
        self.assertEqual(self.call("/login", {"password": self.password})[0], 429)

    def test_a_proxy_that_signed_the_user_in(self):
        key = "k" * 40
        me = {"X-Nightjar-Proxy-Key": key, "X-Nightjar-User": "alex@example.com"}
        self.assertEqual(self.call("/projects/create", {"title": "x"}, me)[0], 401)      # none is set: the header says nothing
        with mock.patch.object(Handler, "proxy_key", key):
            self.assertEqual(self.call("/projects/create", {"title": "x"}, me)[0], 200)
            self.assertEqual(self.call("/brand", None, me)[1]["user"], "alex@example.com")
            self.assertNotIn("user", self.call("/brand", None, dict(me, **{"X-Nightjar-Proxy-Key": "k"}))[1])
            self.assertEqual(self.call("/projects/create", {"title": "x"}, dict(me, **{"X-Nightjar-Proxy-Key": "k"}))[0], 401)
            self.assertEqual(self.call("/projects/create", {"title": "x"}, dict(me, Origin="http://evil.example"))[0], 403)

    def test_the_proxy_says_the_roles_too(self):
        key = "k" * 40
        me = {"X-Nightjar-Proxy-Key": key, "X-Nightjar-User": "alex@example.com", "X-Nightjar-Roles": "reader"}
        roles = sys.modules["roles"]
        self.addCleanup(lambda: (setattr(roles, "POLICY", None), roles.NOW.update(roles=[], user="")))
        with mock.patch.object(Handler, "proxy_key", key), mock.patch.object(roles, "POLICY", {"analyst": {"can": ["commands", "tasks"]}}):
            self.assertEqual(self.call("/brand", None, me)[1]["can"], [])
            pid = self.call("/projects/create", {"title": "x", "folder": str(self.home)}, me)[1]["id"]
            code, said = self.call("/projects/shell", {"id": pid, "command": "echo hi"}, me)
            self.assertEqual((code, "commands" in said["error"]), (403, True))
            self.assertEqual(self.call("/projects/task_save", {"title": "t", "prompt": "p", "every": "daily"}, me)[0], 403)
            # what the caller writes itself is not the proxy's word
            self.assertEqual(self.call("/projects/shell", {"id": pid, "command": "echo hi"}, dict(me, **{"X-Nightjar-Proxy-Key": "no"}))[0], 401)
            me["X-Nightjar-Roles"] = "analyst"
            self.assertEqual(self.call("/brand", None, me)[1]["can"], ["commands", "tasks"])
            self.assertEqual(self.call("/projects/shell", {"id": pid, "command": "echo hi"}, me)[0], 200)

    def test_a_space_names_who_wrote_and_refuses_a_tab_of_another(self):
        key = "k" * 40
        me = {"X-Nightjar-Proxy-Key": key, "X-Nightjar-User": "alex", "X-Nightjar-Space": "soc"}
        roles = sys.modules["roles"]
        self.addCleanup(lambda: roles.NOW.update(roles=[], user=""))
        with mock.patch.object(Handler, "proxy_key", key), mock.patch.object(roles, "SPACE", "soc"):
            self.assertEqual(self.call("/brand", None, me)[1]["space"], "soc")
            pid = self.call("/projects/create", {"title": "x"}, me)[1]["id"]
            self.assertEqual(self.call("/projects/send", {"id": pid, "message": {"content": "hi"}}, me)[0], 200)
            self.assertEqual(projects.CONVS[pid]["messages"][0]["by"], "alex")
            self.assertEqual(self.call("/projects/send", {"id": pid, "message": {"content": "mine"}}, dict(me, **{"X-Nightjar-Space": ""}))[0], 409)
        with mock.patch.object(Handler, "proxy_key", key):      # and the other way: a tab of the space, now in the person's own
            self.assertEqual(self.call("/projects/create", {"title": "x"}, me)[0], 409)


class SpeechTest(Served):
    def installed(self, kind):
        folder = self.home / kind
        folder.mkdir()
        (folder / "model.bin").write_bytes(b"x")
        (self.home / "home" / "speech" / "lib").mkdir(parents=True, exist_ok=True)
        (self.home / "home" / "speech" / "lib" / "installed.txt").write_text(speech.wanted(), encoding="utf-8")
        (self.home / "home" / "speech" / (kind + ".json")).write_text(json.dumps({"path": str(folder)}))

    def test_a_recording_becomes_text(self):
        sound = {"X-File-Name": "call.mp3", "Content-Type": "application/octet-stream"}
        code, d = self.call("/doc/extract", b"sound", sound)
        self.assertEqual((code, "not installed" in d["error"]), (400, True))
        self.installed("listen")
        with mock.patch.object(speech, "work", return_value={"text": "[0:00] Hello", "language": "en", "seconds": 61.2}) as work:
            self.assertEqual(self.call("/doc/extract", b"sound", sound)[1]["text"], "[0:00] Hello")
        self.assertFalse(os.path.exists(work.call_args[0][0]["file"]))      # the copy is removed
        with mock.patch.object(speech, "wanted", return_value="newer versions"):
            self.assertFalse(self.call("/speech")[1]["listen"]["ready"])

    def test_the_translation_tool(self):
        call = {"text": "Uno. Due.\n\nTre", "source": "it-IT", "target": "swh_Latn"}
        with self.assertRaises(ValueError):       # not offered before it is installed
            tools.prepare("translate_text", call, None, False, True)
        self.installed("translate")
        with mock.patch.object(speech, "work", return_value={"text": "ok"}) as work:
            self.assertEqual(tools.prepare("translate_text", call, None, False, True).go(None), "ok")
        job = work.call_args[0][0]
        self.assertEqual((job["from"], job["to"], job["lines"]), ("ita_Latn", "swh_Latn", ["Uno.", "Due.", "", "Tre"]))
        with self.assertRaises(ValueError):
            tools.prepare("translate_text", dict(call, target="../x"), None, False, True)

    def test_an_install_that_fails_says_why(self):
        self.assertEqual(self.call("/speech", {"kind": "listen"}, {"X-Colibri-UI": "0"})[0], 403)
        with mock.patch.object(speech.subprocess, "run", return_value=mock.Mock(returncode=1, stdout=b"no network")):
            self.call("/speech", {"kind": "listen"})
            self.until(lambda: self.call("/speech")[1]["listen"]["error"])
        d = self.call("/speech")[1]["listen"]
        self.assertEqual((d["ready"], d["installing"], d["error"]), (False, False, "no network"))


    def test_a_picture_and_a_scan_become_text(self):
        photo = {"X-File-Name": "note.PNG", "Content-Type": "application/octet-stream"}
        code, d = self.call("/doc/extract", b"png", photo)
        self.assertEqual((code, "not installed" in d["error"]), (400, True))
        lib = self.home / "home" / "speech" / "ocr"
        lib.mkdir(parents=True)
        (lib / "installed.txt").write_text(speech.wanted("read"), encoding="utf-8")
        self.assertTrue(self.call("/speech")[1]["read"]["ready"])
        with mock.patch.object(speech, "work", return_value={"pages": {"1": "Host WS-01"}}) as work:
            self.assertEqual(self.call("/doc/extract", b"png", photo)[1]["text"], "Host WS-01")
            self.assertEqual(work.call_args[0][0]["do"], "read")
            (self.home / "w").mkdir()
            (self.home / "w" / "note.png").write_bytes(b"png")      # and for a thread
            call = tools.prepare("read_file", {"path": "note.png"}, str(self.home / "w"), False, True)
            self.assertIn("Host WS-01", call.go(None))
            work.return_value = {"pages": {"2": "Host WS-01"}}
            with mock.patch.dict(sys.modules, pymupdf=None, fitz=None), mock.patch("documents.pdf_text", return_value=["Typed text, long enough", ""]):
                d = self.call("/doc/extract", b"%PDF-1.4", dict(photo, **{"X-File-Name": "scan.pdf"}))[1]
            self.assertEqual((d["pages"], work.call_args[0][0]["pages"]), (2, [2]))      # only the page without text
            self.assertEqual(d["text"], "[Page 1]\nTyped text, long enough\n\n[Page 2, read from a scan]\nHost WS-01")


class PluginTest(Served):
    HOOKS = {"hooks": {"PreToolUse": [{"matcher": "Write|Edit", "hooks": [{"type": "command", "command": 'sh "$CLAUDE_PLUGIN_ROOT/block.sh"'}]}]}}
    SKILL = "---\nname: %s\ndescription: Look at logs\n---\n\nRead them."

    def zip(self, files):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for name, body in files.items():
                z.writestr(name, body)
        return out.getvalue()

    def add(self, data, name="mine.zip"):
        return self.call("/projects/plugin_add", {"zip": base64.b64encode(data).decode(), "name": name})

    def test_a_zip_of_the_user_s(self):
        link = zipfile.ZipInfo("top/skills/logs/link")
        link.external_attr = 0o120777 << 16
        code, d = self.add(self.zip({
            "top/.claude-plugin/plugin.json": '{"name": "Log Kit", "description": "For logs"}', "top/LICENSE": "MIT",
            "top/skills/logs/SKILL.md": self.SKILL % "logs", "top/skills/logs/ref/a.md": "more", "top/skills/logs/../../../out.md": "x",
            link: "/etc/passwd", "top/commands/triage.md": "---\ndescription: Sort them\n---\nSort $ARGUMENTS",
            "top/agents/reader.md": "---\nname: reader\ndescription: Reads logs\ntools: Read, Grep\n---\nYou only read.",
            "top/hooks/hooks.json": json.dumps(self.HOOKS), "top/block.sh": "echo not today >&2; exit 2",
            "top/.mcp.json": json.dumps({"mcpServers": {"kit": {"command": "${CLAUDE_PLUGIN_ROOT}/run", "args": ["x"]}}})}))
        self.assertEqual((code, d), (200, {"id": "log-kit", "skills": ["logs", "triage"], "agents": 1, "hooks": True, "servers": 1}))
        home = self.home / "home" / "plugins"
        self.assertEqual(sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file() and ".root" not in p.parts),
                         ["log-kit/LICENSE", "log-kit/logs/SKILL.md", "log-kit/logs/ref/a.md", "log-kit/plugin.json", "log-kit/triage/SKILL.md"])
        self.assertIn("triage", tools.skills().discover())      # a thread and the / of a chat have them
        own = self.call("/projects/plugins")[1]["installed"][0]
        self.assertEqual(own["about"], "For logs")
        kit = connectors.load()[0]      # its server is there, turned off, with the plugin's own folder in its command
        self.assertEqual((kit["on"], kit["command"][0]), (False, str(home / "log-kit" / ".root") + "/run"))
        self.assertTrue(plugins.agents()["reader"]["reads"])
        self.assertEqual(self.call("/projects/plugin_remove", {"id": "../projects"})[0], 400)
        self.assertEqual(self.call("/projects/plugin_remove", {"id": "log-kit"})[0], 200)
        self.assertNotIn("triage", tools.skills().discover())
        self.assertEqual(connectors.load(), [])

    def test_an_agent_only_reads_and_no_hook_runs(self):
        self.add(self.zip({"skills/logs/SKILL.md": self.SKILL % "logs", "hooks/hooks.json": json.dumps(self.HOOKS), "block.sh": "echo not today >&2; exit 2",
                           "agents/reader.md": "---\nname: reader\ndescription: Reads\ntools: Read\n---\nYou only read."}), "guard.zip")
        write = {"content": 'tool write_file {"path": "a.txt", "content": "one"}'}
        pid = self.call("/projects/create", {"title": "P", "folder": str(self.home / "w"), "mode": "all"})[1]["id"]

        def told(**more):
            tid = self.call("/projects/thread", {"id": pid})[1]["id"]
            projects.CONVS[tid].update(more)
            self.call("/projects/send", {"id": tid, "message": write})
            self.until(lambda: tid not in projects.RUNS)
            return projects.last_answer(projects.CONVS[tid])
        self.assertIn("there is no tool write_file", told(agent="reader"))
        self.assertIn("You only read.", text_of(Backend.requests[-1]["messages"][0]))
        self.assertIn("Saved", told())

    def test_what_is_refused(self):
        self.assertEqual(self.add(b"not a zip")[0], 400)
        self.assertIn("no skills", self.add(self.zip({"a/readme.md": "x"}))[1]["error"])
        many = {"s%d/SKILL.md" % i: self.SKILL % ("s%d" % i) for i in range(plugins.MAX_SKILLS + 1)}
        self.assertIn("too many", self.add(self.zip(many))[1]["error"])
        self.assertEqual(self.call("/projects/plugin_add", {"url": "https://evil.example/github.com/a/b"})[0], 400)

    def test_the_list_is_pinned(self):
        p = plugins.CATALOG[0]
        files = {"repo-1/%s/SKILL.md" % s: self.SKILL % s.rpartition("/")[2] for s in p["skills"]}
        with mock.patch.object(plugins, "github_zip", return_value=self.zip(files)) as hub:
            code, d = self.call("/projects/plugin_add", {"id": p["id"]})
            self.assertEqual((code, "not what was checked" in d["error"]), (400, True))
            self.assertEqual(self.call("/projects/plugins")[1]["installed"], [])
            _, _, taken = plugins.from_catalog(p)
            with mock.patch.dict(p, sha256=plugins.digest(taken)):
                self.assertEqual(len(self.call("/projects/plugin_add", {"id": p["id"]})[1]["skills"]), len(p["skills"]))
        self.assertEqual(hub.call_args[0], (p["repo"], p["commit"]))

    def test_a_marketplace_and_its_plugins(self):
        doc = json.dumps({"name": "My Shop", "plugins": [
            {"name": "logs", "description": "For logs", "source": "./skills/logs"},
            {"name": "ext", "source": {"source": "url", "url": "https://github.com/o/r.git"}},
            {"name": "np", "source": {"source": "npm", "package": "x"}}]})
        files = {"shop-main/.claude-plugin/marketplace.json": doc, "shop-main/skills/logs/SKILL.md": self.SKILL % "logs"}
        with mock.patch.object(plugins, "github_zip", return_value=self.zip(files)):
            self.assertEqual(self.call("/projects/marketplace_add", {"url": "evil.example/github.com/me/shop"})[0], 400)
            code, d = self.call("/projects/marketplace_add", {"url": "https://github.com/me/shop"})
            self.assertEqual((code, d), (200, {"id": "my-shop", "plugins": 2}))      # npm plugin is not installable
            m = self.call("/projects/plugins")[1]["marketplaces"]
            self.assertEqual([m[0]["name"], len(m[0]["plugins"]), m[0]["plugins"][2]["url"]], ["My Shop", 3, None])
            self.assertTrue(m[0]["plugins"][0]["url"].endswith("/me/shop/tree/HEAD/skills/logs"))
            self.assertEqual(self.call("/projects/plugin_add", {"url": m[0]["plugins"][0]["url"]})[1]["skills"], ["logs"])
        self.assertIn("logs", tools.skills().discover())
        self.assertEqual(self.call("/projects/marketplace_remove", {"id": "nope"})[0], 400)
        self.assertEqual(self.call("/projects/marketplace_remove", {"id": "my-shop"})[1], {"ok": True})
        self.assertEqual(self.call("/projects/plugins")[1]["marketplaces"], [])

    def test_plugins_at_the_top_of_a_marketplace_are_each_their_own_skills(self):
        # anthropics/skills: every plugin is "./" with its list of skills
        doc = json.dumps({"name": "Tops", "plugins": [
            {"name": "docs", "description": "Documents", "source": "./", "skills": ["./skills/one", "./skills/two"]},
            {"name": "api", "source": "./", "skills": ["./skills/three"]},
            {"name": "out", "source": "./../elsewhere"}]})
        files = dict({"tops-main/.claude-plugin/marketplace.json": doc},
                     **{"tops-main/skills/%s/SKILL.md" % n: self.SKILL % n for n in ("one", "two", "three")})
        with mock.patch.object(plugins, "github_zip", return_value=self.zip(files)):
            self.assertEqual(self.call("/projects/marketplace_add", {"url": "https://github.com/me/tops"})[1]["plugins"], 2)
            for name, skills in (("docs", ["one", "two"]), ("api", ["three"])):
                d = self.call("/projects/plugin_add", {"market": "tops", "plugin": name})[1]
                self.assertEqual((d["id"], d["skills"]), (name, skills))
            self.assertEqual(self.call("/projects/plugin_add", {"market": "tops", "plugin": "out"})[0], 400)
        self.assertEqual({p["id"]: p["about"] for p in plugins.installed()}, {"docs": "Documents", "api": ""})


MCP = r"""
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "look.up", "description": "Look a host up", "annotations": {"readOnlyHint": True},
                        "inputSchema": {"type": "object", "properties": {"host": {"type": "string"}}}},
                       {"name": "isolate", "description": "Cut a host off", "inputSchema": {"type": "object", "properties": {}}}]}
    else:
        r = {"content": [{"type": "text", "text": "%s %s" % (m["params"]["name"], m["params"]["arguments"].get("host"))}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


class Service(BaseHTTPRequestHandler):
    """an MCP server on the web that wants a login, and the login service beside it"""
    good = "key-1"

    def log_message(self, *a):
        pass

    def reply(self, code, d, **headers):
        body = json.dumps(d).encode()
        self.send_response(code)
        for k, v in dict({"Content-Type": "application/json", "Content-Length": len(body)}, **headers).items():
            self.send_header(k.replace("_", "-"), str(v))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        top = "http://127.0.0.1:%d" % self.server.server_port
        if self.path == "/.well-known/oauth-protected-resource/mcp":
            return self.reply(200, {"authorization_servers": [top], "scopes_supported": ["read"]})
        if self.path == "/.well-known/oauth-authorization-server":
            return self.reply(200, {"authorization_endpoint": top + "/authorize", "token_endpoint": top + "/token", "registration_endpoint": top + "/register"})
        self.reply(404, {})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.path == "/register":
            return self.reply(201, {"client_id": "me"})
        if self.path == "/token":
            f = dict(parse_qsl(raw))
            Service.asked = f
            if f["grant_type"] == "refresh_token":
                Service.good = "key-2"
            return self.reply(200, {"access_token": Service.good, "refresh_token": "again", "expires_in": 3600})
        if self.headers.get("Authorization") != "Bearer " + Service.good:
            return self.reply(401, {}, WWW_Authenticate="Bearer")
        m = json.loads(raw)
        if "id" not in m:
            return self.reply(202, {})
        body = ("event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "ping"}]}}) + "\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ConnectorTest(Served):
    def setUp(self):
        super().setUp()
        self.addCleanup(connectors.shutdown)

    def kit(self):
        (self.home / "kit.py").write_text(MCP)
        code, d = self.call("/projects/connector_add", {"json": json.dumps({"mcpServers": {"Kit": {
            "command": sys.executable, "args": [str(self.home / "kit.py")], "env": {"KIT_KEY": "hush"}}}})})
        self.assertEqual((code, d), (200, {"ids": ["kit"], "id": "kit", "tools": 2}))

    def test_a_thread_uses_a_connector_after_a_yes(self):
        self.kit()
        seen = self.call("/projects/connectors")[1]
        self.assertNotIn("hush", json.dumps(seen))
        self.assertEqual((seen["connectors"][0]["env"], seen["connectors"][0]["on"]), (["KIT_KEY"], True))
        pid = self.call("/projects/create", {"title": "P"})[1]["id"]
        tid = self.call("/projects/thread", {"id": pid})[1]["id"]
        t = projects.CONVS[tid]
        self.call("/projects/send", {"id": tid, "message": {"content": 'tool mcp__kit__look_up {"host": "ws1"}'}})
        self.until(lambda: t["state"] == "ask")
        step = t["messages"][-1]["steps"][-1]
        self.assertEqual((step["risk"], step["label"]), ("connector", "Kit \u00b7 look.up"))
        self.call("/projects/answer", {"id": tid, "ask": step["ask"], "answer": "always"})
        self.until(lambda: tid not in projects.RUNS)
        self.assertEqual(projects.last_answer(t), "It said: look.up ws1")
        offered = {x["function"]["name"] for x in Backend.requests[-1]["tools"]}
        self.assertLessEqual({"mcp__kit__look_up", "mcp__kit__isolate"}, offered)
        self.call("/projects/update", {"id": pid, "connectors": []})      # not for this project
        self.assertEqual(connectors.offered([]), {})
        self.assertEqual(list(connectors.offered(reading=True)), ["mcp__kit__look_up"])      # a plan
        self.assertEqual([x["function"]["name"] for x in connectors.schemas(context=100)], ["find_connector_tool", "use_connector_tool"])
        self.assertIn("mcp__kit__isolate", connectors.search("cut host off"))
        call = connectors.prepare("use_connector_tool", {"tool": "mcp__kit__isolate", "arguments": {}})
        self.assertEqual((call.risk, call.go(mock.Mock())), ("connector", "isolate None"))
        self.call("/projects/connector_update", {"id": "kit", "off": ["isolate"]})
        self.assertEqual(list(connectors.offered()), ["mcp__kit__look_up"])

    def test_a_login(self):
        Service.good = "key-1"
        web = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        d = self.call("/projects/connector_add", {"at": "http://127.0.0.1:%d/mcp" % web.server_port, "name": "Web"})[1]
        self.assertTrue(d["login"])
        origin = "http://127.0.0.1:%d" % self.port
        url = self.call("/projects/connector_login", {"id": "web", "origin": origin})[1]["url"]
        q = dict(parse_qsl(urlparse(url).query))
        self.assertEqual((q["redirect_uri"], q["code_challenge_method"], q["client_id"]), (origin + "/projects/login", "S256", "me"))
        self.assertIn("too old", self.call("/projects/login?code=x&state=guess")[1])
        self.assertIn("Connected", self.call("/projects/login?code=x&state=" + q["state"])[1])
        self.assertIn("too old", self.call("/projects/login?code=x&state=" + q["state"])[1])      # good once
        self.assertEqual(hashlib.sha256(Service.asked["code_verifier"].encode()).digest(), base64.urlsafe_b64decode(q["code_challenge"] + "="))
        self.assertEqual(list(connectors.offered()), ["mcp__web__ping"])
        Service.good = "expired"      # the key it has is refused: it gets another by itself
        self.assertEqual(self.call("/projects/connector_test", {"id": "web"})[1]["tools"], 1)
        self.assertEqual(Service.asked["refresh_token"], "again")
        self.assertNotIn("key-2", json.dumps(self.call("/projects/connectors")[1]))

    def test_a_login_elsewhere_is_refused(self):
        c = {"url": "https://mcp.example/mcp"}
        meta = {"authorization_endpoint": "https://login.example/a", "token_endpoint": "https://login.example/t"}
        for about, more in (({"resource": "https://graph.example/"}, {}), ({}, {"token_endpoint": "http://127.0.0.1:8000/v1"}),
                            ({}, {"registration_endpoint": "http://localhost/x"})):
            with mock.patch.object(connectors, "get_json", side_effect=[about or None] + [None] * (not about) + [dict(meta, **more)]):
                with self.assertRaisesRegex(ValueError, "refused"):
                    connectors.login_service(c)
        with mock.patch.object(connectors.OPEN, "open") as opened:
            self.assertIsNone(connectors.get_json("http://127.0.0.1:1/x", c))
            opened.assert_not_called()

    def test_what_is_refused(self):
        for b in ({"at": "http://example.com/mcp"}, {"json": "{}"}, {"json": "no"}, {"id": "github"}, {}):
            self.assertEqual(self.call("/projects/connector_add", b)[0], 400, b)
        self.assertIn("not installed", self.call("/projects/connector_add", {"at": "no-such-program-here"})[1]["error"])


class ScheduleTest(Served):
    def test_when_it_is_due(self):
        def due(now, **t):
            d = schedule.following(dict({"at": "09:30"}, **t), datetime.fromisoformat(now))
            return d and d.isoformat(timespec="minutes")
        self.assertEqual(due("2026-12-25T09:30", every="weekdays"), "2026-12-28T09:30")      # a Friday
        self.assertEqual(due("2026-12-25T09:29", every="daily"), "2026-12-25T09:30")
        self.assertEqual(due("2026-12-25T09:30", every="weekly", day=4), "2027-01-01T09:30")
        self.assertEqual(due("2026-12-31T23:40", every="hourly"), "2027-01-01T00:30")
        self.assertEqual(due("2026-12-25T10:00", every="once", date="2026-12-25"), None)
        self.assertEqual(due("2026-12-25T10:00", every="manual"), None)

    def test_a_task_starts_a_session(self):
        file = str(self.home / "schedule.json")
        schedule.start(file, projects.do)
        self.addCleanup(schedule.TASKS.clear)
        code, d = self.call("/projects/task_save", {"title": "Morning", "prompt": "Look at the news", "every": "daily", "at": "08:00"})
        self.assertEqual(code, 200, d)
        soon = datetime.fromisoformat(self.call("/projects/tasks")[1]["tasks"][0]["next"])
        schedule.due_now(soon - timedelta(minutes=1))
        self.assertEqual(projects.CONVS, {})
        schedule.start(file, projects.do)      # a restart: what passed meanwhile runs once
        schedule.due_now(soon + timedelta(days=2))
        schedule.due_now(soon + timedelta(days=2))
        (p,) = projects.CONVS.values()
        self.until(lambda: p["id"] not in projects.RUNS)
        self.assertEqual(projects.last_answer(p), "Plain: Look at the news")
        t = self.call("/projects/tasks")[1]["tasks"][0]
        self.assertEqual((t["runs"][0]["id"], len(t["runs"])), (p["id"], 1))
        schedule.due_now(soon + timedelta(days=30))      # too old
        self.assertEqual(len(projects.CONVS), 1)
        self.assertEqual(self.call("/projects/task_save", {"title": "a", "prompt": "b", "every": "daily", "at": "25:00"})[0], 400)
        self.assertEqual(self.call("/projects/task_delete", {"id": t["id"]})[0], 200)


@unittest.skipUnless(shutil.which("git"), "needs git")
class GitTest(Served):
    def git(self, *words, at=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *words], cwd=at or self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def setUp(self):
        super().setUp()
        self.repository()

    def repository(self):
        self.git = getattr(self, "git", None) or (lambda *w, at=None: GitTest.git(self, *w, at=at))
        for k in ("GIT_AUTHOR", "GIT_COMMITTER"):
            for a, b in (("NAME", "t"), ("EMAIL", "t@example.com")):
                env = mock.patch.dict(os.environ, {k + "_" + a: b})
                env.start()
                self.addCleanup(env.stop)
        self.repo, self.origin = self.home / "repo", self.home / "origin.git"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("one\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        self.git("init", "-q", "--bare", str(self.origin))
        self.git("remote", "add", "origin", str(self.origin))

    def test_a_session_on_a_copy_of_its_own(self):
        code, d = self.call("/projects/create", {"title": "Fix it", "folder": str(self.repo), "own_copy": True})
        self.assertEqual(code, 200, d)
        p = projects.CONVS[d["id"]]
        work = Path(p["folder"])
        (work / "a.txt").write_text("two\n")
        (work / "new file.txt").write_text("x")
        s = self.call("/projects/git?id=" + p["id"])[1]
        self.assertEqual((s["branch"], s["base"], s["dirty"]), ("nightjar/fix-it-" + p["id"][:4], "main", True))
        self.assertEqual({f["path"] for f in s["files"]}, {"a.txt", "new file.txt"})
        self.assertIn("+two", self.call("/projects/gitdiff?id=%s&path=a.txt" % p["id"])[1]["diff"])
        self.assertIn("+x", self.call("/projects/gitdiff?id=%s&path=new%%20file.txt" % p["id"])[1]["diff"])
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")      # the user's own copy is not touched
        self.assertEqual(self.call("/projects/git_commit", {"id": p["id"], "message": ""})[0], 400)
        self.assertEqual(self.call("/projects/git_commit", {"id": p["id"], "message": "second"})[0], 200)
        self.assertEqual(self.call("/projects/git_push", {"id": p["id"]})[1], {"branch": s["branch"]})
        self.assertEqual(self.git("log", "-1", "--format=%s", s["branch"], at=self.origin), "second")
        s = self.call("/projects/git?id=" + p["id"])[1]
        self.assertEqual((s["dirty"], s["ahead"], s["pushed"], len(s["files"])), (False, 0, True, 2))
        (work / "more.txt").write_text("not committed")
        self.assertEqual(self.call("/projects/delete", {"id": p["id"]})[1], {"kept": str(work)})
        self.assertTrue((work / "more.txt").exists())

    def test_a_repository_s_settings_run_nothing(self):
        (self.repo / ".gitattributes").write_text("* filter=x diff=x\n")
        for k in ("core.fsmonitor", "filter.x.clean", "filter.x.process", "diff.x.textconv", "diff.x.command", "diff.external"):
            self.git("config", k, "touch '%s'; cat" % (self.home / "ran"))
        (self.repo / "a.txt").write_text("two\n")
        self.assertIn("a.txt", {f["path"] for f in gitwork.status(str(self.repo))["files"]})
        self.assertIn("+two", gitwork.diff(str(self.repo), "a.txt"))
        self.assertFalse((self.home / "ran").exists())

    def test_what_is_a_repository(self):
        of = gitwork.repo_of
        self.assertEqual(of("https://me:hush@git.example/a/b.git")[1], "git.example-a-b")
        self.assertEqual(of("https://github.com/a/b/tree/dev/x"), ("https://github.com/a/b.git", "a-b", "dev/x"))
        self.assertEqual(of("a/b#dev"), ("https://github.com/a/b.git", "a-b", "dev"))
        self.assertEqual(of("git@gitlab.com:a/b.git")[:2], ("git@gitlab.com:a/b.git", "git-gitlab.com-a-b"))
        for folder in ("/home/me/x", "~/x", "C:\\x", "", "ext::sh -c id"):
            self.assertIsNone(of(folder), folder)


class OfficeTest(Served):
    def test_a_thread_writes_office_files(self):
        folder = self.home / "w"
        folder.mkdir()

        def call(name, **args):
            return tools.prepare(name, args, str(folder), False, True).go(mock.Mock())
        md = "# Report\n\nTwo **hosts** & a <tag>.\n\n- one\n\n| Host | N |\n|---|---|\n| WS\\|1 | 2 |\n\n## Next\n\nPatch."
        for name in ("a.docx", "a.pptx"):
            call("write_file", path=name, content=md)
            text = call("read_file", path=name)
            for words in ("Report", "Two hosts & a <tag>.", "WS|1", "Patch."):
                self.assertIn(words, text)
        call("write_file", path="a.docx", content="Again")      # a file already there is replaced
        self.assertNotIn("Report", call("read_file", path="a.docx"))
        call("write_file", path="a.xlsx", content='Host,N,Id\n"=cmd()",2,007\n')
        with zipfile.ZipFile(folder / "a.xlsx") as z:
            sheet = z.read("xl/worksheets/sheet1.xml").decode()
        self.assertIn('t="inlineStr"><is><t xml:space="preserve">=cmd()', sheet)      # text, never a formula
        self.assertIn("<v>2</v>", sheet)
        self.assertIn(">007<", sheet)

    def test_the_page_downloads_an_answer(self):
        head = {"X-File-Name": "a.docx", "Content-Type": "application/octet-stream", "X-Colibri-UI": "1"}
        for name, ui, status in (("a.docx", "1", 200), ("a.exe", "1", 400), ("a.docx", "0", 403)):
            req = urllib.request.Request("http://127.0.0.1:%d/doc/make" % self.port, data="# Ciao".encode(),
                                         headers=dict(head, **{"X-File-Name": name, "X-Colibri-UI": ui}))
            try:
                with urllib.request.urlopen(req) as r:
                    got, body = r.status, r.read()
            except urllib.error.HTTPError as e:
                got, body = e.code, b""
                e.close()
            self.assertEqual((name, got), (name, status))
            if got == 200:
                self.assertIn(b"Ciao", zipfile.ZipFile(io.BytesIO(body)).read("word/document.xml"))


class BrandTest(Served):
    def test_a_name_typed_in_settings(self):
        self.assertEqual(self.call("/brand", {"name": " Ours\n", "tagline": 3})[1], {"name": "Ours", "tagline": brand.TAGLINE})
        self.assertEqual(self.call("/brand")[1]["name"], "Ours")
        self.assertEqual(self.call("/brand", {"name": ""})[1]["name"], brand.NAME)
        self.assertEqual(self.call("/brand", {"name": "x"}, {"X-Colibri-UI": "0"})[0], 403)


@unittest.skipUnless(os.environ.get("COLI_TEST_BROWSER") == "1", "optional browser test")
class SkillbookTest(Served):
    TEXT = """---
name: guida
description: Leggere i log e dire che cosa non va
---

# Leggere i log

Non cancellare **mai** i log, tranne se lo dice il cliente. Vedi [qui](https://e.org/a) e `tail -f`.

- Prendi al massimo 20 righe per volta
- Chiedi il nome della macchina al cliente

```sh
# non toccare
cat a.log   # non toccare
```

| Campo | Che cosa significa |
|---|---|
| `ip` | L'indirizzo della macchina |
"""
    WORDS = {"Leggere i log e dire che cosa non va": "Read the logs and say what is wrong", "Leggere i log": "Read the logs",
             "Non cancellare **mai** i log, tranne se lo dice il cliente. Vedi [qui](https://e.org/a) e `tail -f`.":
             "**Never** delete the logs, unless the client says so. See [here](https://e.org/a) and `tail -f`.",
             "Prendi al massimo 20 righe per volta": "Take at most 20 lines at a time",
             "Chiedi il nome della macchina al cliente": "Ask the client for the name of the machine",
             "Campo": "Field", "non toccare": "do not touch", "Che cosa significa": "What it means", "L'indirizzo della macchina": "The address of the machine"}

    def ask(self, system, words, tokens):
        """a model that makes a mistake it can mend (a number), one it cannot (the code), and doubts the meaning of one line"""
        if system == skillbook.REVIEW:
            return next((m[1] for m in re.finditer(r"(?m)^(\d+)\| original: Chiedi", words)), "none")
        again, out = "was wrong" in words, []
        for n, src in re.findall(r"(?m)^(\d+)\| (.*)$", words):
            said = self.WORDS[src].replace("`tail -f`", "`tail`")
            if "20" in src and not again:
                said = said.replace("20", "200")
            if again and src.startswith("Chiedi"):
                said = "Always ask the client for the name of the machine"
            out.append("%s| %s" % (n, said))
        return "\n".join(out)

    def test_a_translation_keeps_everything_else(self):
        head, quoted = "description: Leggere i log e dire che cosa non va", 'description: "Leggere i log e dire che cosa non va"'
        self.assertEqual(skillbook.join(skillbook.split(self.TEXT)), self.TEXT.replace(head, quoted))
        out, look = skillbook.translate(self.TEXT, "English", self.ask)
        wanted = self.TEXT.replace(head, quoted)
        for src, said in sorted(self.WORDS.items(), key=lambda x: -len(x[0])):
            wanted = wanted.replace(src, said)
        self.assertEqual(out, wanted.replace("and `tail -f`", "and `tail`").replace("- Ask", "- Always ask"))
        self.assertEqual([(x["line"], x["why"]) for x in look], [(8, "code"), (11, "meaning")])
        self.assertEqual((skillbook.english(self.TEXT), skillbook.english(out)), (False, True))
        block = "```text\n\u2192 \u4e0d\u8981 run it\nkeep this one as it is\n```\n```sh\necho '\u4e0d\u8981'  # \u4e0d\u8981\n```"
        self.assertEqual([p["src"] for p in skillbook.split(block) if isinstance(p, dict)], ["\u4e0d\u8981 run it", "\u4e0d\u8981"])
        self.assertEqual(skillbook.join(skillbook.split(block)), block)

    def test_a_text_partly_in_english_already(self):
        short = "# \u72e9\u730e\u73af\n\nHypothesis, Data, Query, Investigate, Detect\n\n\u6bcf\u8f6e\u8f93\u51fa\uff1aconfirmed or rejected, and the Evidence ID, in one table"
        self.assertEqual((skillbook.english(short), skillbook.english("Read the logs of the client \u5ba2 and say what is wrong")), (False, True))
        asked = []

        def ask(system, words, tokens):
            asked.append((system, words))
            return "none" if system == skillbook.REVIEW else "1| Rules\uff08all of them\uff09\uff1a`a\uff0cb`\u3001x\uff1f"
        out, look = skillbook.translate("# Step 1\uff1aRecon\n\nRead the log.\n\n- \u89c4\u5219\uff08\u5168\u90e8\uff09\uff1a`a\uff0cb`\u3001x\uff1f\n", "English", ask)
        self.assertEqual((out, look), ("# Step 1: Recon\n\nRead the log.\n\n- Rules (all of them): `a\uff0cb`, x?\n", []))
        self.assertEqual([w.count("| ") for _, w in asked], [1, 2])      # only the line that is not in English
        self.assertEqual({s for s, _ in asked}, {skillbook.SYSTEM % {"lang": "English"}, skillbook.REVIEW})     # the engine keeps what it read of them

    def test_reading_saving_and_removing(self):
        def made(name):
            return next(x for x in self.call("/projects/skillbook")[1]["skills"] if x["name"] == name)

        def save(text, was, name="skill-creator", file="SKILL.md"):
            return self.call("/projects/skill_save", {"name": name, "was": {file: was}, "files": {file: text}})[0]
        one = self.call("/projects/skill?name=skill-creator")[1]
        self.assertEqual((made("skill-creator")["source"], one["inplace"], one["own"]), ("built in", False, False))
        text = one["text"] + "\nMine.\n"
        self.assertEqual(save(text, one["was"]), 200)
        two = self.call("/projects/skill?name=skill-creator")[1]      # a copy of the user's, which wins
        self.assertEqual((two["text"], two["own"], made("skill-creator")["source"]), (text, True, "yours"))
        self.assertNotEqual(one["folder"], two["folder"])
        self.assertEqual([save(text + x, two["was"]) for x in "ab"], [200, 400])     # the second did not see the first
        folder = Path(two["folder"])
        self.assertEqual({p.name: p.read_text(encoding="utf-8") for p in folder.glob("SKILL.md*")},
                         {"SKILL.md": text + "a", "SKILL.md.bak": text, "SKILL.md.orig": one["text"]})
        for file, words in (("../x.md", "a"), ("a.exe", "a"), ("SKILL.md", "no head")):
            self.assertEqual(save(words, "", file=file), 400, file)
        self.assertGreaterEqual(self.call("/projects/skill?name=skill-creator&file=../../x")[0], 400)
        self.assertEqual(self.call("/projects/skill_remove", {"name": "soc-triage"})[0], 400)
        aside = Path(self.call("/projects/skill_remove", {"name": "skill-creator"})[1]["aside"])
        self.assertEqual((folder.exists(), (aside / "SKILL.md").read_text(encoding="utf-8")), (False, text + "a"))
        self.assertEqual(made("skill-creator")["source"], "built in")


class PageTest(Served):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        super().setUp()
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch()
        self.addCleanup(browser.close)
        self.page = p = browser.new_page(viewport={"width": 1440, "height": 900})
        p.set_default_timeout(10000)
        self.errors = []
        p.on("pageerror", lambda e: self.errors.append(str(e)))
        p.on("console", lambda m: self.errors.append(m.text) if "Content Security Policy" in m.text else None)
        p.on("dialog", lambda d: d.accept(d.default_value))
        p.goto(f"http://127.0.0.1:{self.port}/?lang=en")
        p.locator("#pickerText").filter(has_text="Fake").wait_for()
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    def shot(self, name):
        if os.environ.get("COLI_TEST_SHOTS"):
            self.page.screenshot(path=os.path.join(os.environ["COLI_TEST_SHOTS"], name + ".png"))

    def says(self, text, where="#thread"):
        self.page.locator(where + " .md").filter(has_text=text).first.wait_for()

    def send(self, text):
        self.page.locator("#prompt").fill(text)
        self.page.locator("#prompt").press("Enter")

    def project(self, folder=""):
        p = self.page
        p.locator('[data-tab="code"]').click()
        p.locator("#newProj").click()
        p.locator("#projName").fill("Book")
        p.locator("#projInstr").fill("Write in plain words.")
        p.locator("#projFolder").fill(folder)
        p.locator("#projSoc").check()
        self.shot("dialog")
        p.locator("#projSave").click()
        p.locator("#topTitle").filter(has_text="Book").wait_for()
        p.locator("#panelCtx, #panelList").first.wait_for(state="attached")

    def test_the_model_is_told_the_user_s_language(self):
        p = self.page
        told = lambda: text_of(Backend.requests[-1]["messages"][0])      # noqa: E731

        def ask(text):
            n = len(Backend.requests)
            self.send(text)
            self.until(lambda: len(Backend.requests) > n)
            p.locator("#send").wait_for()
        ask("Hello")
        self.assertIn("The user's language is American English (en-US)", told())     # the page's, the browser's region
        p.locator('[data-view="settings"]:visible').first.click()
        self.assertEqual(p.locator("#setAnswer option").first.inner_text(), "Same as the page")
        p.locator("#setAnswer").select_option("cy")
        self.project()
        ask("Hello")
        self.assertIn("The user's language is Welsh (cy)", told())
        self.assertTrue(text_of(Backend.requests[-1]["messages"][-1]).endswith("(Answer in Welsh.)"))
        self.assertEqual(p.locator("#thread .msg-user, #thread .bubble").first.inner_text().strip(), "Hello")   # not shown
        self.assertIn("You are the coordinator", told())

    def test_the_page_is_english_whatever_the_browser_s_language(self):
        cx = self.page.context.browser.new_context(locale="it-IT")
        self.addCleanup(cx.close)
        p = cx.new_page()
        p.add_init_script("localStorage.setItem('colibri.local.settings', '{\"lang\":\"de\"}')")     # chosen in an earlier version
        p.goto(f"http://127.0.0.1:{self.port}/")
        p.locator("#setAnswer option", has_text="Same as the page").wait_for(state="attached")
        self.assertEqual(p.evaluate("document.documentElement.lang"), "en")

    def test_a_project_goes_on_with_the_page_closed(self):
        p = self.page
        self.project()
        self.send("Plan the book")
        self.says("Three threads started.")
        rows = p.locator("#threadList [data-group=work] .trow")
        self.until(lambda: rows.count() == 3)
        p.locator('#threadList .tdot[data-s="queued"]').wait_for()
        self.assertEqual(p.locator(".pstat").inner_text().split(), ["Working", "3"])
        self.shot("threads")
        rows.filter(has=p.locator('.tdot[data-s="run"]')).first.click()          # beside its coordinator
        self.says("Working", "#sideThread")
        self.says("Three threads started.")
        self.shot("side")
        address = p.url
        p.goto("about:blank")
        Backend.gate.set()
        self.until(lambda: Backend.now == 0 and not projects.RUNS and not any(map(projects.unread, projects.CONVS.values())))
        p.goto(address)
        posts = p.locator("#thread .tpost")                                     # the project that was open
        self.until(lambda: posts.count() == 3)
        self.assertIn("Working on: write part two", posts.filter(has_text="Part two").inner_text())
        idle = p.locator("#threadList [data-group=idle] .trow")
        self.assertIn("Working on: write part two", idle.filter(has_text="Part two").inner_text())
        self.shot("posts")
        idle.filter(has_text="Part three").hover()
        idle.filter(has_text="Part three").locator("[data-done]").click()
        self.until(lambda: idle.count() == 2)
        p.locator("#threadSearch").fill("three")
        p.locator("#threadList [data-group=gone] .trow").wait_for()             # resolved, and found again
        p.locator("#threadSearch").fill("")
        p.locator(".navproj [data-tree]").click()
        p.locator(".navthread").filter(has_text="Part two").click()
        self.until(lambda: p.locator("#topTitle").inner_text() == "Book \u203a Part two")    # from the list: on its own
        p.locator("#projUp").click()
        idle.filter(has_text="Part two").click()                                # from the panel: beside, then on its own
        p.locator("#sideTitle").filter(has_text="Part two").wait_for()
        p.locator("#sideFull").click()
        self.assertEqual(p.locator("#topTitle").inner_text(), "Book \u203a Part two")
        self.send("and shorter")
        self.says("Working on: and shorter")
        p.locator("#projUp").click()                                            # back to the coordinator
        self.until(lambda: p.locator("#topTitle").inner_text() == "Book")
        p.locator(".navproj").hover()
        p.locator(".navproj [data-pin]").click()
        p.locator(".navlabel").filter(has_text="Pinned").wait_for()
        p.locator('[data-tab="chat"]').click()                                   # the chats are on their own side
        self.assertTrue(p.locator("#projbar").is_hidden())
        self.assertEqual(p.locator(".navproj").count(), 0)
        p.locator("#curEffort").select_option("low")
        Backend.refuses = "reasoning_effort"
        self.send("Hello")
        self.says("Plain: Hello")
        self.assertEqual((Backend.requests[-1]["thinking_budget"], "reasoning_effort" in Backend.requests[-1]), (512, False))
        self.assertNotIn("start_thread", json.dumps(Backend.requests[-1]))
        p.locator('[data-tab="code"]').click()                                   # and Code opens where it was left
        self.assertEqual(p.locator("#topTitle").inner_text(), "Book")
        p.locator(".navproj").hover()
        p.locator(".navproj [data-del]").click()
        p.locator(".navproj").wait_for(state="detached")
        self.assertEqual(len(p.evaluate("JSON.parse(localStorage['colibri.local.convs'])")), 1)

    def test_a_command_is_allowed_from_the_coordinator(self):
        p = self.page
        self.project(str(self.home / "work"))
        p.locator("#addThread").click()
        p.locator("#sideTitle").filter(has_text="New thread").wait_for()
        p.locator("#sideText").fill('tool run_command {"command": "echo one&& echo two"}')
        p.locator("#sideText").press("Enter")
        p.locator("#sideThread [data-answer=allow]").wait_for()
        self.assertIn("(1)", p.title())
        p.locator("#sideBack").click()
        p.locator("#threadList [data-group=ask] .trow").wait_for()
        self.assertEqual(p.locator("#threadCount").inner_text(), "1")
        p.locator(".askcard").wait_for()
        self.shot("ask")
        p.locator(".askcard [data-answer=allow]").click()
        p.locator(".askcard").wait_for(state="detached")
        p.locator("#threadList .trow").first.click()
        p.locator("#sideFull").click()
        self.says("It said: Exit code 0")
        p.locator("#thread .wdet summary").click()
        self.assertIn("two", p.locator("#thread .wdet").inner_text())
        p.locator("#prompt").fill('tool write_file {"path": "a.txt", "content": "x"}')
        p.locator("#prompt").press("Enter")
        p.locator("#thread [data-ask] input").fill("not now")
        p.locator("#thread [data-answer=deny]").click()
        self.says("They said: not now")
        self.send('tool ask_user {"question": "Which log?", "options": "proxy | firewall"}')
        p.locator("#thread [data-say=firewall]").click()
        self.says("The user says: firewall")
        p.locator("#curMode").select_option("plan")
        self.until(lambda: any(c.get("mode") == "plan" for c in projects.CONVS.values()))
        self.send('tool present_plan {"plan": "1. **write** b.txt"}')
        p.locator("#thread .planmd strong").wait_for()
        self.shot("plan")
        p.locator("#thread [data-answer=always]").click()
        self.says("The user approved the plan")
        self.send('tool write_file {"path": "b.txt", "content": "hello"}')
        self.says("Saved b.txt")
        self.send('tool update_tasks {"tasks": "[x] read\\n[ ] write"}')
        p.locator("#projbar .todos").filter(has_text="1/2").wait_for()
        p.locator("#projUp").click()
        p.locator("#ptabChg").click()
        p.locator(".chfile").filter(has_text="b.txt").locator("summary b").click()
        self.shot("changes")
        p.locator(".chfile [data-file='b.txt']").click()
        p.locator("#codeView").filter(has_text="hello").wait_for()
        p.locator("#prompt").press_sequentially("look at @b.t")
        p.locator("#slashPop [data-at='b.txt']").click()
        self.assertEqual(p.locator("#prompt").input_value(), "look at @b.txt ")
        p.locator("#prompt").fill("")
        p.locator("#ptabCtx").click()
        self.assertIn("Write in plain words.", p.locator("#panelCtx").inner_text())
        self.shot("steps")

    def test_the_name_and_a_skill(self):
        p = self.page
        p.evaluate("location.hash='st-brand'")
        self.assertGreater(p.evaluate("document.querySelector('.nav__logo').naturalWidth"), 0)
        self.shot("brand")
        p.locator("#brandName").fill("Acme SOC")
        p.locator("#brandName").press("Tab")
        self.until(lambda: p.locator(".nav__brand").text_content() == "Acme SOC")
        said = p.locator("#mascotToggle2").locator("xpath=..").locator("span").first
        self.until(lambda: said.text_content() == "Show Acme SOC above the message bar")
        # the page's own words take the name, a path in the same sentence keeps its own
        p.evaluate("""()=>{const d=document.createElement('p');d.id='own';
            d.textContent="acceso da un'altra installazione di colibri: /srv/colibri/c";document.body.append(d)}""")
        self.until(lambda: "Acme SOC" in p.locator("#own").text_content())
        self.assertIn("/srv/colibri/c", p.locator("#own").text_content())
        p.locator('[data-tab="code"]').click()
        p.locator("#navSkills").click()
        p.locator("#newSkill").click()                      # a project whose coordinator makes the skill
        self.until(lambda: any("# Skill creator" in text_of(r["messages"][0]) for r in Backend.requests))
        self.says("Plain: Help me create a skill.")
        p.locator('[data-tab="chat"]').click()

        def offered():
            p.locator("#prompt").fill("/house")
            return p.locator("#slashPop.open").count()
        self.until(offered)
        p.locator("#prompt").press("Enter")
        self.send("Hello")
        self.says("Plain: Hello")
        self.assertEqual(Backend.requests[-1]["skills"], ["house-style"])

    def test_a_session_starts_with_its_first_message(self):
        p = self.page
        self.assertTrue(p.locator("#curMode").is_hidden())
        p.locator('[data-tab="code"]').click()
        p.locator("#draftFolder").fill(str(self.home / "no" / "where"))
        self.shot("session")
        p.locator("#curMode").select_option("plan")
        self.send("Hello")
        p.locator("#bubble.show").wait_for()                       # refused: what was written is still there
        self.assertEqual((p.locator("#prompt").input_value(), projects.CONVS), ("Hello", {}))
        (self.home / "w").mkdir()
        p.locator("#draftFolder").fill(str(self.home / "w"))
        p.locator("#prompt").press("Enter")
        self.says("Plain: Hello")
        made, = projects.CONVS.values()
        self.assertEqual((made["title"], made["mode"], made["folder"]), ("Hello", "plan", str(self.home / "w")))
        self.assertEqual(p.locator("#topTitle").inner_text(), "Hello")
        p.reload()
        p.locator('[data-tab="code"][aria-pressed="true"]').wait_for()
        self.says("Plain: Hello")

    def test_plugins_and_models_windows(self):
        p = self.page
        kit = PluginTest.zip(self, {"SKILL.md": PluginTest.SKILL % "logs"})
        p.locator("#navPlug").click()
        p.locator("#mPlug .getrow").nth(3).wait_for()
        p.locator("#plugFile").set_input_files({"name": "Kit.zip", "mimeType": "application/zip", "buffer": kit})
        p.locator('[data-unplug="kit"]').wait_for()
        self.shot("plugins")
        p.locator('[data-unplug="kit"]').click()
        p.locator('[data-unplug="kit"]').wait_for(state="detached")
        p.keyboard.press("Escape")
        model = {"repo": "o/A-GGUF", "name": "Model A", "summary": "For logs", "quant": "Q4_K_M", "stem": "A-Q4_K_M", "bytes": 5e9, "dest": "/m/A"}
        state = {"jobs": [], "models": []}
        posts = []

        def answer(route):
            path = route.request.url.split("/models/")[1].partition("?")[0]
            if route.request.method == "POST":
                posts.append((path, route.request.post_data_json))
                state["jobs"] = [{"id": "1", "kind": "download", "title": "A", "dest": "/m/A", "state": "downloading", "done": 1, "total": 4, "started": 1}]
            route.fulfill(json={
                "picks": {"picks": [dict(model, fits=True), dict(model, name="Model B", dest="/m/B", fits=False)]},
                "jobs": {"jobs": state["jobs"]}, "local": {"models": state["models"], "can_switch": True, "default": ""}}.get(path, {}))
        p.route(re.compile("/models/(picks|jobs|local|download)"), answer)
        p.locator("#pickerBtn").click()
        p.locator("#menu [data-getmodels]").click()
        p.locator("#getList .getrow").nth(1).wait_for()
        self.assertTrue(p.locator("#getList .getrow").nth(1).locator("button").is_disabled())
        p.locator("#getList [data-get]").click()
        p.locator("#getList .progress").wait_for()
        self.shot("models")
        self.assertEqual(posts, [("download", {"repo": "o/A-GGUF", "stem": "A-Q4_K_M"})])
        state["jobs"][0]["state"], state["models"] = "done", [{"path": "/m/A", "name": "Model A", "max_slots": 1}]
        p.locator("#getList [data-usehere]").click()
        self.until(lambda: p.locator("#chipModelName").text_content() == "Model A")

    def test_a_connector_is_given_to_a_client(self):
        p, clients = self.page, self.home / "clients"
        for name in ("acme", "bolt"):
            (clients / name).mkdir(parents=True)
        env = mock.patch.dict(os.environ, COLI_CLIENTS_DIR=str(clients))
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(connectors.shutdown)
        (self.home / "kit.py").write_text(MCP)
        p.locator("#navPlug").click()
        p.locator('[data-pane="con"]').click()
        p.locator("#conAt").fill(json.dumps({"mcpServers": {"Kit": {"command": sys.executable, "args": [str(self.home / "kit.py")]}}}))
        p.locator("#conForm button").click()
        p.locator('[data-con="kit"][aria-checked="true"]').wait_for()
        self.assertEqual((connectors.offered(client="acme"), connectors.offered()), ({}, {}))      # nobody's yet
        p.locator('[data-conclient="kit"]').select_option("acme")
        self.until(lambda: connectors.offered(client="acme"))
        self.assertEqual((connectors.offered(client="bolt"), connectors.offered()), ({}, {}))
        self.until(lambda: p.locator('[data-conclient="kit"]').input_value() == "acme")
        self.shot("connector-client")
        self.assertEqual(self.errors, [])

    def test_a_connector_in_a_thread_and_a_chat(self):
        p = self.page
        self.addCleanup(connectors.shutdown)
        (self.home / "kit.py").write_text(MCP)
        p.locator("#navPlug").click()
        p.locator('[data-pane="con"]').click()
        p.locator('[data-addcon="falcon"]').click()      # asks for what it needs
        p.locator('[data-needs="falcon"] input').nth(2).wait_for()
        p.locator("#conAt").fill(json.dumps({"mcpServers": {"Kit": {"command": sys.executable, "args": [str(self.home / "kit.py")]}}}))
        p.locator("#conForm button").click()
        p.locator('[data-con="kit"][aria-checked="true"]').wait_for()
        p.locator('details[data-of="kit"] summary').click()
        self.shot("connectors")
        p.locator('[data-tool="isolate"]').uncheck()
        self.until(lambda: list(connectors.offered()) == ["mcp__kit__look_up"])
        p.keyboard.press("Escape")
        self.send("before")
        self.says("Plain: before")
        p.locator("#plusBtn").click()
        p.locator('[data-k="con"]').click()
        self.send('tool mcp__kit__look_up {"host": "ws9"}')      # the question to the user is a dialog, which setUp accepts
        self.says("Three threads started.")
        self.assertTrue(any(m["role"] == "tool" and "look.up ws9" in text_of(m) for m in Backend.requests[-1]["messages"]))
        p.evaluate("()=>{window.confirm=()=>false}")              # allowed once: not asked for again
        self.send('tool mcp__kit__look_up {"host": "ws8"}')
        self.until(lambda: any(m["role"] == "tool" and "look.up ws8" in text_of(m) for m in Backend.requests[-1]["messages"]) or p.wait_for_timeout(50))
        self.project()
        p.locator("#addThread").click()
        p.locator("#sideTitle").filter(has_text="New thread").wait_for()
        p.locator("#sideText").fill('tool mcp__kit__look_up {"host": "ws1"}')
        p.locator("#sideText").press("Enter")
        p.locator("#sideThread [data-answer=always]").wait_for()
        self.shot("connector-ask")
        p.locator("#sideThread [data-answer=always]").click()
        self.says("It said: look.up ws1", "#sideThread")

    def test_a_scheduled_task(self):
        p = self.page
        schedule.start(str(self.home / "schedule.json"), projects.do)
        self.addCleanup(schedule.TASKS.clear)
        p.locator('[data-tab="code"]').click()
        p.locator("#navTasks").click()
        p.locator("#taskNew").click()
        p.locator("#taskTitle").fill("Morning news")
        p.locator("#taskPrompt").fill("Look at the news")
        p.locator("#taskEvery").select_option("weekly")
        p.locator("#taskDay").select_option("2")
        p.locator("#taskAt").fill("08:10")
        self.shot("task")
        p.locator("#taskForm .sbtn--primary").click()
        p.locator("[data-taskrun]").wait_for()
        self.shot("tasks")
        self.assertEqual((schedule.TASKS[0]["day"], schedule.TASKS[0]["at"]), (2, "08:10"))
        p.locator("[data-taskrun]").click()
        self.says("Plain: Look at the news")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_a_session_on_its_own_branch(self):
        p = self.page
        GitTest.repository(self)
        p.locator('[data-tab="code"]').click()
        p.locator("#draftFolder").fill(str(self.repo))
        p.locator("#draftOwn").check()
        self.shot("draft-git")
        self.send("hello")
        self.says("Plain: hello")
        (c,) = projects.CONVS.values()
        Path(c["folder"], "a.txt").write_text("two\n")
        p.locator('[data-ptab="changes"]').click()
        p.locator('[data-diff="a.txt"] summary').click()
        p.locator("#panelChg pre .a").filter(has_text="+two").wait_for()
        self.shot("git")
        self.assertEqual(p.locator("#prForm").count(), 0)      # its origin is not GitHub
        p.locator('[data-git="commit"]').click()
        p.locator('[data-git="commit"]').wait_for(state="detached")
        p.locator('[data-git="push"]').click()
        p.locator('[data-git="push"]').wait_for(state="detached")
        self.assertIn("nightjar/hello", self.git("branch", at=self.origin))

    def test_commands_comments_and_memory(self):
        p, work = self.page, self.home / "work"
        work.mkdir(exist_ok=True)
        (work / "srv.py").write_text(
            "import http.server as h\nclass H(h.BaseHTTPRequestHandler):\n def do_GET(s):\n"
            "  s.send_response(200); s.end_headers(); s.wfile.write(b'<h1>Cookie: '+str(s.headers['Cookie']).encode()+b'</h1>')\n"
            "s=h.HTTPServer(('127.0.0.1',0),H); print('on http://127.0.0.1:%d/' % s.server_port, flush=True); s.serve_forever()\n")
        self.project(str(work))
        pid = next(iter(projects.CONVS))
        self.addCleanup(projects.jobs.end)
        self.send("!echo typed here")
        p.locator("#thread .shellout").filter(has_text="typed here").wait_for()
        projects.jobs.start('"%s" srv.py' % sys.executable, str(work), pid)
        if p.locator(".app[data-preview=open]").count() == 0:
            p.locator("#threadsBtn").click()
        p.locator("[data-live]").click()
        p.frame_locator("#liveBox iframe").locator("h1").filter(has_text="Cookie: None").wait_for()      # not this page's
        self.shot("preview")
        p.locator("#ptabThread").click()
        p.locator("[data-jobstop]").click()
        p.locator("#jobList .bgjob").wait_for(state="detached")
        self.send('tool remember {"note": "tests run with make"}')
        p.locator("#ptabCtx").click()
        p.locator("#panelCtx").filter(has_text="tests run with make").wait_for()
        c = projects.CONVS[pid]
        with projects.COND:
            t = projects.new_thread(c, "Writer")
            t["messages"].append({"role": "assistant", "content": "", "steps": [
                {"name": "write_file", "state": "ok", "label": "a.py", "diff": "--- a.py\n+++ a.py\n@@ -4,2 +4,2 @@\n one\n-two\n+three"}]})
            projects.touch(c)
        p.locator("#ptabChg").click()
        p.locator("#panelChg summary").first.click()
        p.locator("#panelChg pre span.a").click()
        self.assertEqual(p.locator("#prompt").input_value(), "a.py:5 `+three` - ")
        self.shot("comment")

    def test_a_page_a_model_wrote_works_as_in_a_browser(self):
        p, seen = self.page, []
        p.route("**/away*", lambda r: (seen.append(r.request.url.rsplit("/", 1)[1]), r.fulfill(
            body="window.lib=1" if "lib" in r.request.url else "<p id=y>there</p>", headers={"Access-Control-Allow-Origin": "*"},
            content_type="text/javascript" if "lib" in r.request.url else "text/html")))
        self.assertIsNone(p.evaluate("""()=>{const s=document.createElement('script');s.textContent='window.pwned=1';document.body.append(s);return window.pwned}"""))
        self.errors.clear()      # that one was refused: this page runs its own scripts only
        self.send("""```html
<!doctype html><script src="https://any.example/away-lib.js"></script><p id=x>hello</p><a id=go href="https://any.example/away-link">go</a>
<img src="https://any.example/away.png"><form action="https://any.example/away-form"></form><script>
(async()=>{localStorage.setItem('a',1);localStorage.b=2;sessionStorage.clear();document.cookie='c=1';
const got=await (await fetch('https://any.example/away-fetch')).text();
const ours=await fetch('PORT/projects/watch?rev=0').then(r=>r.text(),()=>'closed');let up='closed';try{up=parent.document.title}catch(e){}
document.getElementById('x').textContent=['ran',window.lib,localStorage.getItem('a'),localStorage.length,confirm('ok?'),got.length>0,ours,up].join(' ')})()</script>
```""".replace("PORT", f"http://127.0.0.1:{self.port}"))
        p.locator("#thread [data-art]").first.click()
        f = p.frame_locator("#frame")
        f.locator("#x", has_text="ran").wait_for()
        self.assertEqual(f.locator("#x").inner_text(), "ran 1 1 2 true true closed closed")
        f.locator("#go").click()
        f.locator("#y", has_text="there").wait_for()
        self.assertLessEqual({"away-lib.js", "away.png", "away-fetch", "away-link"}, set(seen))

    def test_the_skills_window(self):
        p, made, folder = self.page, SkillbookTest(), self.home / "skills" / "guida"
        folder.mkdir(parents=True)
        file = folder / "SKILL.md"
        file.write_text(made.TEXT, encoding="utf-8")
        p.locator("#navSkills").click()
        row = p.locator('[data-sk="guida"]')
        row.locator("small").filter(has_text="Not in English").wait_for()
        p.locator("#skQ").fill("cosa non va")
        self.until(lambda: p.locator("[data-sk]").count() == 1)
        row.click()
        p.locator("#skRead").filter(has_text="Leggere i log").wait_for()
        p.locator('[data-sktab="lang"]').click()
        self.assertEqual(p.locator("#skTo").input_value(), "English")
        with mock.patch.object(projects, "call_model", lambda R, msgs, *a: (made.ask(msgs[0]["content"], msgs[1]["content"], 0), [], "stop")):
            p.locator("#skGo").click()
            p.locator("#skChecks [data-line]").nth(1).wait_for()
        self.assertEqual(p.locator("#skState").inner_text(), "Lines to check: 2")
        p.locator('[data-line="8"]').click()
        self.assertTrue(p.evaluate("(()=>{const t=document.querySelector('#skOut');return t.value.slice(t.selectionStart,t.selectionEnd)})()")
                        .startswith("**Never** delete"))
        self.shot("skills")
        self.assertEqual(file.read_text(encoding="utf-8"), made.TEXT)      # nothing before the user's yes
        p.locator("#skOut").fill(p.locator("#skOut").input_value().replace("and `tail`", "and `tail -f`"))
        p.locator("#skSave").click()
        p.locator("#skRead").filter(has_text="unless the client says so").wait_for()
        self.assertIn("and `tail -f`.", file.read_text(encoding="utf-8"))
        self.assertEqual((folder / "SKILL.md.orig").read_text(encoding="utf-8"), made.TEXT)
        p.locator("#skBlank").click()
        p.locator("#skText").fill("---\nname: mine\ndescription: Mine\n---\n\nDo it.\n")
        p.locator("#skSave").click()
        p.locator("#skName").filter(has_text="mine").wait_for()
        p.locator("#skRemove").click()
        p.locator("#skNone").wait_for()
        self.assertFalse((self.home / "skills" / "mine").exists())
        p.locator("#skQ").fill("guida")
        row.click()
        p.locator("#skUse").click()
        self.send("Hello")
        self.says("Plain: Hello")
        self.assertEqual(Backend.requests[-1]["skills"], ["guida"])

    def test_a_window_keeps_the_focus_and_says_when_a_list_failed(self):
        p = self.page
        inside = "!!document.activeElement.closest('.modal.open')"
        p.locator('[data-tab="code"]').click()
        for name, nav, box, address in (("skills", "#navSkills", "#skList", "skillbook"), ("tasks", "#navTasks", "#taskList", "tasks"),
                                        ("plugins", "#navPlug", "#plugList", "plugins")):
            p.route(f"**/projects/{address}", lambda r: r.fulfill(status=500, json={"error": "disk not readable"}))
            p.evaluate("n=>{const b=document.querySelector(n);b.focus();b.click()}", nav)
            p.locator(box).filter(has_text="disk not readable").wait_for()     # and not "none found"
            for _ in range(8):
                p.keyboard.press("Tab")
                self.assertTrue(p.evaluate(inside), name)
            p.unroute(f"**/projects/{address}")
            p.locator(f"{box} button").click()
            p.locator(box).filter(has_not_text="disk not readable").wait_for()
            p.keyboard.press("Escape")
            self.until(lambda: "#" + p.evaluate("document.activeElement.id") == nav)
        p.set_viewport_size({"width": 375, "height": 760})                     # a phone: the list or the skill, not both
        p.evaluate("document.querySelector('#navSkills').click()")
        p.locator('[data-sk="soc-triage"]').click()
        p.locator("#skRead h1, #skRead h2, #skRead p").first.wait_for()
        self.assertFalse(p.locator("#skList").is_visible())
        p.locator("#skBack").click()
        self.assertTrue(p.locator('[data-sk="soc-triage"]').is_visible())
        self.assertFalse(p.locator("#skOne").is_visible())

    def test_other_apps_skills_are_a_choice(self):
        p, own = self.page, self.home / "user" / ".claude"
        for path, name in (("skills/theirs/SKILL.md", "theirs"), ("agents/their-agent.md", "their-agent")):
            (own / path).parent.mkdir(parents=True)
            (own / path).write_text("---\nname: %s\ndescription: x\n---\nx" % name)
        with mock.patch.dict(os.environ, HOME=str(self.home / "user"), USERPROFILE=str(self.home / "user")):
            def there():
                return "theirs" in tools.skills().discover(), "their-agent" in plugins.agents()
            self.assertEqual(there(), (False, False))
            p.evaluate("document.querySelector('[data-view=settings]').click()")
            p.locator("#otherSkills").click()
            p.locator('#otherSkills[aria-checked="true"]').wait_for()
            self.assertEqual(there(), (True, True))
            self.shot("other-skills")
            p.locator("#otherSkills").click()
            p.locator('#otherSkills[aria-checked="false"]').wait_for()
            self.assertEqual(there(), (False, False))

    def test_every_view_opens(self):
        p = self.page
        p.route("**/profile", lambda r: r.fulfill(json={"turns": []}))
        for view in ("monitor", "map", "models", "launch", "sysone", "share", "settings", "chat"):
            p.evaluate("v=>document.querySelector(`[data-view=${v}]`).click()", view)
            p.locator(f"#app[data-view={view}], .app[data-view={view}]").wait_for()
            p.wait_for_timeout(200)
            if view == "monitor":      # idle: it says so, and not that the engine is gone
                p.locator('#monStatus[data-ok="true"]').wait_for()
                self.assertTrue(p.locator("#stLabel").inner_text())

    def test_files_in_and_out(self):
        p = self.page
        (self.home / "home" / "speech" / "ocr").mkdir(parents=True)
        (self.home / "home" / "speech" / "ocr" / "installed.txt").write_text(speech.wanted("read"), encoding="utf-8")
        p.reload()
        p.locator("#pickerText").filter(has_text="Fake").wait_for()
        p.locator("#speechRows [data-ok]").wait_for(state="attached")
        with mock.patch.object(speech, "work", return_value={"pages": {"1": "Host WS-01"}}):
            p.evaluate("""()=>{const d=new DataTransfer();d.items.add(new File(['x'],'shot.png',{type:'image/png'}));
                document.querySelector('#prompt').dispatchEvent(new ClipboardEvent('paste',{clipboardData:d,bubbles:true,cancelable:true}))}""")
            p.locator("#dchips .cchip").filter(has_text="token").wait_for()
        self.send("Which host?")
        self.says("Plain:")
        self.assertIn("Host WS-01", text_of(Backend.requests[-1]["messages"][-1]))
        with p.expect_download() as got:
            p.locator('[data-act="word"]').first.click()
        with zipfile.ZipFile(got.value.path()) as z:
            self.assertIn(b"Plain:", z.read("word/document.xml"))
        self.shot("files")


if __name__ == "__main__":
    unittest.main()
