"""Offline protocol tests for scripts/mcp_call.py against a local fake server."""
import importlib.util
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import sys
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
    redirect_at = None  # method that answers with a redirect
    redirect_code = 302
    redirect_to = ""

    def log_message(self, *args):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeServer.seen.append((message.get("method"), {k.lower(): v for k, v in self.headers.items()}))
        if message.get("method") == FakeServer.redirect_at:
            self.send_response(FakeServer.redirect_code)
            self.send_header("Location", FakeServer.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if message.get("method") == "initialize":
            return self._reply(message, {"protocolVersion": "2025-03-26", "capabilities": {}}, session="s-1")
        if "id" not in message:
            self.send_response(202)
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
        FakeServer.redirect_at = None
        FakeServer.redirect_code = 302
        FakeServer.redirect_to = ""
        FakeServer.mode = "json"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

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
            for url in (google, "https://DeveloperKnowledge.GoogleAPIs.com/mcp",
                        "https://developerknowledge.googleapis.com:443/mcp"):
                self.assertEqual(mcp_call._auth_headers(url), {"X-Goog-Api-Key": "k-1"}, url)
            for url in ("http://developerknowledge.googleapis.com/mcp",
                        "https://developerknowledge.googleapis.com.example.net/mcp",
                        "https://developerknowledge.googleapis.com:8443/mcp",
                        "https://developerknowledge.googleapis.com./mcp",
                        "https://knowledge-mcp.global.api.aws", "http://[::1]:8080/mcp", self.url):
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

    def test_unrelated_endpoints_do_not_read_the_key(self):
        with mock.patch.object(mcp_call.os, "environ", mock.Mock(get=mock.Mock(side_effect=AssertionError))):
            self.assertEqual(mcp_call._auth_headers("https://knowledge-mcp.global.api.aws"), {})

    def test_redirects_are_refused_at_every_step_and_reach_nothing(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        port = self.server.server_port
        targets = {
            "other origin": f"http://127.0.0.1:{other.server_port}/steal",
            "other host spelling": f"http://localhost:{other.server_port}/steal",
            "protocol-relative": f"//127.0.0.1:{other.server_port}/steal",
            "same origin": f"http://127.0.0.1:{port}/mcp/",
            "relative": "/mcp/",
            "malformed target": "http://[loc-marker]/steal?key=k-marker",
        }
        steps = ["initialize", "notifications/initialized", "tools/call"]
        try:
            for step in steps:
                for code in (301, 302, 303, 307, 308):
                    for kind, location in targets.items():
                        with self.subTest(step=step, code=code, kind=kind):
                            FakeServer.seen, Recorder.seen = [], []
                            FakeServer.redirect_at, FakeServer.redirect_code = step, code
                            FakeServer.redirect_to = location
                            with mock.patch.object(mcp_call, "_auth_headers",
                                                   return_value={"X-Goog-Api-Key": "k-marker"}):
                                with self.assertRaises(mcp_call.McpError) as caught:
                                    self.call("json")
                            message = str(caught.exception)
                            self.assertEqual(message, f"{step}: HTTP {code} (redirects are not followed)")
                            self.assertEqual(Recorder.seen, [])
                            # Nothing after the redirecting step, and no second request to the same origin.
                            self.assertEqual([m for m, _ in FakeServer.seen], steps[:steps.index(step) + 1])
        finally:
            other.shutdown()
            other.server_close()

    def test_cli_reports_a_redirect_without_location_or_session(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        Recorder.seen = []
        FakeServer.redirect_at = "tools/list"
        FakeServer.redirect_to = f"http://127.0.0.1:{other.server_port}/steal?token=loc-marker"
        try:
            run = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/mcp_call.py"), self.url, "--list"],
                                 capture_output=True, text=True, timeout=30)
        finally:
            other.shutdown()
            other.server_close()
        FakeServer.redirect_at = None
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, "")
        self.assertIn("HTTP 302 (redirects are not followed)", run.stderr)
        for marker in ("loc-marker", "steal", "s-1"):
            self.assertNotIn(marker, run.stderr)
        self.assertEqual(Recorder.seen, [])

    def test_invalid_endpoints_fail_before_credentials_or_transport(self):
        endpoints = (
            "https://user:pw-marker@developerknowledge.googleapis.com/mcp",
            "https://developerknowledge.googleapis.com:port-marker/mcp",
            "https://developerknowledge.googleapis.com:65536/mcp",
            "https://developerknowledge.googleapis.com:0/mcp",
            "https://developerknowledge.googleapis.com:/mcp",
            "https://[loc-marker]/mcp", "https://[127.0.0.1]/mcp",
            "https://[::1]suffix/mcp", "https:///missing-host",
            "ftp://example.invalid/mcp", "not-a-url", "", None,
            "https://developerknowledge.googleapis.com/line\nmarker",
        )
        for url in endpoints:
            with self.subTest(url=url), mock.patch.object(mcp_call._OPENER, "open") as transport:
                with mock.patch.object(mcp_call.os, "environ", mock.Mock(get=mock.Mock(side_effect=AssertionError))):
                    with self.assertRaises(mcp_call.McpError) as caught:
                        mcp_call.lookup(url)
                self.assertEqual(str(caught.exception),
                                 "invalid endpoint: use an HTTP(S) URL with a host, valid port and no userinfo")
                transport.assert_not_called()
        for url in endpoints[:2]:
            run = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/mcp_call.py"), url, "--list"],
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stdout, "")
            self.assertIn("invalid endpoint:", run.stderr)
            for marker in ("pw-marker", "port-marker", "developerknowledge.googleapis.com"):
                self.assertNotIn(marker, run.stderr)
        self.assertEqual(FakeServer.seen, [])

    def test_cli_redacts_malformed_location_for_every_redirect_status(self):
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                FakeServer.seen = []
                FakeServer.redirect_at = "tools/list"
                FakeServer.redirect_code = code
                FakeServer.redirect_to = "http://[loc-marker]/steal?key=k-marker"
                run = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/mcp_call.py"), self.url, "--list"],
                                     capture_output=True, text=True, timeout=30)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(run.stdout, "")
                self.assertEqual(run.stderr, f"mcp_call: tools/list: HTTP {code} (redirects are not followed)\n")
                for marker in ("loc-marker", "k-marker", "steal", "s-1"):
                    self.assertNotIn(marker, run.stderr)
                self.assertEqual([method for method, _ in FakeServer.seen],
                                 ["initialize", "notifications/initialized", "tools/list"])

    @unittest.skipUnless(shutil.which("openssl"), "openssl is required for the local TLS regression")
    def test_https_to_http_redirect_keeps_credentials_at_the_initial_endpoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            cert, key = Path(temporary) / "cert.pem", Path(temporary) / "key.pem"
            subprocess.run([shutil.which("openssl"), "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", str(key), "-out", str(cert), "-days", "1",
                            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(cert), str(key))
            source = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
            source.socket = context.wrap_socket(source.socket, server_side=True)
            target = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
            threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (source, target)]
            for thread in threads:
                thread.start()
            trusted = ssl.create_default_context(cafile=str(cert))
            # The fixture is local: do not send its traffic to an ambient proxy.
            # This does not change the production opener or TLS verification.
            opener = mcp_call.urllib.request.build_opener(
                mcp_call._NoRedirect, mcp_call.urllib.request.ProxyHandler({}),
                mcp_call.urllib.request.HTTPSHandler(context=trusted))
            FakeServer.redirect_at = "tools/call"
            FakeServer.redirect_to = f"http://127.0.0.1:{target.server_port}/steal"
            Recorder.seen = []
            try:
                with mock.patch.object(mcp_call, "_OPENER", opener), mock.patch.object(
                        mcp_call, "_auth_headers", return_value={"X-Goog-Api-Key": "synthetic-tls-marker"}):
                    with self.assertRaisesRegex(mcp_call.McpError, r"tools/call: HTTP 302"):
                        mcp_call.lookup(f"https://127.0.0.1:{source.server_port}/mcp", "search", {"query": "q"})
                self.assertEqual(Recorder.seen, [])
                self.assertEqual([headers.get("x-goog-api-key") for _, headers in FakeServer.seen],
                                 ["synthetic-tls-marker"] * 3)
                self.assertEqual(FakeServer.seen[-1][1]["mcp-session-id"], "s-1")
            finally:
                for server in (source, target):
                    server.shutdown()
                    server.server_close()
                for thread in threads:
                    thread.join(timeout=5)

    def test_cli_rejects_non_object_arguments(self):
        self.assertEqual(mcp_call.main(["mcp_call.py", self.url, "search", "[1]"]), 2)


if __name__ == "__main__":
    unittest.main()
