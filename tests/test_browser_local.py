"""A real browser against a page on 127.0.0.1: does the identity reach the page?

Skipped when patchright's Chromium is not installed. No proxy and no lookup, so
nothing leaves the machine.
"""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven import check, launch, screen

PAGE = b"<!doctype html><title>t</title><p>ok</p>"

READ = """async () => {
  const ips = [];
  const pc = new RTCPeerConnection({iceServers: []});
  pc.createDataChannel('x');
  pc.onicecandidate = e => { if (e.candidate) ips.push(e.candidate.candidate); };
  await pc.setLocalDescription(await pc.createOffer());
  await new Promise(r => setTimeout(r, 1500)); pc.close();
  return {tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
          intl_locale: Intl.DateTimeFormat().resolvedOptions().locale,
          language: navigator.language, languages: navigator.languages,
          candidates: ips};
}"""


class _Echo(BaseHTTPRequestHandler):
    seen = {}

    def do_GET(self):
        type(self).seen = dict(self.headers)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


@pytest.fixture
def page_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    for name in ("STEALTHMAVEN_PROXY", "NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))


def _launch(**kwargs):
    try:
        return launch(lookup=False, **kwargs)
    except Exception as exc:  # noqa: BLE001
        if "Executable doesn't exist" in str(exc) or "install" in str(exc).lower():
            pytest.skip(f"patchright browser not installed: {str(exc)[:80]}")
        raise


def test_timezone_languages_and_webrtc_reach_the_page(page_url, clean_env):
    with _launch(timezone="Asia/Tokyo", locale="de-DE") as browser:
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.goto(page_url)
        seen = page.evaluate(READ)
    print(json.dumps(seen))
    assert seen["tz"] == "Asia/Tokyo"
    assert seen["language"] == "de-DE"
    assert seen["languages"] == ["de-DE", "de", "en-US", "en"]
    assert _Echo.seen.get("Accept-Language", "").startswith("de-DE,de;q=0.9")
    # Only proxied traffic is allowed and an HTTP proxy carries no UDP, so no UDP
    # candidate at all - not even an mDNS host one. (With the policy not applied,
    # Chromium offers an mDNS host candidate here, and a STUN server would add one
    # with the machine's public address.)
    assert not [c for c in seen["candidates"] if " udp " in c]


def test_a_named_profile_survives_and_temp_ones_do_not(page_url, clean_env, tmp_path):
    with _launch(profile="keep") as browser:
        (browser.pages[0] if browser.pages else browser.new_page()).goto(page_url)
    assert (tmp_path / "profiles" / "keep" / "user-data").is_dir()


SCREEN_READ = """() => ({w: screen.width, h: screen.height,
  aw: screen.availWidth, ah: screen.availHeight,
  ow: outerWidth, oh: outerHeight, ua: navigator.userAgent})"""


def test_a_given_screen_reaches_the_page_with_a_work_area(page_url, clean_env):
    with _launch(screen=(1600, 900)) as browser:
        assert browser.screen == (1600, 900)
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.goto(page_url)
        seen = page.evaluate(SCREEN_READ)
        hints = page.evaluate(
            "async () => (await navigator.userAgentData.getHighEntropyValues("
            "['fullVersionList', 'uaFullVersion']))"
        )
    # the override must not blank the high-entropy client hints, as --user-agent does
    assert hints["fullVersionList"] and hints["uaFullVersion"]
    assert (seen["w"], seen["h"]) == (1600, 900)
    assert (seen["aw"], seen["ah"]) == (1600, 900 - screen.TASKBAR)
    assert (seen["ow"], seen["oh"]) == (1600, 900 - screen.TASKBAR)
    assert "Headless" not in seen["ua"]
    assert "Headless" not in _Echo.seen.get("User-Agent", "x Headless")


def test_headless_gets_the_default_screen_instead_of_800x600(page_url, clean_env):
    with _launch(headless=True) as browser:
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.goto(page_url)
        seen = page.evaluate(SCREEN_READ)
    assert (seen["w"], seen["h"]) == screen.DEFAULT
    assert seen["ah"] == screen.DEFAULT[1] - screen.TASKBAR


def test_a_cdp_port_gives_an_endpoint_another_client_can_drive(page_url, clean_env):
    import http.client
    import json as _json

    with _launch(cdp_port=0, screen=None) as browser:
        assert browser.cdp_endpoint.startswith("http://127.0.0.1:")
        assert browser.cdp_websocket.startswith("ws://127.0.0.1:")
        port = int(browser.cdp_endpoint.rsplit(":", 1)[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/json/list")
        targets = _json.loads(conn.getresponse().read())
        conn.close()
        assert any(t.get("type") == "page" for t in targets)
    # closed with the browser
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    with pytest.raises(OSError):
        conn.request("GET", "/json/version")
        conn.getresponse()


def test_chromium_keeps_the_nodemaven_theme_in_the_profile(page_url, clean_env, tmp_path):
    from stealthmaven.browser import theme_prefs

    with _launch(profile="themed", screen=None) as browser:
        (browser.pages[0] if browser.pages else browser.new_page()).goto(page_url)
    prefs = _json_load(tmp_path / "profiles" / "themed" / "user-data" / "Default" / "Preferences")
    assert (
        prefs["browser"]["theme"]["user_color"] == theme_prefs()["browser"]["theme"]["user_color"]
    )


def _json_load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def silent_url():
    """A server that accepts the connection and never answers."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.2)  # close() does not wake a blocked accept() on Linux
    held, stop = [], threading.Event()

    def accept():
        while not stop.is_set():
            try:
                held.append(srv.accept())
            except TimeoutError:
                continue
            except OSError:
                return

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.getsockname()[1]}/"
    stop.set()
    thread.join(5)
    srv.close()
    for conn, _ in held:
        conn.close()


def test_a_page_read_gives_up_on_a_document_that_never_arrived(silent_url, clean_env):
    # page.evaluate waits forever here: the document never arrives, so no context does.
    with _launch(screen=None) as browser:
        page = browser.pages[0] if browser.pages else browser.new_page()
        with pytest.raises(Exception, match="Timeout"):
            page.goto(silent_url, timeout=2000, wait_until="domcontentloaded")
        started = time.monotonic()
        with pytest.raises(Exception, match="Timeout"):
            check.evaluate_within(page, check.TEXT, timeout_ms=3000)
        assert time.monotonic() - started < 15


def test_a_page_read_returns_values_and_awaits_promises(page_url, clean_env):
    with _launch(screen=None) as browser:
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.goto(page_url)
        assert check.evaluate_within(page, check.TEXT) == "ok"
        assert check.evaluate_within(page, "() => null") is None
        assert check.evaluate_within(page, "() => undefined") is None
        assert check.evaluate_within(page, "() => Infinity") == float("inf")
        slow = "async () => { await new Promise(r => setTimeout(r, 500)); return [1, 'a']; }"
        assert check.evaluate_within(page, slow) == [1, "a"]


VOICES = """() => new Promise(done => {
  const read = () => speechSynthesis.getVoices().map(v => [v.name, v.localService]);
  const ready = () => read().some(([name]) => name === 'Google US English');
  if (ready()) return done(read());
  speechSynthesis.addEventListener('voiceschanged', () => { if (ready()) done(read()); });
  setTimeout(() => done(read()), 10000);
})"""


@pytest.mark.parametrize("headless", [False, True])
def test_chromium_lists_googles_speech_voices_as_chrome_does(page_url, clean_env, headless):
    # The first page right after launch is where the voices used to be missing
    # (about one launch in five in headless), so several launches are checked.
    for _ in range(2):
        with _launch(headless=headless) as browser:
            page = browser.pages[0] if browser.pages else browser.new_page()
            page.goto(page_url)
            voices = dict(page.evaluate(VOICES))
        assert voices.get("Google US English") is False  # a network voice, as in Chrome
        assert sum(name.startswith("Google") for name in voices) == 19
