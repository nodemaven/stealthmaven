"""What a page and other programs can reach through a running browser."""

import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven import launch
from stealthmaven.browser import browser_env, wants_voices
from stealthmaven.relay import Relay


@pytest.fixture
def server():
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()


def _ask(relay_url, target):
    """The relay's answer to a CONNECT, and how long it took."""
    port = int(relay_url.rsplit(":", 1)[1])
    started = time.monotonic()
    with socket.create_connection(("127.0.0.1", port), timeout=20) as sock:
        sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        answer = sock.recv(200)
    return answer, time.monotonic() - started


def test_a_hidden_port_answers_like_a_closed_one(server):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        closed = free.getsockname()[1]
    with Relay(None) as relay:
        assert b"200" in _ask(relay.url, f"127.0.0.1:{server}")[0]
        relay.hide(lambda port: port == server)
        hidden, hidden_took = _ask(relay.url, f"127.0.0.1:{server}")
        really, closed_took = _ask(relay.url, f"127.0.0.1:{closed}")
        itself, _ = _ask(relay.url, relay.url.removeprefix("http://"))
    assert hidden == really == itself
    assert b"200" not in hidden
    assert abs(hidden_took - closed_took) < 1.5


def test_the_browser_gets_no_proxy_login_in_its_environment(monkeypatch):
    for name in ("NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD", "STEALTHMAVEN_PROXY", "IPINFO_TOKEN"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("KEPT", "1")
    env = browser_env()
    assert env["KEPT"] == "1"
    assert not [k for k in env if k.startswith(("NODEMAVEN", "STEALTHMAVEN_PROXY", "IPINFO"))]


@pytest.mark.parametrize(
    "path, wanted",
    [
        (None, True),
        (r"C:\builds\chromium\chrome.exe", True),
        (r"C:\Program Files\Google\Chrome\Application\chrome.exe", False),
        ("/usr/bin/google-chrome-stable", False),
        ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", False),
        (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", False),
    ],
)
def test_an_installed_chrome_named_by_path_gets_no_second_set_of_voices(path, wanted):
    assert wants_voices(None, path) is wanted


def _command_lines(marker):
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "ForEach-Object { $_.CommandLine }"
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True
    )
    return [line for line in done.stdout.splitlines() if marker in line]


@pytest.mark.skipif(sys.platform != "win32", reason="the sandbox is on by default there")
@pytest.mark.parametrize("sandbox, off", [(None, False), (False, True)])
def test_page_processes_run_in_chromiums_sandbox(tmp_path, monkeypatch, sandbox, off):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    with launch(lookup=False, profile="sandboxed", sandbox=sandbox, cdp_port=0) as browser:
        port = browser.cdp_endpoint.rsplit(":", 1)[1]
        lines = _command_lines(f"--remote-debugging-port={port}")
    assert lines
    assert any("--no-sandbox" in line for line in lines) is off
