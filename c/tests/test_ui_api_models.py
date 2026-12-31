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


STREAM = [
    {"type": "message_start", "message": {"usage": {"input_tokens": 5, "cache_read_input_tokens": 7}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hm"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "x"}},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hello"}},
    {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "ls", "input": {}}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": "{\"p\":"}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": "1}"}},
    {"type": "content_block_stop", "index": 2},
    {"type": "content_block_start", "index": 3, "content_block": {"type": "tool_use", "id": "toolu_2", "name": "pwd", "input": {}}},
    {"type": "content_block_stop", "index": 3},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 9}},
    {"type": "message_stop"}]


class Messages(BaseHTTPRequestHandler):
    """Anthropic's Messages API, as far as apimodels.py uses it"""
    answer = STREAM

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, dict(self.headers), body))
        if "temperature" in body or self.headers.get("x-api-key") != "sk-ant" or not self.headers.get("anthropic-version"):
            return self.out(400, json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": "bad request"}}).encode())
        if body["model"] == "old" and "thinking" in body:
            return self.out(400, json.dumps({"type": "error", "error": {"message": "adaptive thinking is not supported on this model"}}).encode())
        self.out(200, b"".join(b"event: %s\ndata: %s\n\n" % (e["type"].encode(), json.dumps(e).encode()) for e in self.answer))

    def out(self, code, data):
        self.send_response(code)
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

    def claude(self, model="claude-opus-5-6", answer=STREAM):
        """a page server in front of a Messages API with one model: the chat API's frames of its answer"""
        Messages.answer = answer
        service = self.serve(Messages)
        apimodels.add({"name": "Claude", "kind": "anthropic", "base": "http://127.0.0.1:%d/v1" % service.server_port,
                       "key": "sk-ant", "models": model})
        front = self.serve(Quiet)
        body = {"model": "api:claude/" + model, "stream": True, "temperature": .7, "reasoning_effort": "high", "enable_thinking": True,
                "messages": [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "hi"}],
                "tools": [{"type": "function", "function": {"name": "ls", "parameters": {"type": "object"}}}]}
        with patch.object(Quiet, "port", front.server_port, create=True):
            for _ in range(2):      # as the page does: a refused effort is asked again without it
                try:
                    raw = urlopen(Request("http://127.0.0.1:%d/v1/chat/completions" % front.server_port, json.dumps(body).encode(),
                                          {"Content-Type": "application/json", "X-Colibri-UI": "1"}), timeout=5).read()
                    return [json.loads(f[5:]) for f in raw.decode().split("\n\n") if f.startswith("data: {")], raw
                except HTTPError as e:
                    error = json.load(e)["error"]
                    if body.pop(error.get("param"), None) is None:
                        raise AssertionError(error)

    def test_claude_is_asked_through_the_messages_api(self):
        frames, raw = self.claude()
        path, headers, sent = SEEN[0]
        self.assertEqual(path, "/v1/messages")
        self.assertEqual(headers.get("anthropic-beta"), "server-side-fallback-2026-07-01")
        self.assertEqual((sent["system"], sent["messages"]), ("Be brief.", [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]))
        self.assertEqual(sent["tools"], [{"name": "ls", "description": "", "input_schema": {"type": "object"}}])
        self.assertEqual((sent["thinking"], sent["output_config"], sent["fallbacks"]),
                         ({"type": "adaptive", "display": "summarized"}, {"effort": "high"}, "default"))
        deltas = [f["choices"][0]["delta"] for f in frames]
        self.assertEqual("".join(d.get("reasoning_content", "") for d in deltas), "hm")
        self.assertEqual("".join(d.get("content", "") for d in deltas), "Hello")
        calls = {}
        for d in deltas:
            for c in d.get("tool_calls") or []:
                x = calls.setdefault(c["index"], {"id": "", "name": "", "args": ""})
                x["id"], x["name"] = c.get("id") or x["id"], c["function"].get("name") or x["name"]
                x["args"] += c["function"].get("arguments") or ""
        self.assertEqual(calls, {0: {"id": "toolu_1", "name": "ls", "args": '{"p":1}'}, 1: {"id": "toolu_2", "name": "pwd", "args": "{}"}})
        self.assertEqual(frames[-1]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(frames[-1]["usage"], {"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21})
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))

    def test_an_older_claude_is_asked_again_without_the_effort(self):
        frames, _ = self.claude("old")
        self.assertIn("thinking", SEEN[0][2])
        self.assertNotIn("thinking", SEEN[1][2])
        self.assertNotIn("fallbacks", SEEN[1][2])
        self.assertEqual(frames[-1]["choices"][0]["finish_reason"], "tool_calls")

    def test_a_request_claude_declines_is_an_error(self):
        frames, _ = self.claude(answer=[{"type": "message_start", "message": {}}, {"type": "message_delta", "delta": {
            "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "cyber"}}}, {"type": "message_stop"}])
        self.assertEqual(frames, [{"error": {"message": "Claude declined this request (cyber)."}}])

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

    def test_a_project_on_claude(self):
        SEEN.clear()
        Messages.answer = [{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "from Claude"}},
                           {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}}, {"type": "message_stop"}]
        service = ThreadingHTTPServer(("127.0.0.1", 0), Messages)
        threading.Thread(target=service.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        self.assertEqual(self.call("/projects/provider_add", {"name": "Claude", "kind": "anthropic", "key": "sk-ant", "models": "old",
                                                              "base": "http://127.0.0.1:%d/v1" % service.server_port})[0], 200)
        pid = self.call("/projects/create", {"title": "T", "model": "api:claude/old"})[1]["id"]
        self.call("/projects/send", {"id": pid, "message": {"content": "hello"}})
        self.until(lambda: pid not in projects.RUNS)
        self.assertEqual(projects.CONVS[pid]["messages"][-1]["content"], "from Claude")
        self.assertEqual(len(SEEN), 2)      # the effort this model refuses, then without it
        self.assertEqual(SEEN[1][2]["messages"][-1], {"role": "user", "content": [{"type": "text", "text": "hello"}]})
        self.assertTrue(SEEN[1][2]["tools"])
        self.assertEqual(Backend.requests, [])


if __name__ == "__main__":
    unittest.main()
