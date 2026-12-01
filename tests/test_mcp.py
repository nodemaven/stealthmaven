import base64
import io
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven.mcp import TOOLS, McpServer, Session

PAGE = """<!doctype html><title>Shop</title>
<h1>Shop</h1>
<label>Search <input id=q name=q></label>
<button onclick="out.textContent='clicked:'+q.value">Go</button>
<p id=out>waiting</p>
<a href="/second">Second page</a>"""
SECOND = "<!doctype html><title>Second</title><p>second page text</p>"


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        body = (SECOND if self.path == "/second" else PAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    for name in ("STEALTHMAVEN_PROXY", "NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))


def call(server, name, ident=1, **arguments):
    reply = server.handle({"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}})  # fmt: skip
    return reply["result"]


def text_of(result):
    return result["content"][0]["text"]


class _NoBrowser:
    def __call__(self, **kwargs):
        raise AssertionError("no browser should start")


def test_protocol_without_a_browser():
    server = McpServer(Session({}, launcher=_NoBrowser()), stdout=io.StringIO())
    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-03-26"}})  # fmt: skip
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["name"] == "stealthmaven"
    listed = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [t["name"] for t in listed["result"]["tools"]] == [t["name"] for t in TOOLS]
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})["error"]["code"] == -32601
    unknown = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                             "params": {"name": "nope"}})  # fmt: skip
    assert unknown["error"]["code"] == -32602


def test_bad_arguments_are_tool_errors_and_start_no_browser():
    server = McpServer(Session({}, launcher=_NoBrowser()), stdout=io.StringIO())
    bad = call(server, "open_page", url="file:///etc/passwd")
    assert bad["isError"] and "http" in text_of(bad)


def test_a_launch_failure_is_reported_to_the_model():
    def failing(**kwargs):
        raise RuntimeError("no NodeMaven proxy login: set NODEMAVEN_LOGIN")

    server = McpServer(Session({}, launcher=failing), stdout=io.StringIO())
    result = call(server, "open_page", url="https://example.com")
    assert result["isError"] and "NODEMAVEN_LOGIN" in text_of(result)


def _browser_or_skip(server, site):
    try:
        return call(server, "open_page", url=site)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"browser unavailable: {exc}")


def _ref_for(snapshot, needle):
    for line in snapshot.splitlines():
        if needle in line and "[ref=" in line:
            return line.split("[ref=")[1].split("]")[0]
    raise AssertionError(f"no ref for {needle!r} in:\n{snapshot}")


def test_a_model_can_read_type_click_and_navigate(site, clean_env):
    server = McpServer(Session({"lookup": False}), stdout=io.StringIO())
    try:
        opened = _browser_or_skip(server, site)
        if opened.get("isError") and "Executable doesn't exist" in text_of(opened):
            pytest.skip("patchright browser not installed")
        snap = text_of(opened)
        assert "status: 200" in snap and "title: Shop" in snap
        typed = call(server, "type", ref=_ref_for(snap, "textbox"), text="shoes")
        assert not typed.get("isError"), text_of(typed)
        clicked = call(server, "click", ref=_ref_for(text_of(typed), 'button "Go"'))
        assert "clicked:shoes" in text_of(clicked)
        stale = call(server, "click", ref="e999")
        assert stale["isError"] and "new snapshot" in text_of(stale)
        nav = call(server, "click", ref=_ref_for(text_of(clicked), 'link "Second page"'))
        assert "title: Second" in text_of(nav)
        assert "second page text" in text_of(call(server, "extract_text"))
        assert "title: Shop" in text_of(call(server, "back"))
        shot = call(server, "screenshot")["content"][0]
        assert shot["type"] == "image" and base64.b64decode(shot["data"])[:4] == b"\x89PNG"
        ident = json.loads(text_of(call(server, "identity")))
        assert ident["languages"] == ["en-US", "en"] and ident["proxy"] == "direct"
    finally:
        server.session.close()


def test_the_stdio_server_answers_line_by_line(clean_env):
    proc = subprocess.run(
        [sys.executable, "-m", "stealthmaven", "mcp", "--no-lookup"],
        input='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
        '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        'not json\n{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )  # fmt: skip
    lines = [json.loads(ln) for ln in proc.stdout.splitlines()]
    assert [m.get("id") for m in lines] == [1, None, 2]
    assert lines[1]["error"]["code"] == -32700
    assert "\r" not in proc.stdout


def test_malformed_messages_and_silent_errors_do_not_end_the_server():
    def failing(**kwargs):
        raise TimeoutError()

    out = io.StringIO()
    server = McpServer(Session({}, launcher=failing), stdout=out)
    assert server.handle([1])["error"]["code"] == -32600
    bad = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [1]}
    assert server.handle(bad)["error"]["code"] == -32602
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "open_page", "arguments": {"url": "http://x.test/"}}}  # fmt: skip
    result = server.handle(call)["result"]
    assert result["isError"] and "TimeoutError" in result["content"][0]["text"]
    server.serve(io.StringIO('[1]\n{"jsonrpc": "2.0", "id": 3, "method": "ping"}\n'))
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert replies[-1] == {"jsonrpc": "2.0", "id": 3, "result": {}}


def test_a_bad_country_on_new_identity_does_not_stick(monkeypatch):
    monkeypatch.setenv("STEALTHMAVEN_PROXY", "http://user-{session}:pw@gate.example.com:7000")
    session = Session({}, launcher=_NoBrowser())
    server = McpServer(session, stdout=io.StringIO())
    result = call(server, "new_identity", country="de")
    assert result["isError"]
    assert "country" not in session._options


def test_the_server_names_itself_with_a_title_and_an_icon():
    server = McpServer(Session({}, launcher=_NoBrowser()), stdout=io.StringIO())
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"}}  # fmt: skip
    info = server.handle(init)["result"]["serverInfo"]
    assert info["name"] == "stealthmaven" and info["title"] == "stealthmaven by NodeMaven"
    assert info["icons"][0]["src"].startswith("data:image/svg+xml;base64,")
