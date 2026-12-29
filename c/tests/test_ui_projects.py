"""ui/projects.py and ui/tools.py: a coordinator and its worker threads, run by the page's server, with files,
commands and the user's yes; the login (COLI_UI_PASSWORD) and the name (ui/brand.py); and the page on top.

The browser tests need Playwright and Chromium; run from c/:
  COLI_TEST_BROWSER=1 python3 -m unittest discover -s tests -p test_ui_projects.py
"""
import base64
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse

PAGE = Path(__file__).resolve().parents[2] / "ui" / "index.html"
sys.path.insert(0, str(PAGE.parent))
try:
    import brand
    import plugins
    import projects
    import speech
    import tools
    from server import Handler
finally:
    sys.path.remove(str(PAGE.parent))


class SourceTest(unittest.TestCase):
    def test_the_words_of_the_projects_are_in_every_language(self):
        page = PAGE.read_text(encoding="utf-8")
        start = page.index("/* the words of the projects and the skills")
        rows = [json.loads(r) for r in re.findall(r'^  (\[".*?"\]),?(?:\]\).*)?$', page[start:page.index("let LANG=", start)], re.M)]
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
            return self.send_json({"data": [{"name": "house-style", "description": "How we write", "source": "user"}]})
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
        if system.startswith("You are worker thread") and text_of(last).startswith("tool "):
            _, name, args = text_of(last).split(" ", 2)
            self.chunk({"tool_calls": [{"index": 0, "id": "w", "type": "function", "function": {"name": name, "arguments": args}}]})
            return self.chunk({}, "tool_calls")
        elif system.startswith("You are worker thread") and last["role"] == "tool":
            self.chunk({"content": "It said: " + text_of(last)})
        elif system.startswith("You are worker thread"):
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
        self.until(lambda: not projects.RUNS and len([r for m in p["messages"] for r in m.get("reports", [])]) == 3)
        self.assertEqual((Backend.most, projects.unread(p)), (2, []))      # each was posted here, and answered
        final = Backend.requests[-1]["messages"]
        self.assertEqual([m["role"] for m in final[:7]], ["system", "user", "assistant", "tool", "tool", "tool", "assistant"])
        self.assertTrue(all(a["role"] != b["role"] for a, b in zip(final[6:], final[7:])))
        said = "".join(text_of(m) for m in final[7:] if m["role"] == "user")     # the stand-in repeats what it hears
        for n in ("one", "two", "three"):
            self.assertEqual(said.count("Working on: write part " + n), 1)
        workers = [r for r in Backend.requests if text_of(r["messages"][0]).startswith("You are worker")]
        self.assertTrue(all("start_thread" not in json.dumps(r.get("tools", [])) and "Write in plain words." in
                            text_of(r["messages"][0]) for r in workers))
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

    def test_a_skill_is_saved_after_a_yes(self):
        call = json.dumps({"name": "log-notes", "description": "Notes: on logs", "instructions": "# Notes\nBe brief."})
        t = self.worker("tool save_skill " + call, mode="all")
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

    def test_a_coordinator_only_reads(self):
        for name in ("write_file", "edit_file", "run_command"):
            with self.assertRaisesRegex(ValueError, "no tool"):
                tools.prepare(name, {}, "/tmp", False, False)

    def test_windows_line_ends_are_kept(self):
        with tempfile.TemporaryDirectory() as a:
            Path(a, "f").write_bytes(b"one\r\ntwo\r\n")
            tools.prepare("edit_file", {"path": "f", "old_text": "one\ntwo", "new_text": "1\n2"}, a, False, True).go(None)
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
        for _ in range(10):
            self.call("/login", {"password": "wrong"})
        self.assertEqual(self.call("/login", {"password": self.password})[0], 429)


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
            self.assertEqual(d["text"], "[Pagina 1]\nTyped text, long enough\n\n[Pagina 2, letta da una scansione]\nHost WS-01")


class PluginTest(Served):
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
            "top/hooks/hooks.json": "{}", "top/.mcp.json": "{}"}))
        self.assertEqual((code, d), (200, {"id": "log-kit", "skills": ["logs", "triage"], "left": ["hooks", "MCP"]}))
        home = self.home / "home" / "plugins"
        self.assertEqual(sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file()),
                         ["log-kit/LICENSE", "log-kit/logs/SKILL.md", "log-kit/logs/ref/a.md", "log-kit/plugin.json", "log-kit/triage/SKILL.md"])
        self.assertIn("triage", tools.skills().discover())      # a thread and the / of a chat have them
        self.assertEqual(self.call("/projects/plugins")[1]["installed"][0]["about"], "For logs")
        self.assertEqual(self.call("/projects/plugin_remove", {"id": "../projects"})[0], 400)
        self.assertEqual(self.call("/projects/plugin_remove", {"id": "log-kit"})[0], 200)
        self.assertNotIn("triage", tools.skills().discover())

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


class OfficeTest(Served):
    def test_a_thread_writes_office_files(self):
        folder = self.home / "w"
        folder.mkdir()

        def call(name, **args):
            return tools.prepare(name, args, str(folder), False, True).go(None)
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
        p.on("dialog", lambda d: d.accept())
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
        p.locator("#setLang").select_option("de")
        self.assertEqual(p.locator("#setAnswer option").first.inner_text(), "Wie die Seite")
        p.locator("#setAnswer").scroll_into_view_if_needed()
        self.shot("language")
        p.locator(".navsession").first.click()
        ask("Hello again")
        self.assertIn("The user's language is German (de)", told())
        p.locator('[data-view="settings"]:visible').first.click()
        p.locator("#setLang").select_option("en")
        p.locator("#setAnswer").select_option("cy")
        self.project()
        ask("Hello")
        self.assertIn("The user's language is Welsh (cy)", told())
        self.assertTrue(text_of(Backend.requests[-1]["messages"][-1]).endswith("(Answer in Welsh.)"))
        self.assertEqual(p.locator("#thread .msg-user, #thread .bubble").first.inner_text().strip(), "Hello")   # not shown
        self.assertIn("You are the coordinator", told())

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
        rows.filter(has_text="Part one").click()                                # beside its coordinator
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
