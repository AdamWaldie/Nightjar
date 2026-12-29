"""ui/index.html: projects, a coordinator and the worker threads it starts with tools.

The coordinator's threads run at once (as many requests as the server has KV slots), their last
messages come back to it as one message, and a conversation goes on while another one is open.

The translation check always runs. The browser tests need Playwright and Chromium; run from c/:
  COLI_TEST_BROWSER=1 python3 -m unittest discover -s tests -p test_ui_projects.py
"""
import json
import os
import re
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PAGE = Path(__file__).resolve().parents[2] / "ui" / "index.html"


class SourceTest(unittest.TestCase):
    def test_the_words_of_the_projects_are_in_every_language(self):
        page = PAGE.read_text(encoding="utf-8")
        start = page.index("/* the words of the projects and the skills")
        rows = [json.loads(r) for r in re.findall(r'^  (\[".*?"\]),?(?:\]\).*)?$', page[start:page.index("let LANG=", start)], re.M)]
        words = {r[0] for r in rows}
        self.assertTrue(all(len(r) == 9 and all(r) for r in rows))
        for name in ("STATEW", "STEPW"):
            table = re.search(rf"const {name}=\{{(.*?)\}};", page)[1]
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
        if system.startswith("You are worker thread"):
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


@unittest.skipUnless(os.environ.get("COLI_TEST_BROWSER") == "1", "optional browser test")
class ProjectTest(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        Backend.reset()
        sys.path.insert(0, str(PAGE.parent))
        try:
            from server import Handler
        finally:
            sys.path.pop(0)
        backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        backend.daemon_threads = True
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        self.addCleanup(backend.server_close)
        self.addCleanup(backend.shutdown)
        self.addCleanup(Backend.gate.set)

        class PageHandler(Handler):
            pass
        PageHandler.backend = urlparse(f"http://127.0.0.1:{backend.server_port}")
        server = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
        server.block_on_close = False
        PageHandler.port = server.server_port
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch()
        self.addCleanup(browser.close)
        self.page = p = browser.new_page(viewport={"width": 1440, "height": 900})
        p.set_default_timeout(10000)
        self.errors = []
        p.on("pageerror", lambda e: self.errors.append(str(e)))
        p.on("dialog", lambda d: d.accept())
        p.goto(f"http://127.0.0.1:{server.server_port}/?lang=en")
        p.locator("#pickerText").filter(has_text="Fake").wait_for()
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    def send(self, text):
        self.page.locator("#prompt").fill(text)
        self.page.locator("#prompt").press("Enter")

    def project(self):
        p = self.page
        p.locator("#newProj").click()
        p.locator("#projName").fill("Book")
        p.locator("#projInstr").fill("Write in plain words.")
        p.locator("#projSave").click()
        p.locator("#projbar .projchip").filter(has_text="Coordinator").wait_for()

    def started(self):
        self.project()
        self.send("Plan the book")
        self.page.locator(".md").filter(has_text="Three threads started.").wait_for()
        self.page.locator("#send:not(.stop)").wait_for()

    def until(self, check):
        end = time.time() + 10
        while not check():
            self.assertLess(time.time(), end, "timed out")
            self.page.wait_for_timeout(50)

    def test_threads_report_to_the_coordinator(self):
        p = self.page
        self.started()
        self.assertEqual(p.locator(".navthread").count(), 3)
        self.until(lambda: len(Backend.requests) == 4)
        p.locator('#projbar .tdot[data-s="queued"]').wait_for()   # two slots: the third thread waits
        p.locator(".navthread").filter(has_text="Part one").click()
        p.locator(".md").filter(has_text="Working").wait_for()    # drawn live after a switch
        self.assertEqual(p.locator("#topTitle").inner_text(), "Book › Part one")
        shot = os.environ.get("COLI_TEST_SHOTS")
        if shot:
            p.locator("#projbar .projchip").first.click()
            p.screenshot(path=os.path.join(shot, "project.png"))
        Backend.gate.set()
        p.locator("#projbar .projchip").first.click()
        p.locator(".md").filter(has_text="Everything is finished.").wait_for()
        self.assertEqual(Backend.most, 2)
        self.assertEqual(p.locator(".msg-report [data-open]").count(), 3)
        first, final = Backend.requests[0], Backend.requests[-1]
        second = next(r for r in Backend.requests if r["messages"][-1]["role"] == "tool")
        self.assertIn("coordinator", text_of(first["messages"][0]))
        self.assertIn("Write in plain words.", text_of(first["messages"][0]))
        self.assertEqual({t["function"]["name"] for t in first["tools"]} & {"start_thread", "read_thread"}, {"start_thread", "read_thread"})
        self.assertIn("Started t1", text_of(second["messages"][-3]))
        workers = [r for r in Backend.requests if text_of(r["messages"][0]).startswith("You are worker")]
        self.assertEqual(sorted(text_of(r["messages"][-1]) for r in workers), ["write part one", "write part three", "write part two"])
        self.assertTrue(all("start_thread" not in json.dumps(r.get("tools", [])) and "cache_slot" not in r
                            and "Write in plain words." in text_of(r["messages"][0]) for r in workers))
        # what the coordinator reads: its own calls, their results, its answer, then the three reports
        self.assertEqual([m["role"] for m in final["messages"]], ["system", "user", "assistant", "tool", "tool", "tool", "assistant", "user"])
        self.assertEqual(text_of(final["messages"][-2]), "Three threads started.")
        self.assertIn("Working on: write part two", text_of(final["messages"][-1]))
        p.wait_for_timeout(200)
        self.assertEqual(len(Backend.requests), 6)
        p.reload()
        p.locator(".md").filter(has_text="Everything is finished.").wait_for()
        self.assertEqual(p.locator('.navthread .tdot[data-s="done"]').count(), 3)

    def test_messages_wait_and_a_stopped_thread_does_not_wake_the_coordinator(self):
        p = self.page
        self.started()
        p.locator(".navthread").filter(has_text="Part one").click()
        self.send("and shorter")
        p.locator(".projq").wait_for()
        for part in ("two", "three"):
            p.locator(".navthread").filter(has_text=f"Part {part}").click()
            p.locator("#send.stop").click()
            p.locator("#send:not(.stop)").wait_for()
        p.locator("#projbar .projchip").first.click()
        Backend.gate.set()
        p.locator(".md").filter(has_text="Everything is finished.").wait_for()   # t1 finished, so it wakes
        self.assertIn("and shorter", [text_of(r["messages"][-1]) for r in Backend.requests])
        report = text_of(Backend.requests[-1]["messages"][-1])
        self.assertIn('"Part two" stopped by the user', report)
        self.assertIn("Working on: and shorter", report)

    def test_only_stopped_threads_wait_for_the_user(self):
        p = self.page
        self.started()
        for part in ("one", "two", "three"):
            p.locator(".navthread").filter(has_text=f"Part {part}").click()
            p.locator("#send.stop").click()
            p.locator("#send:not(.stop)").wait_for()
        p.locator("#projbar .projchip").first.click()
        p.locator("#projGo").wait_for()
        self.assertFalse(any("[Thread" in text_of(r["messages"][-1]) for r in Backend.requests))
        p.locator("#projGo").click()
        p.locator(".md").filter(has_text="Everything is finished.").wait_for()

    def test_a_chat_beside_a_project_and_deleting_it_while_it_works(self):
        p = self.page
        self.started()
        p.locator("#newChat").click()
        self.assertTrue(p.locator("#projbar").is_hidden())
        self.send("Hello")
        p.locator(".md").filter(has_text="Plain: Hello").wait_for()
        self.assertNotIn("start_thread", json.dumps(Backend.requests[-1]))
        p.locator(".navproj").hover()
        p.locator(".navproj .convdel").click()
        self.until(lambda: p.locator(".navproj, .navthread").count() == 0)
        self.assertEqual(len(p.evaluate("JSON.parse(localStorage['colibri.local.convs'])")), 1)
        Backend.gate.set()
        self.started()   # the deleted threads gave their slots back
        p.locator(".md").filter(has_text="Everything is finished.").wait_for()

    def test_a_skill_by_its_name(self):
        p = self.page

        def offered():   # the list comes just after the model's name
            p.locator("#prompt").fill("/hou")
            return p.locator("#slashPop.open").count()
        self.until(offered)
        p.locator("#prompt").press("Enter")
        p.locator("#skchips .cchip").filter(has_text="house-style").wait_for()
        self.send("Hello")
        p.locator(".md").filter(has_text="Plain: Hello").wait_for()
        self.assertEqual(Backend.requests[-1]["skills"], ["house-style"])


if __name__ == "__main__":
    unittest.main()
