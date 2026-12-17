import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven import geo, identity, launch, profiles
from stealthmaven.browser import camoufox_config

BERLIN = geo.Exit("192.0.2.7", "DE", "Europe/Berlin", 52.52, 13.40, "Berlin", "ipinfo.io")


def test_camoufox_config_carries_the_exit():
    config = camoufox_config(identity.build(BERLIN))
    assert config == {
        "timezone": "Europe/Berlin",
        "geolocation:latitude": 52.52,
        "geolocation:longitude": 13.40,
        "geolocation:accuracy": 5000,
        "webrtc:ipv4": "192.0.2.7",
    }


def test_camoufox_config_without_an_exit_is_empty_and_ipv6_is_not_put_in_ipv4():
    assert camoufox_config(identity.build(None)) == {}
    v6 = geo.Exit("2001:db8::1", "DE", "Europe/Berlin", None, None, None, "x")
    assert "webrtc:ipv4" not in camoufox_config(identity.build(v6))


@pytest.mark.parametrize("kwargs", [{"engine": "chrome"}, {"engine": "camoufox", "channel": "x"},
                                    {"engine": "camoufox", "args": ["--x"]}])  # fmt: skip
def test_bad_engine_options_are_refused_before_anything_starts(kwargs):
    with pytest.raises(ValueError):
        launch(**kwargs)


def test_a_profile_belongs_to_its_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    profiles.open_or_create("p", lambda: "abc", "camoufox")
    with pytest.raises(ValueError, match="camoufox engine"):
        profiles.open_or_create("p", lambda: "abc", "patchright")
    assert profiles.list_profiles()[0].engine == "camoufox"


READ = """async () => ({tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
  language: navigator.language, languages: navigator.languages,
  ua: navigator.userAgent})"""


class _Echo(BaseHTTPRequestHandler):
    seen = {}

    def do_GET(self):
        type(self).seen = dict(self.headers)
        body = b"<!doctype html><title>t</title><button>Go</button>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_a_real_camoufox_gets_the_identity(tmp_path, monkeypatch):
    pytest.importorskip("camoufox")
    for name in ("STEALTHMAVEN_PROXY", "NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        try:
            browser = launch(engine="camoufox", lookup=False, timezone="Asia/Tokyo",
                             locale="de-DE")  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"camoufox browser not available: {str(exc)[:120]}")
        with browser:
            page = browser.pages[0] if browser.pages else browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
            seen = page.evaluate(READ)
            snapshot = page.aria_snapshot(mode="ai")
    finally:
        server.shutdown()
    print(json.dumps(seen))
    assert "Firefox" in seen["ua"]
    assert seen["tz"] == "Asia/Tokyo"
    assert seen["language"] == "de-DE"
    assert _Echo.seen.get("Accept-Language", "").startswith("de-DE")
    assert "[ref=" in snapshot  # the MCP snapshot works on this engine too


class _FakeSource:
    sticky = True

    def __init__(self):
        self.sessions = []

    def for_session(self, sid):
        self.sessions.append(sid)
        return {"server": "http://127.0.0.1:9"}

    def describe(self):
        return "fake"


def _fake_lookup(answers):
    calls = []

    def lookup(proxy_url, **kwargs):
        calls.append(proxy_url)
        answer = answers[len(calls) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return lookup, calls


def test_a_dead_exit_is_replaced_for_a_temporary_profile(monkeypatch):
    from stealthmaven import browser

    lookup, calls = _fake_lookup([geo.LookupFailed("x"), geo.LookupFailed("y"), BERLIN])
    monkeypatch.setattr(browser.geo, "lookup", lookup)
    source = _FakeSource()
    relay, proxy, found = browser._open_exit(source, "first", True, 3)
    try:
        assert found is BERLIN and len(calls) == 3
        assert source.sessions[0] == "first" and len(set(source.sessions)) == 3
    finally:
        relay.stop()


def test_the_last_failure_is_raised_and_one_attempt_means_no_retry(monkeypatch):
    from stealthmaven import browser

    lookup, calls = _fake_lookup([geo.LookupFailed("dead")] * 3)
    monkeypatch.setattr(browser.geo, "lookup", lookup)
    with pytest.raises(geo.LookupFailed):
        browser._open_exit(_FakeSource(), "keep", True, 1)
    assert len(calls) == 1


def test_the_last_failure_carries_what_the_relay_saw(monkeypatch):
    from stealthmaven import browser

    lookup, _ = _fake_lookup([geo.LookupFailed("dead")] * 2)
    monkeypatch.setattr(browser.geo, "lookup", lookup)
    stopped_when_asked = []

    def explain(relay):
        stopped_when_asked.append(relay._closing.is_set())
        return "the proxy at x:1 sent no answer to CONNECT"

    monkeypatch.setattr(browser, "explain_failure", explain)
    with pytest.raises(geo.LookupFailed) as err:
        browser._open_exit(_FakeSource(), "keep", True, 2)
    assert str(err.value) == "dead; the proxy at x:1 sent no answer to CONNECT"
    # Once, after the last attempt (the probe in it can take seconds), and before
    # stop(), which would end a CONNECT still waiting on the proxy.
    assert stopped_when_asked == [False]


def test_an_interrupted_explanation_still_stops_the_relay(monkeypatch):
    from stealthmaven import browser

    lookup, _ = _fake_lookup([geo.LookupFailed("dead")])
    monkeypatch.setattr(browser.geo, "lookup", lookup)
    relays = []

    def explain(relay):  # Ctrl+C while the probe in it waits
        relays.append(relay)
        raise KeyboardInterrupt

    monkeypatch.setattr(browser, "explain_failure", explain)
    with pytest.raises(KeyboardInterrupt):
        browser._open_exit(_FakeSource(), "keep", True, 1)
    assert relays and relays[0]._closing.is_set()


def test_launch_without_a_proxy_warns_before_anything_starts(monkeypatch):
    from stealthmaven import NoProxyWarning

    for name in ("STEALTHMAVEN_PROXY", "NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    # A bad profile name stops launch() right after the warning, before any browser.
    with pytest.warns(NoProxyWarning, match="own address"), pytest.raises(ValueError):
        launch(lookup=False, profile="../bad")
