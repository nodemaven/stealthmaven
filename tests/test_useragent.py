"""Headless with a screen: no "Headless" anywhere and the browser's own client hints,
on the first page, a new page and a popup, in pages, workers and service workers.
A real browser against pages on 127.0.0.1; skipped when patchright's Chromium is
not installed."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven import check, launch, useragent

PAGE = b"""<!doctype html><title>t</title><script>
window.res = {};
(async () => {
  res.ua = navigator.userAgent;
  res.he = await navigator.userAgentData.getHighEntropyValues(
    ['platformVersion', 'fullVersionList']);
  res.langs = navigator.languages;
  const w = new Worker('w.js');
  res.worker = await new Promise(r => {
    w.onmessage = e => r(e.data); setTimeout(() => r(null), 5000); });
  const reg = await navigator.serviceWorker.register('sw.js');
  await navigator.serviceWorker.ready;
  res.sw = await new Promise(r => {
    navigator.serviceWorker.onmessage = e => r(e.data);
    (reg.active || reg.installing || reg.waiting).postMessage('q');
    setTimeout(() => r(null), 5000);
  });
  res.done = true;
  document.documentElement.dataset.res = JSON.stringify(res);
})();
</script>"""
WORKER = b"""(async () => { postMessage({ua: navigator.userAgent, he: await
  navigator.userAgentData.getHighEntropyValues(['platformVersion', 'fullVersionList'])}); })();"""
SERVICE_WORKER = b"""self.addEventListener('message', async () => {
  for (const c of await self.clients.matchAll({includeUncontrolled: true}))
    c.postMessage({ua: navigator.userAgent}); });"""


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        body, kind = {
            "/w.js": (WORKER, "text/javascript"),
            "/sw.js": (SERVICE_WORKER, "text/javascript"),
        }.get(path, (PAGE, "text/html"))
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # localhost, not 127.0.0.1: service workers need a secure context, and both are
    # one, but a different host name keeps the pages out of the lookup page's origin.
    yield f"http://localhost:{server.server_address[1]}/"
    server.shutdown()


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    for name in ("STEALTHMAVEN_PROXY", "NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))


def _result(page):
    # The page's own globals are not visible to patchright's isolated evaluation.
    page.wait_for_function("document.documentElement.dataset.res", timeout=20000)
    return json.loads(page.evaluate("document.documentElement.dataset.res"))


def _read(page, url):
    page.goto(url)
    return _result(page)


def _assert_clean(res, where):
    assert "Headless" not in res["ua"], where
    assert res["worker"] and "Headless" not in res["worker"]["ua"], where
    assert res["sw"] and "Headless" not in res["sw"]["ua"], where
    for scope in (res["he"], res["worker"]["he"]):
        version = scope["platformVersion"]
        # "10.0.0", never "10.0"; Chrome on Linux sends an empty string.
        assert check.platform_version_ok(version, scope.get("platform")), (where, version)
        assert scope["fullVersionList"], where
    assert "q=" not in ",".join(res["langs"]), where


def test_no_headless_and_real_client_hints_everywhere(site, clean_env, tmp_path):
    try:
        browser = launch(lookup=False, screen=(1920, 1080), locale="de-DE")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"patchright browser not installed: {str(exc)[:80]}")
    with browser:
        first = browser.pages[0] if browser.pages else browser.new_page()
        _assert_clean(_read(first, site + "?1"), "first page")
        _assert_clean(_read(browser.new_page(), site + "?2"), "new page")
        with browser.context.expect_page() as popup:
            first.evaluate(f"window.open('{site}?3')")
        _assert_clean(_result(popup.value), "popup")
    cached = json.loads((tmp_path / "ua-metadata.json").read_text(encoding="utf-8"))
    assert all("Headless" not in v["userAgent"] for v in cached.values())


def test_the_override_body_keeps_the_real_values_and_renames_the_browser():
    real = {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "HeadlessChrome/156.0.0.0 Safari/537.36",
        "platform": "Win32",
        "brands": [{"brand": "Chromium", "version": "156"}],
        "mobile": False,
        "uaPlatform": "Windows",
        "he": {"platformVersion": "10.0.0", "fullVersionList": [{"brand": "Chromium",
               "version": "156.0.8078.4"}], "uaFullVersion": "156.0.8078.4", "bitness": "64"},
    }  # fmt: skip
    body = useragent.override_from(real)
    assert "Headless" not in body["userAgent"] and "Chrome/156.0.0.0" in body["userAgent"]
    meta = body["userAgentMetadata"]
    assert meta["platformVersion"] == "10.0.0" and meta["fullVersion"] == "156.0.8078.4"
    assert meta["platform"] == "Windows" and body["platform"] == "Win32"


@pytest.fixture
def refusing_proxy():
    """A proxy that answers every request 407: only loopback can work through it."""
    import socket

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)

    def loop():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            try:
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
            except OSError:
                pass
            conn.close()

    threading.Thread(target=loop, daemon=True).start()
    yield f"http://u-{{session}}:p@127.0.0.1:{server.getsockname()[1]}"
    server.close()


def test_behind_a_proxy_the_local_pages_still_work(refusing_proxy, clean_env):
    """The browser sends 127.0.0.1 through its proxy; the relay keeps it local, so the
    client-hint read and check's local page work behind any proxy."""
    try:
        browser = launch(proxy=refusing_proxy, lookup=False, timezone="Europe/Berlin",
                         locale="de-DE", screen=(1920, 1080))  # fmt: skip
    except Exception as exc:  # noqa: BLE001
        if "Executable doesn't exist" in str(exc):
            pytest.skip("patchright browser not installed")
        raise
    with browser:
        page = browser.pages[0] if browser.pages else browser.new_page()
        rows = {r.name: r.status for r in check._contexts(page)}
    assert rows == {"workers": check.OK, "client hints": check.OK,
                    "accept-language": check.OK, "webrtc policy": check.OK}  # fmt: skip


def test_the_cache_key_changes_when_a_new_version_folder_lands(tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"x")
    (tmp_path / "158.0.8127.108").mkdir()
    before = useragent._build_key(str(exe))
    (tmp_path / "159.0.8154.58").mkdir()  # an update unpacked beside the old version
    after = useragent._build_key(str(exe))
    assert before != after and after.endswith("|159.0.8154.58")


def test_a_channel_is_keyed_on_its_installed_file(tmp_path, monkeypatch):
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows install layout")
    app = tmp_path / "Google" / "Chrome" / "Application"
    app.mkdir(parents=True)
    (app / "chrome.exe").write_bytes(b"x")
    (app / "159.0.8154.58").mkdir()
    for name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    key = useragent.cache_key("chrome", None)
    assert key.startswith(str(app / "chrome.exe")) and key.endswith("|159.0.8154.58")
    assert useragent.cache_key("no-such-channel", None) == "no-such-channel"


def test_a_stale_entry_is_dropped_when_the_running_browser_differs(tmp_path, monkeypatch):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    override = {"userAgentMetadata": {"fullVersion": "158.0.8127.108"}}
    key = useragent.cache_key(None, None)
    useragent._cache_file().write_text(json.dumps({key: override}), encoding="utf-8")
    assert not useragent.forget_if_stale(None, None, override, "158.0.8127.108")
    assert key in json.loads(useragent._cache_file().read_text(encoding="utf-8"))
    assert useragent.forget_if_stale(None, None, override, "159.0.8154.58")
    assert key not in json.loads(useragent._cache_file().read_text(encoding="utf-8"))


def test_program_files_is_found_without_its_variables(tmp_path, monkeypatch):
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows install layout")
    app = tmp_path / "Program Files" / "Google" / "Chrome" / "Application"
    app.mkdir(parents=True)
    (app / "chrome.exe").write_bytes(b"x")
    for name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOMEDRIVE", str(tmp_path).rstrip("\\"))
    assert useragent.channel_executable("chrome") == str(app / "chrome.exe")


def test_the_running_version_comes_from_devtools_without_a_browser_object():
    class Session:
        def send(self, method):
            assert method == "Browser.getVersion"
            return {"product": "Chrome/159.0.8154.58"}

    class Context:
        browser = None
        pages = ["page"]

        def new_cdp_session(self, page):
            return Session()

    assert useragent.running_version(Context()) == "159.0.8154.58"
    opened = []
    Context.pages, Context.new_page = [], lambda self: opened.append("page")
    assert useragent.running_version(Context()) is None
    assert opened == []  # it would stay among the person's tabs
