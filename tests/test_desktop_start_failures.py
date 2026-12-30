"""A start that fails must say why. The proxy is local and refuses every CONNECT, so
the exit lookup fails before any browser starts and nothing leaves the machine."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven_desktop.runner import Runner
from stealthmaven_desktop.store import Profile, Store


def _refusing_proxy(status):
    class Proxy(BaseHTTPRequestHandler):
        seen = 0

        def do_CONNECT(self):
            type(self).seen += 1
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, Proxy


@pytest.mark.parametrize(
    "status, attempts",
    # An exit briefly away is worth asking again; a bad login and a city without IPs are not.
    [(503, 3), (407, 1), (406, 1)],
)
def test_a_refusing_proxy_is_named_and_only_a_passing_failure_is_retried(
    tmp_path, status, attempts
):
    server, proxy = _refusing_proxy(status)
    try:
        store = Store(tmp_path)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        p = store.add(Profile(name="p", proxy_kind="custom", proxy_url=url))
        state = Runner(store).start(p.id)
    finally:
        server.shutdown()
    assert state["state"] == "failed"
    assert str(status) in state["error"], state
    assert proxy.seen == attempts


def test_a_program_file_that_is_gone_is_explained(tmp_path, monkeypatch):
    from stealthmaven_desktop import runner

    def gone(*args, **kwargs):
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setattr(runner.subprocess, "Popen", gone)
    store = Store(tmp_path)
    p = store.add(Profile(name="p", proxy_kind="none"))
    with pytest.raises(RuntimeError, match="antivirus"):
        Runner(store).start(p.id)
    assert Runner(store).status(p.id) == {"state": "stopped"}
