"""Offline protocol tests for scripts/mcp_call.py against a local fake server."""
import importlib.util
import json
import os
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mcp_call", ROOT / "scripts/mcp_call.py")
mcp_call = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp_call)


class FakeServer(BaseHTTPRequestHandler):
    mode = "json"
    seen = []
    redirect_to = ""

    def log_message(self, *args):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeServer.seen.append((message.get("method"), {k.lower(): v for k, v in self.headers.items()}))
        if message.get("method") == "initialize":
            return self._reply(message, {"protocolVersion": "2025-03-26", "capabilities": {}}, session="s-1")
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
            return None
        if self.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", FakeServer.redirect_to)
            self.end_headers()
            return None
        if self.mode == "http400":
            self.send_response(400)
            self.end_headers()
            return None
        if self.mode == "tool_error":
            return self._reply(message, {"isError": True, "content": [{"type": "text", "text": "bad"}]})
        text = "x" * 50000  # large results must arrive whole
        return self._reply(message, {"content": [{"type": "text", "text": text}]})

    def _reply(self, message, result, session=None):
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
        self.send_response(200)
        if session:
            self.send_header("Mcp-Session-Id", session)
        if self.mode == "sse":
            note = json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}})
            # A multiline JSON message arrives as several data: lines in one event.
            lines = "\n".join("data: " + line for line in json.dumps(json.loads(body), indent=1).split("\n"))
            payload = f"data: {note}\n\nevent: message\n{lines}\n\n"
            self.send_header("Content-Type", "text/event-stream")
        else:
            payload = body
            self.send_header("Content-Type", "application/json")
        data = payload.encode()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        return None


class Recorder(BaseHTTPRequestHandler):
    """A second origin: any request reaching it is a leak."""
    seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Recorder.seen.append((self.command, self.path, dict(self.headers)))
        self.send_response(200)
        self.end_headers()

    do_POST = do_GET


class McpCallTests(unittest.TestCase):
    def setUp(self):
        FakeServer.seen = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, mode):
        FakeServer.mode = mode
        return mcp_call.lookup(self.url, "search", {"query": "q"})

    def test_lifecycle_headers_and_complete_json(self):
        result = self.call("json")
        self.assertEqual(len(result["content"][0]["text"]), 50000)
        methods = [method for method, _ in FakeServer.seen]
        self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/call"])
        for _, headers in FakeServer.seen[1:]:
            self.assertEqual(headers["mcp-session-id"], "s-1")
            self.assertEqual(headers["mcp-protocol-version"], "2025-03-26")
        self.assertNotIn("mcp-session-id", FakeServer.seen[0][1])

    def test_sse_skips_notifications_and_matches_id(self):
        self.assertEqual(len(self.call("sse")["content"][0]["text"]), 50000)

    def test_errors_are_reported_not_returned(self):
        for mode in ("http400", "tool_error"):
            with self.subTest(mode=mode), self.assertRaises(mcp_call.McpError):
                self.call(mode)

    def test_api_key_goes_only_to_its_https_host(self):
        google = "https://developerknowledge.googleapis.com/mcp"
        with mock.patch.dict(os.environ, {"GOOGLE_DEVELOPER_KNOWLEDGE_API_KEY": "k-1"}):
            self.assertEqual(mcp_call._auth_headers(google), {"X-Goog-Api-Key": "k-1"})
            for url in ("http://developerknowledge.googleapis.com/mcp",
                        "https://developerknowledge.googleapis.com.example.net/mcp",
                        "https://developerknowledge.googleapis.com:8443/mcp",
                        "https://user:pw@developerknowledge.googleapis.com/mcp",
                        "https://developerknowledge.googleapis.com:bad/mcp",
                        "https://knowledge-mcp.global.api.aws", self.url):
                self.assertEqual(mcp_call._auth_headers(url), {}, url)
            self.call("json")
        for _, headers in FakeServer.seen:
            self.assertNotIn("x-goog-api-key", headers)
        with mock.patch.dict(os.environ, {"GOOGLE_DEVELOPER_KNOWLEDGE_API_KEY": ""}):
            self.assertEqual(mcp_call._auth_headers(google), {})

    def test_api_key_is_sent_on_every_request(self):
        with mock.patch.object(mcp_call, "_auth_headers", return_value={"X-Goog-Api-Key": "k-1"}):
            self.call("json")
        self.assertEqual([headers.get("x-goog-api-key") for _, headers in FakeServer.seen], ["k-1"] * 3)

    def test_redirects_are_refused_and_carry_nothing(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        Recorder.seen = []
        FakeServer.redirect_to = f"http://127.0.0.1:{other.server_port}/steal"
        try:
            with mock.patch.object(mcp_call, "_auth_headers", return_value={"X-Goog-Api-Key": "k-1"}):
                with self.assertRaisesRegex(mcp_call.McpError, "HTTP 302 \\(redirects are not followed\\)"):
                    self.call("redirect")
        finally:
            other.shutdown()
            other.server_close()
        self.assertEqual(Recorder.seen, [])
        self.assertEqual([method for method, _ in FakeServer.seen],
                         ["initialize", "notifications/initialized", "tools/call"])

    def test_cli_rejects_non_object_arguments(self):
        self.assertEqual(mcp_call.main(["mcp_call.py", self.url, "search", "[1]"]), 2)


if __name__ == "__main__":
    unittest.main()
