"""`stealthmaven mcp --http`: the same MCP server over Streamable HTTP.

One endpoint, `/mcp` on 127.0.0.1. A client POSTs JSON-RPC and gets JSON back; a
notification is answered 202. There is no server-to-client stream, so GET is 405.
`initialize` returns an `Mcp-Session-Id` that later requests must carry; DELETE with
it closes the browser.

Requests are served one at a time on one thread: the browser is driven through
Playwright's sync API, which belongs to the thread that started it.

A page on any website can make the browser of the person running this send requests
to 127.0.0.1, so the server refuses an `Origin` or `Host` that is not this machine's
(DNS rebinding). Behind a tunnel, name the public host with `allowed_hosts` and set
a token (`STEALTHMAVEN_MCP_TOKEN`): without one, anyone who finds the URL drives the
browser through your proxy.
"""

from __future__ import annotations

import hmac
import json
import sys
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import urlsplit

from .mcp import SUPPORTED_VERSIONS, McpServer

PATH = "/mcp"
MAX_BODY = 4 * 2**20
_LOCAL = ("127.0.0.1", "localhost", "[::1]", "::1")


class HttpTransport:
    """Streamable HTTP in front of an `McpServer`; one session at a time."""

    def __init__(self, server: McpServer, *, allowed_hosts=(), token: str | None = None):
        self.server = server
        self.named = {_host_only(h) for h in allowed_hosts}
        self.allowed = {*_LOCAL, *self.named}
        self.token = token or None
        self.session_id: str | None = None
        #: The port this server listens on, once it does: a page served from another
        #: port on this machine is another site and may not use the server.
        self.port: int | None = None

    # -- the checks, kept free of http.server so they can be tested directly ------------

    def host_allowed(self, host: str | None) -> bool:
        return bool(host) and _host_only(host) in self.allowed

    def origin_allowed(self, origin: str | None) -> bool:
        """No Origin: not a browser (curl, an SDK, an agent). From a browser, only a page
        on this server's own address and port, or on a host named with allowed_hosts."""
        if not origin:
            return True
        if origin == "null":
            return False
        try:
            parts = urlsplit(origin)
            port = parts.port
        except ValueError:
            return False
        name = _host_only(parts.netloc)
        if name in self.named:
            return True
        return name in _LOCAL and self.port is not None and port == self.port

    def authorized(self, header: str | None) -> bool:
        if self.token is None:
            return True
        scheme, _, given = (header or "").partition(" ")
        if scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(given.strip().encode(), self.token.encode())

    def post(self, body: bytes, session: str | None, version: str | None):
        """(status, headers, body) for a POST to the endpoint."""
        try:
            message = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return 400, {}, _rpc_error("parse error", -32700)
        batch = isinstance(message, list)
        messages = message if batch else [message]
        if not messages or not all(isinstance(m, dict) for m in messages):
            return 400, {}, _rpc_error("invalid request", -32600)
        initializing = any(m.get("method") == "initialize" for m in messages)
        # The version is negotiated in initialize's body: a client may send a newer
        # header with it and settle on the version the server answers. Anything else
        # in the request is spoken in the negotiated version, so an unknown one is an
        # error there - a batch that carries initialize with other messages included.
        only_initialize = all(m.get("method") == "initialize" for m in messages)
        if not only_initialize and version and version not in SUPPORTED_VERSIONS:
            return 400, {}, _rpc_error(f"unsupported MCP-Protocol-Version {version}")
        if not initializing:
            if session is None:
                return 400, {}, _rpc_error("missing Mcp-Session-Id; send initialize first")
            if session != self.session_id:  # ended or never issued: the client re-initializes
                return 404, {}, _rpc_error("unknown or ended session")
        replies = [r for r in (self.server.handle(m) for m in messages) if r is not None]
        headers = {}
        if initializing:
            self.session_id = uuid.uuid4().hex
            headers["Mcp-Session-Id"] = self.session_id
        if not replies:
            return 202, headers, b""
        out = replies if batch else replies[0]
        return 200, headers, json.dumps(out, ensure_ascii=False).encode()

    def delete(self, session: str | None):
        if session is None or session != self.session_id:
            return 404, {}, b""
        self.session_id = None
        self.server.session.close()
        return 204, {}, b""

    def refuse(self, path: str, headers) -> tuple | None:
        """A refusal (status, headers, body) for a request that may not reach the
        server, or None to let it through."""
        if urlsplit(path).path != PATH:
            return 404, {}, b""
        if not self.host_allowed(headers.get("Host")):
            return 403, {}, _rpc_error("host not allowed")
        if not self.origin_allowed(headers.get("Origin")):
            return 403, {}, _rpc_error("origin not allowed")
        if not self.authorized(headers.get("Authorization")):
            return 401, {"WWW-Authenticate": "Bearer"}, _rpc_error("unauthorized")
        return None

    # -- serving ------------------------------------------------------------------------

    def handler(self):
        return type("Handler", (_Handler,), {"transport": self})

    def serve(self, host: str = "127.0.0.1", port: int = 8931, ready=None) -> None:
        httpd = _ExclusiveServer((host, port), self.handler())
        self.port = httpd.server_address[1]
        if ready:
            ready(httpd)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
            self.server.session.close()


class _ExclusiveServer(HTTPServer):
    """The port is ours alone: without this, Windows lets another process bind the same
    address and receive requests - a client's token included."""

    allow_reuse_address = False

    def server_bind(self):
        import socket

        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    server_version = "stealthmaven"
    transport: HttpTransport
    #: One request at a time, so a client that stops sending must not hold the server.
    timeout = 30

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return self._send(400 if length < 0 else 413, {}, _rpc_error("bad Content-Length"))
        # Read the body before any refusal: closing a socket with unread data resets
        # the connection, and the client never sees the answer.
        body = self.rfile.read(length)
        refused = self.transport.refuse(self.path, self.headers)
        if refused:
            return self._send(*refused)
        session, version = (
            self.headers.get("Mcp-Session-Id"),
            self.headers.get("MCP-Protocol-Version"),
        )
        return self._send(*self.transport.post(body, session, version))

    def do_GET(self):
        refused = self.transport.refuse(self.path, self.headers)
        self._send(*(refused or (405, {"Allow": "POST, DELETE"}, b"")))

    def do_DELETE(self):
        refused = self.transport.refuse(self.path, self.headers)
        self._send(*(refused or self.transport.delete(self.headers.get("Mcp-Session-Id"))))

    def _send(self, status, headers, body):
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json")
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, *args):
        pass


def _host_only(host: str) -> str:
    """`Host`/netloc without its port, lower case; IPv6 keeps its brackets."""
    name = host.strip().lower().rsplit("@", 1)[-1]
    if name.startswith("["):
        return name.split("]")[0] + "]"
    return name.rsplit(":", 1)[0] if name.count(":") == 1 else name


def _rpc_error(message: str, code: int = -32600) -> bytes:
    body: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": code, "message": message},
    }
    return json.dumps(body).encode()


def announce(httpd) -> None:
    host, port = httpd.server_address[:2]
    print(f"MCP over HTTP: http://{host}:{port}{PATH}", file=sys.stderr, flush=True)
