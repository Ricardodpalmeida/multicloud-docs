#!/usr/bin/env python3
"""One read-only MCP lookup over Streamable HTTP, using only the standard library.

    python3 mcp_call.py <endpoint> --list
    python3 mcp_call.py <endpoint> <tool> '<json arguments>'

Runs initialize, notifications/initialized and one tools/list or tools/call,
sending the negotiated MCP-Protocol-Version and any Mcp-Session-Id. Reads the
complete JSON or SSE body and prints the decoded result as JSON on stdout.
Exit 1 on a protocol, tool or HTTP error (message on stderr), 2 on bad usage.
Session IDs are never printed. Nothing is installed or saved.

Google's Developer Knowledge server needs an API key for tool calls. Set
GOOGLE_DEVELOPER_KNOWLEDGE_API_KEY and it is sent only as X-Goog-Api-Key, only
to https://developerknowledge.googleapis.com (default port, no user info), never
in the URL or output. Redirects are never followed, so neither the key nor the
session ID can reach another URL; a redirect is reported as an HTTP error.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

PROTOCOL = "2025-06-18"
TIMEOUT_SECONDS = 30
# Exact HTTPS host -> (header, environment variable). Keys never go to any other origin.
API_KEYS = {"developerknowledge.googleapis.com": ("X-Goog-Api-Key", "GOOGLE_DEVELOPER_KNOWLEDGE_API_KEY")}


class McpError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib copies request headers onto the redirected request, to any host.
    # Returning None makes every 3xx an HTTPError instead.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _post(url, message, headers):
    request = urllib.request.Request(url, json.dumps(message).encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        # Some servers refuse the default Python-urllib agent.
        "User-Agent": "multicloud-docs-lookup/1",
        **headers,
    })
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8")  # the complete body, never sliced
            kind = response.headers.get("Content-Type", "")
            session = response.headers.get("Mcp-Session-Id")
    except urllib.error.HTTPError as error:
        error.close()
        note = " (redirects are not followed)" if 300 <= error.code < 400 else ""
        raise McpError(f"{message.get('method')}: HTTP {error.code}{note}") from None
    if "id" not in message:
        return None, session
    if kind.startswith("text/event-stream"):
        for event in body.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip(" ") for line in event.split("\n") if line.startswith("data:"))
            if data:
                reply = json.loads(data)
                if reply.get("id") == message["id"]:
                    return reply, session
        raise McpError(f"{message['method']}: no SSE response with id {message['id']}")
    return json.loads(body), session


def _result(reply, method):
    if "error" in reply:
        raise McpError(f"{method}: {json.dumps(reply['error'], ensure_ascii=False)}")
    result = reply.get("result")
    if not isinstance(result, dict):
        raise McpError(f"{method}: missing result")
    if result.get("isError"):
        raise McpError(f"{method}: tool error {json.dumps(result.get('content'), ensure_ascii=False)}")
    return result


def _auth_headers(url):
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return {}
    if (parts.scheme != "https" or parts.hostname not in API_KEYS or port not in (None, 443)
            or parts.username is not None or parts.password is not None):
        return {}
    header, variable = API_KEYS[parts.hostname]
    key = os.environ.get(variable, "").strip()
    return {header: key} if key else {}


def lookup(url, tool=None, arguments=None):
    auth = _auth_headers(url)
    init, session = _post(url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": PROTOCOL, "capabilities": {},
        "clientInfo": {"name": "multicloud-docs-lookup", "version": "1"}}}, auth)
    headers = {**auth, "MCP-Protocol-Version": _result(init, "initialize").get("protocolVersion", PROTOCOL)}
    if session:
        headers["Mcp-Session-Id"] = session
    _post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers)
    if tool is None:
        message = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    else:
        message = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                   "params": {"name": tool, "arguments": arguments or {}}}
    reply, _ = _post(url, message, headers)
    return _result(reply, message["method"])


def main(argv):
    if len(argv) == 3 and argv[2] == "--list":
        tool, arguments = None, None
    elif len(argv) == 4:
        tool = argv[2]
        try:
            arguments = json.loads(argv[3])
        except ValueError:
            arguments = None
        if not isinstance(arguments, dict):
            print("arguments must be a JSON object", file=sys.stderr)
            return 2
    else:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        result = lookup(argv[1], tool, arguments)
    except (McpError, ValueError, OSError) as error:
        print(f"mcp_call: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
