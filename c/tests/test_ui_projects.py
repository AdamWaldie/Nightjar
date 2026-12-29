"""ui/projects.py and ui/tools.py: a coordinator and its worker threads, run by the page's server, with files,
commands and the user's yes; the login (COLI_UI_PASSWORD) and the name (ui/brand.py); and the page on top.

The browser tests need Playwright and Chromium; run from c/:
  COLI_TEST_BROWSER=1 python3 -m unittest discover -s tests -p test_ui_projects.py
"""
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse

PAGE = Path(__file__).resolve().parents[2] / "ui" / "index.html"
sys.path.insert(0, str(PAGE.parent))
try:
    import brand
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
        cls.requests, cls.now, cls.most, cls.gate = [], 0, 0, threading.Event()

    def log_message(self, *a):
        pass

    def send_json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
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
        self.until(lambda: Backend.now == 2)          # two slots: the third thread waits
        with projects.COND:
            threads = projects.threads_of(projects.CONVS[pid])
            self.assertEqual(sorted(t["state"] for t in threads), ["queued", "run", "run"])
        rev = self.call("/projects/watch?rev=0")[1]["rev"]
        Backend.gate.set()
        self.until(lambda: any("[Thread t1" in text_of(r["messages"][-1]) for r in Backend.requests))
        self.rest(pid)
        self.assertEqual(Backend.most, 2)
        final = Backend.requests[-1]["messages"]
        self.assertEqual([m["role"] for m in final], ["system", "user", "assistant", "tool", "tool", "tool", "assistant", "user"])
        self.assertIn("Working on: write part two", text_of(final[-1]))
        workers = [r for r in Backend.requests if text_of(r["messages"][0]).startswith("You are worker")]
        self.assertTrue(all("start_thread" not in json.dumps(r.get("tools", [])) and "Write in plain words." in
                            text_of(r["messages"][0]) for r in workers))
        d = self.call(f"/projects/watch?rev={rev}&conv={pid}:0")[1]
        self.assertEqual(d["convs"][pid]["messages"][-1][1]["content"], "Everything is finished.")
        self.assertNotIn("trace", d["convs"][pid]["messages"][1][1])
        self.assertEqual(self.call(f"/projects/watch?rev={rev}&conv={pid}:{d['rev'] - 1}")[1]["convs"][pid]["n"], 4)
        # it is all on the disk, for this user only, and a restart reads it back
        file = self.home / "home" / "projects" / (pid + ".json")
        if os.name != "nt":
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        projects.CONVS.clear()
        projects.start(str(file.parent), projects.CFG["gateway"])
        self.assertEqual(projects.last_answer(projects.CONVS[pid]), "Everything is finished.")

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

    def test_each_conversation_gets_its_model(self):
        """the runs on the model in use go first, then the engine changes model once"""
        class Models:
            now, switched = "A", []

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
            self.assertEqual(Models.switched, ["B", "A"])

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
        p.locator("#newProj").click()
        p.locator("#projName").fill("Book")
        p.locator("#projInstr").fill("Write in plain words.")
        p.locator("#projFolder").fill(folder)
        p.locator("#projSoc").check()
        self.shot("dialog")
        p.locator("#projSave").click()
        p.locator("#projbar .projchip").filter(has_text="Coordinator").wait_for()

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
        p.locator('[data-view="settings"]').first.click()
        p.locator("#setLang").select_option("de")
        self.assertEqual(p.locator("#setAnswer option").first.inner_text(), "Wie die Seite")
        p.locator("#setAnswer").scroll_into_view_if_needed()
        self.shot("language")
        p.locator('[data-view="chat"]').first.click()
        ask("Hello again")
        self.assertIn("The user's language is German (de)", told())
        p.locator('[data-view="settings"]').first.click()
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
        self.assertEqual(p.locator(".navthread").count(), 3)
        p.locator('#projbar .tdot[data-s="queued"]').wait_for()
        p.locator("#projbar .projchip").filter(has_text="Part one").click()     # beside its coordinator
        self.says("Working", "#sideThread")
        self.says("Three threads started.")
        self.shot("side")
        address = p.url
        p.goto("about:blank")
        Backend.gate.set()
        self.until(lambda: any("[Thread t1" in text_of(r["messages"][-1]) for r in Backend.requests) and not projects.RUNS)
        p.goto(address)
        self.says("Everything is finished.")                                    # the project that was open
        self.assertEqual(p.locator(".msg-report [data-open]").count(), 3)
        p.locator(".navthread").filter(has_text="Part two").click()
        self.says("Working on: write part two")
        self.assertEqual(p.locator("#topTitle").inner_text(), "Book \u203a Part two")
        self.send("and shorter")
        self.says("Working on: and shorter")
        p.locator(".navthread").filter(has_text="Part two").hover()
        p.locator(".navthread").filter(has_text="Part two").locator("[data-arch]").click()
        p.locator(".navarch").wait_for()
        p.locator("#newChat").click()
        self.assertTrue(p.locator("#projbar").is_hidden())
        self.send("Hello")
        self.says("Plain: Hello")
        self.assertNotIn("start_thread", json.dumps(Backend.requests[-1]))
        p.locator(".navproj").hover()
        p.locator(".navproj [data-del]").click()
        p.locator(".navproj").wait_for(state="detached")
        self.assertEqual(len(p.evaluate("JSON.parse(localStorage['colibri.local.convs'])")), 1)

    def test_a_command_is_allowed_from_the_coordinator(self):
        p = self.page
        self.project(str(self.home / "work"))
        p.locator("#addThread").click()
        p.locator("#topTitle").filter(has_text="New thread").wait_for()
        self.send('tool run_command {"command": "echo one&& echo two"}')
        p.locator("#thread [data-answer=allow]").wait_for()
        self.assertIn("(1)", p.title())
        p.locator("#projbar .projchip").first.click()
        p.locator(".askcard").wait_for()
        self.shot("ask")
        p.locator(".askcard [data-answer=allow]").click()
        p.locator(".askcard").wait_for(state="detached")
        p.locator(".navthread").first.click()
        self.says("It said: Exit code 0")
        p.locator("#thread .wdet summary").click()
        self.assertIn("two", p.locator("#thread .wdet").inner_text())
        p.locator("#prompt").fill('tool write_file {"path": "a.txt", "content": "x"}')
        p.locator("#prompt").press("Enter")
        p.locator("#thread [data-ask] input").fill("not now")
        p.locator("#thread [data-answer=deny]").click()
        self.says("They said: not now")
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
        p.locator("#newChat").click()

        def offered():
            p.locator("#prompt").fill("/house")
            return p.locator("#slashPop.open").count()
        self.until(offered)
        p.locator("#prompt").press("Enter")
        self.send("Hello")
        self.says("Plain: Hello")
        self.assertEqual(Backend.requests[-1]["skills"], ["house-style"])


if __name__ == "__main__":
    unittest.main()
