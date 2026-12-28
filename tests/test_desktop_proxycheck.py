"""The proxy check against a local proxy that demands a login, as real gateways do."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven_desktop import proxycheck
from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.store import Profile, Store

EXIT = {
    "ip": "203.0.113.7",
    "country": "US",
    "timezone": "America/Chicago",
    "city": "Dallas",
    "loc": "32.7,-96.8",
}


@pytest.fixture
def gateway(monkeypatch):
    """An HTTP proxy that answers only `user:p@ss` and plays the lookup service itself."""
    from stealthmaven import geo

    wanted = "Basic " + base64.b64encode(b"user:p@ss").decode()

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.headers.get("Proxy-Authorization") == wanted
            body = json.dumps(EXIT).encode() if ok else b""
            self.send_response(200 if ok else 407)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_CONNECT(self):  # what a gateway sees for an https lookup
            self.send_response(407)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        geo, "default_services", lambda: (("http://lookup.test/json", geo.parse_ipinfo),)
    )
    yield f"127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _profile(store, secrets, gateway, password):
    p = store.add(Profile(name="c", proxy_kind="custom", proxy_url=f"http://user@{gateway}"))
    secrets.set(Secrets.proxy_key(p.id), password)
    return p


def test_the_check_logs_in_to_the_proxy_and_reports_its_exit(tmp_path, gateway):
    store, secrets = Store(tmp_path), Secrets(MemoryBackend())
    found = proxycheck.check(store, secrets, _profile(store, secrets, gateway, "p@ss"))
    assert found["ok"], found
    assert (found["ip"], found["country"]) == ("203.0.113.7", "us")
    assert found["timezone"] == "America/Chicago"


def test_a_refused_login_is_reported_without_the_password(tmp_path, gateway, monkeypatch):
    from stealthmaven import geo

    monkeypatch.setattr(
        geo, "default_services", lambda: (("https://lookup.test/json", geo.parse_ipinfo),)
    )
    store, secrets = Store(tmp_path), Secrets(MemoryBackend())
    found = proxycheck.check(store, secrets, _profile(store, secrets, gateway, "wrong-pw"))
    assert not found["ok"]
    assert "407" in found["error"] and "wrong-pw" not in found["error"]


def test_a_pinned_country_that_moved_is_a_warning(tmp_path, gateway):
    store, secrets = Store(tmp_path), Secrets(MemoryBackend())
    p = _profile(store, secrets, gateway, "p@ss")
    p.pinned_country = "de"
    assert "pinned to de" in proxycheck.check(store, secrets, p)["warning"]
