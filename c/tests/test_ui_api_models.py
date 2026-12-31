"""API models (ui/apimodels.py): a chat request that names one goes to its service with the key kept here, without
the fields only the engine reads; a caller on another machine cannot spend the key."""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

UI = Path(__file__).resolve().parents[2] / "ui"
sys.path.insert(0, str(UI))
import apimodels  # noqa: E402
import projects  # noqa: E402
from test_ui_projects import Backend, Served  # noqa: E402

spec = importlib.util.spec_from_file_location("ui_api_models_server", UI / "server.py")
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)

SEEN = []


class Service(BaseHTTPRequestHandler):
    def do_GET(self):
        self.reply({"data": [{"id": "big-1"}, {"id": "org/small"}]})

    def do_POST(self):
        SEEN.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        if SEEN[-1][2].get("stream"):
            data = b'data: {"choices":[{"delta":{"content":"from afar"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        self.reply({"choices": [{"message": {"content": "hi"}}]})

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Quiet(ui.Handler):
    def log_message(self, *a):
        pass


class ApiModelsTest(unittest.TestCase):
    def serve(self, handler):
        s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return s

    def setUp(self):
        SEEN.clear()
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        p = patch.object(apimodels, "_file", lambda: os.path.join(home.name, "providers.json"))
        p.start()
        self.addCleanup(p.stop)
        self.service = self.serve(Service)
        self.base = "http://127.0.0.1:%d/v1" % self.service.server_port

    def test_add_lists_models_and_hides_the_key(self):
        self.assertEqual(apimodels.add({"name": "My GPU", "base": self.base, "key": "sk-secret"}), {"id": "my-gpu", "models": 2})
        self.assertNotIn("sk-secret", json.dumps(apimodels.listing()))
        self.assertTrue(apimodels.known("api:my-gpu/org/small"))
        self.assertFalse(apimodels.known("api:my-gpu/other"))
        self.assertEqual(os.stat(apimodels._file()).st_mode & 0o077, 0)

    def test_address_must_be_https_or_private(self):
        for bad in ("http://example.com/v1", "ftp://10.0.0.1", ""):
            with self.assertRaises(ValueError):
                apimodels.safe_base(bad)
        self.assertEqual(apimodels.safe_base("http://10.0.0.5:8000/v1/"), "http://10.0.0.5:8000/v1")

    def ask(self, port, host="127.0.0.1"):
        body = {"model": "api:gpu/big-1", "messages": [], "enable_thinking": True, "cache_slot": 0, "temperature": .5}
        return urlopen(Request("http://%s:%d/v1/chat/completions" % (host, port), json.dumps(body).encode(),
                               {"Content-Type": "application/json", "X-Colibri-UI": "1", "Authorization": "Bearer page"}), timeout=5)

    def test_proxy_sends_to_the_service(self):
        apimodels.add({"name": "gpu", "base": self.base, "key": "sk-secret", "models": "big-1"})
        Quiet.backend = urlparse("http://127.0.0.1:9")      # the engine is off: an API model does not need it
        front = self.serve(Quiet)
        with patch.object(Quiet, "port", front.server_port, create=True):
            self.assertEqual(json.load(self.ask(front.server_port))["choices"][0]["message"]["content"], "hi")
        path, auth, body = SEEN[0]
        self.assertEqual((path, auth), ("/v1/chat/completions", "Bearer sk-secret"))
        self.assertEqual(body, {"model": "big-1", "messages": [], "temperature": .5})

    def test_proxy_refuses_a_caller_that_is_not_this_machine(self):
        apimodels.add({"name": "gpu", "base": self.base, "key": "sk-secret", "models": "big-1"})
        front = self.serve(Quiet)
        with patch.object(Quiet, "port", front.server_port, create=True), patch.object(Quiet, "_peer_local", lambda self: False):
            with self.assertRaises(HTTPError) as e:
                self.ask(front.server_port)
        self.assertEqual(e.exception.code, 403)
        self.assertEqual(SEEN, [])


class ProjectOnApiModelTest(Served):
    def test_a_thread_is_answered_by_the_service_and_the_engine_is_left_alone(self):
        SEEN.clear()
        service = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        threading.Thread(target=service.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        code, d = self.call("/projects/provider_add", {"name": "gpu", "base": "http://127.0.0.1:%d/v1" % service.server_port,
                                                       "key": "sk-secret", "models": "big-1"})
        self.assertEqual((code, d), (200, {"id": "gpu", "models": 1}))
        self.assertEqual(self.call("/projects/create", {"title": "T", "model": "api:gpu/nope"})[0], 400)
        pid = self.call("/projects/create", {"title": "T", "model": "api:gpu/big-1"})[1]["id"]
        self.assertEqual(self.call("/projects/send", {"id": pid, "message": {"content": "hello"}})[0], 200)
        self.until(lambda: pid not in projects.RUNS)
        self.assertEqual(projects.CONVS[pid]["messages"][-1]["content"], "from afar")
        self.assertEqual((SEEN[0][1], SEEN[0][2]["model"]), ("Bearer sk-secret", "big-1"))
        self.assertNotIn("enable_thinking", SEEN[0][2])
        self.assertEqual(Backend.requests, [])


if __name__ == "__main__":
    unittest.main()
