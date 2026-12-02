"""The MCP server over Streamable HTTP: protocol, sessions and who may connect."""

import http.client
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven.mcp import McpServer, Session
from stealthmaven.mcp_http import PATH, HttpTransport


class _NoBrowser:
    def __call__(self, **kwargs):
        raise AssertionError("no browser should start")


def _transport(**kwargs):
    return HttpTransport(
        McpServer(Session({}, launcher=_NoBrowser()), stdout=io.StringIO()), **kwargs
    )


@pytest.mark.parametrize(
    "host, ok",
    [("127.0.0.1:8931", True), ("localhost:8931", True), ("[::1]:8931", True),
     ("localhost", True), ("evil.example:8931", False), ("", False), (None, False)],
)  # fmt: skip
def test_only_this_machine_is_an_allowed_host(host, ok):
    assert _transport().host_allowed(host) is ok


def test_origins_from_other_sites_and_other_local_ports_are_refused():
    t = _transport()
    t.port = 8931
    assert t.origin_allowed(None)
    assert t.origin_allowed("http://localhost:8931")
    assert t.origin_allowed("http://127.0.0.1:8931")
    assert not t.origin_allowed("http://localhost:3000")  # another app on this machine
    assert not t.origin_allowed("https://evil.example")
    assert not t.origin_allowed("null")
    tunnel = _transport(allowed_hosts=["abc.trycloudflare.com:443"])
    assert tunnel.host_allowed("abc.trycloudflare.com")
    assert tunnel.origin_allowed("https://abc.trycloudflare.com")


def test_a_token_is_required_once_set():
    t = _transport(token="s3cret")
    assert not t.authorized(None)
    assert not t.authorized("Bearer wrong")
    assert not t.authorized("s3cret")
    assert t.authorized("Bearer s3cret")
    assert t.authorized("bearer s3cret")
    assert _transport().authorized(None)


@pytest.fixture
def endpoint():
    started = threading.Event()
    box = {}

    def ready(httpd):
        box["httpd"] = httpd
        started.set()

    transport = _transport(token="s3cret")
    thread = threading.Thread(
        target=transport.serve, kwargs={"port": 0, "ready": ready}, daemon=True
    )
    thread.start()
    assert started.wait(5)
    httpd = box["httpd"]
    yield httpd.server_address[1]
    httpd.shutdown()


def _request(port, method, body=None, headers=None, token="s3cret"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    hdrs.update(headers or {})
    conn.request(method, PATH, json.dumps(body) if body is not None else None, hdrs)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, dict(resp.getheaders()), (json.loads(data) if data else None)


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "0"}}}  # fmt: skip


def test_the_protocol_over_http(endpoint):
    status, headers, body = _request(endpoint, "POST", INIT)
    assert status == 200 and body["result"]["serverInfo"]["name"] == "stealthmaven"
    sid = headers["Mcp-Session-Id"]

    initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    status, _, body = _request(endpoint, "POST", initialized, {"Mcp-Session-Id": sid})
    assert status == 202 and body is None

    listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    versioned = {"Mcp-Session-Id": sid, "MCP-Protocol-Version": "2025-06-18"}
    status, _, body = _request(endpoint, "POST", listing, versioned)
    assert status == 200 and any(t["name"] == "open_page" for t in body["result"]["tools"])

    listing = {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}
    assert _request(endpoint, "POST", listing)[0] == 400
    assert _request(endpoint, "POST", listing, {"Mcp-Session-Id": "other"})[0] == 404
    assert (
        _request(
            endpoint, "POST", listing, {"Mcp-Session-Id": sid, "MCP-Protocol-Version": "1999-01-01"}
        )[0]
        == 400
    )
    assert _request(endpoint, "GET")[0] == 405
    assert _request(endpoint, "DELETE", headers={"Mcp-Session-Id": sid})[0] == 204
    assert _request(endpoint, "POST", listing, {"Mcp-Session-Id": sid})[0] == 404


def test_a_newer_client_negotiates_down_on_initialize(endpoint):
    # A client on a newer spec sends its version in the header and the body of
    # initialize; the server answers with a version it knows instead of refusing.
    newer = "2099-01-01"
    init = {**INIT, "params": {**INIT["params"], "protocolVersion": newer}}
    status, headers, body = _request(endpoint, "POST", init, {"MCP-Protocol-Version": newer})
    assert status == 200 and body["result"]["protocolVersion"] == "2025-06-18"
    sid = headers["Mcp-Session-Id"]
    listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    negotiated = {"Mcp-Session-Id": sid, "MCP-Protocol-Version": "2025-06-18"}
    assert _request(endpoint, "POST", listing, negotiated)[0] == 200
    # After initialize the header must name a version the server knows.
    assert (
        _request(endpoint, "POST", listing, {**negotiated, "MCP-Protocol-Version": newer})[0] == 400
    )
    # So must a batch that carries initialize together with anything else.
    assert _request(endpoint, "POST", [init, listing], {"MCP-Protocol-Version": newer})[0] == 400


def test_who_may_connect_over_http(endpoint):
    assert _request(endpoint, "POST", INIT, token=None)[0] == 401
    assert _request(endpoint, "POST", INIT, {"Origin": "https://evil.example"})[0] == 403
    assert _request(endpoint, "POST", INIT, {"Host": "evil.example"})[0] == 403
    assert _request(endpoint, "POST", INIT, {"Origin": "http://localhost:6274"})[0] == 403
    assert _request(endpoint, "POST", INIT, {"Origin": f"http://localhost:{endpoint}"})[0] == 200


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<!doctype html><title>t</title><p>hello over http</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_a_real_browser_is_driven_over_http(tmp_path, monkeypatch):
    for name in ("STEALTHMAVEN_PROXY", "NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    started, box = threading.Event(), {}
    server = McpServer(Session({"lookup": False, "screen": None}), stdout=io.StringIO())
    transport = HttpTransport(server)
    thread = threading.Thread(
        target=transport.serve,
        kwargs={"port": 0, "ready": lambda h: (box.update(h=h), started.set())},
        daemon=True,
    )
    thread.start()
    assert started.wait(5)
    port = box["h"].server_address[1]
    try:
        _, headers, _ = _request(port, "POST", INIT, token=None)
        sid = {"Mcp-Session-Id": headers["Mcp-Session-Id"]}
        url = f"http://127.0.0.1:{site.server_address[1]}/"
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "open_page", "arguments": {"url": url}}}  # fmt: skip
        status, _, body = _request(port, "POST", call, sid, token=None)
        if body and body["result"].get("isError") and "install" in json.dumps(body).lower():
            pytest.skip("patchright browser not installed")
        assert status == 200 and not body["result"].get("isError"), body
        call["params"] = {"name": "extract_text", "arguments": {}}
        status, _, body = _request(port, "POST", call, sid, token=None)
        assert "hello over http" in body["result"]["content"][0]["text"]
    finally:
        _request(port, "DELETE", headers=sid, token=None)
        box["h"].shutdown()
        site.shutdown()


def test_a_bad_content_length_is_refused_without_waiting(endpoint):
    conn = http.client.HTTPConnection("127.0.0.1", endpoint, timeout=10)
    conn.putrequest("POST", PATH)
    conn.putheader("Content-Length", "-1")
    conn.putheader("Authorization", "Bearer s3cret")
    conn.endheaders()
    assert conn.getresponse().status == 400
    conn.close()


def test_the_port_cannot_be_taken_twice(endpoint):
    from http.server import HTTPServer, SimpleHTTPRequestHandler

    with pytest.raises(OSError):
        HTTPServer(("127.0.0.1", endpoint), SimpleHTTPRequestHandler)
