"""The runner: launch options offline, and real browsers on a 127.0.0.1 page.

The browser tests use no proxy and no exit lookup, so nothing leaves the machine.
Skipped when patchright's Chromium is not installed.
"""

import os
import select
import socket
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from stealthmaven_desktop.child import launch_options, moved, wait_until_closed
from stealthmaven_desktop.runner import Runner
from stealthmaven_desktop.store import Profile, Store


def test_launch_options_map_engines_proxies_and_fixed_values(monkeypatch):
    monkeypatch.setattr("stealthmaven_desktop.child.at_a_screen", lambda: False)
    p = Profile(name="a", country="de")
    assert launch_options(p) == {
        "profile": p.id,
        "lookup": True,
        "engine": "patchright",
        "country": "de",
    }
    chrome = launch_options(Profile(name="b", engine="chrome", timezone="Asia/Tokyo"))
    assert chrome["channel"] == "chrome" and chrome["timezone"] == "Asia/Tokyo"
    fox = launch_options(Profile(name="c", engine="camoufox"))
    assert fox["engine"] == "camoufox" and "cdp_port" not in fox


def test_a_custom_proxy_gets_its_password_back_only_at_launch():
    p = Profile(name="d", proxy_kind="custom", proxy_url="http://user@proxy.example:8080")
    assert launch_options(p, "pw")["proxy"] == "http://user:pw@proxy.example:8080"
    assert "country" not in launch_options(p, "pw")


def test_socks5_starts_without_an_exit_lookup():
    p = Profile(name="s", proxy_kind="custom", proxy_url="socks5://h:1", timezone="Asia/Tokyo")
    assert launch_options(p)["lookup"] is False


def test_moved_compares_the_exit_with_the_pinned_country():
    p = Profile(name="e", pinned_country="us")
    assert moved(p, "de") and not moved(p, "us") and not moved(p, "US")
    assert not moved(Profile(name="f"), "de")
    assert not moved(p, None)
    chosen = Profile(name="g", country="us")
    assert moved(chosen, "pl") and not moved(chosen, "us")
    chosen.pinned_country = "pl"  # accepted by the person
    assert moved(chosen, "us") and not moved(chosen, "pl")


PAGE = b"<!doctype html><title>t</title><p>ok</p>"


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


@pytest.fixture
def page_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


def _timezone_over_cdp(ws: str, url: str) -> str:
    from patchright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(ws)
        context = browser.contexts[0]
        page = context.new_page()
        page.goto(url)
        zone = page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
        page.close()
        return zone


def test_two_profiles_run_at_once_each_with_its_own_timezone(tmp_path, page_url, monkeypatch):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    store = Store(tmp_path)
    tokyo = store.add(Profile(name="tokyo", proxy_kind="none", timezone="Asia/Tokyo"))
    lima = store.add(Profile(name="lima", proxy_kind="none", timezone="America/Lima"))
    runner = Runner(store, lookup=False)
    try:
        first = runner.start(tokyo.id, cdp=True)
        if first["state"] == "failed" and "install" in first.get("error", "").lower():
            pytest.skip(first["error"][:80])
        assert first["state"] == "running", first
        second = runner.start(lima.id, cdp=True)
        assert second["state"] == "running", second
        with pytest.raises(RuntimeError, match="already running"):
            runner.start(tokyo.id)
        assert _timezone_over_cdp(first["cdp_ws"] or first["cdp"], page_url) == "Asia/Tokyo"
        assert _timezone_over_cdp(second["cdp_ws"] or second["cdp"], page_url) == "America/Lima"
    finally:
        runner.stop(tokyo.id)
        runner.stop(lima.id)
    assert runner.status(tokyo.id) == {"state": "stopped"}
    assert not (store.profile_dir(lima.id) / "running.lock").exists()


class _Socks5(socketserver.BaseRequestHandler):
    """Enough of SOCKS5 for a browser: no login, CONNECT, then bytes both ways."""

    asked: list[str] = []

    def _read(self, n):
        data = b""
        while len(data) < n:
            data += self.request.recv(n - len(data)) or b"\0" * n
        return data

    def handle(self):
        self._read(self._read(2)[1])
        self.request.sendall(b"\x05\x00")
        kind = self._read(4)[3]
        host = self._read(self._read(1)[0] if kind == 3 else 4)
        port = int.from_bytes(self._read(2), "big")
        name = host.decode() if kind == 3 else socket.inet_ntoa(host)
        self.asked.append(f"{name}:{port}")
        if name != "127.0.0.1":  # the browser's own requests stay on this machine
            return
        with socket.create_connection((name, port)) as there:
            self.request.sendall(b"\x05\x00\x00\x01" + b"\0" * 6)
            pair = {self.request: there, there: self.request}
            while True:
                for ready in select.select(list(pair), [], [], 10)[0]:
                    data = ready.recv(65536)
                    if not data:
                        return
                    pair[ready].sendall(data)


def test_a_profile_on_a_socks5_proxy_loads_a_page_through_it(tmp_path, page_url, monkeypatch):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    proxy = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Socks5)
    proxy.daemon_threads = True
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    store = Store(tmp_path)
    p = store.add(
        Profile(
            name="s",
            proxy_kind="custom",
            proxy_url=f"socks5://127.0.0.1:{proxy.server_address[1]}",
            timezone="Asia/Tokyo",
            locale="ja-JP",
        )
    )
    runner = Runner(store)
    try:
        state = runner.start(p.id, cdp=True)
        assert state["state"] == "running", state
        assert _timezone_over_cdp(state["cdp_ws"], page_url) == "Asia/Tokyo"
        assert page_url.split("/")[2] in _Socks5.asked
    finally:
        runner.stop(p.id)
        proxy.shutdown()


def test_queued_cookies_reach_the_page_at_start(tmp_path, page_url, monkeypatch):
    from patchright.sync_api import sync_playwright

    from stealthmaven_desktop import cookies

    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    store = Store(tmp_path)
    p = store.add(Profile(name="c", proxy_kind="none", timezone="UTC"))
    cookies.queue(
        store.profile_dir(p.id), cookies.parse("127.0.0.1\tFALSE\t/\tFALSE\t0\tsid\tabc\n")
    )
    runner = Runner(store, lookup=False)
    try:
        state = runner.start(p.id, cdp=True)
        assert state["state"] == "running" and state["cookies_imported"] == 1, state
        with sync_playwright() as pw:
            page = (
                pw.chromium.connect_over_cdp(state["cdp_ws"] or state["cdp"]).contexts[0].new_page()
            )
            page.goto(page_url)
            assert "sid=abc" in page.evaluate("document.cookie")
    finally:
        runner.stop(p.id)
    assert not (store.profile_dir(p.id) / "pending-cookies.json").exists()


def test_a_second_script_can_connect_after_the_first_one_left(tmp_path, page_url, monkeypatch):
    from patchright.sync_api import sync_playwright

    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    store = Store(tmp_path)
    p = store.add(Profile(name="again", proxy_kind="none", timezone="UTC"))
    runner = Runner(store, lookup=False)
    try:
        ws = runner.start(p.id, cdp=True)["cdp_ws"]
        for _ in range(3):
            with sync_playwright() as pw:
                context = pw.chromium.connect_over_cdp(ws).contexts[0]
                for _ in range(3):
                    page = context.new_page()
                    page.goto(page_url, timeout=8000)
                    page.close()
    finally:
        runner.stop(p.id)


@pytest.mark.parametrize("engine", ["patchright", "playwright"])
def test_the_wait_goes_on_over_a_timeout_of_either_engine(tmp_path, engine):
    timeout = type("TimeoutError", (Exception,), {"__module__": engine})
    answers = [timeout("500ms"), timeout("500ms"), "closed"]

    class Context:
        def wait_for_event(self, name, timeout):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer

    wait_until_closed(Context(), tmp_path / "stop")
    assert answers == []


def test_a_start_waits_for_the_last_browser_to_be_gone(tmp_path):
    from patchright.sync_api import sync_playwright

    store = Store(tmp_path)
    profile = store.add(Profile(name="a", proxy_kind="none", timezone="Asia/Tokyo"))
    runner, said = Runner(store, lookup=False), []
    with sync_playwright() as p:
        folder = str(store.user_data(profile.id))
        last = p.chromium.launch_persistent_context(folder, channel="chromium")
        start = threading.Thread(target=lambda: said.append(runner.start(profile.id)))
        start.start()
        log, deadline = store.profile_dir(profile.id) / "child.log", time.monotonic() + 60
        while "still open" not in (log.read_text() if log.exists() else ""):
            assert start.is_alive() and time.monotonic() < deadline, said
            time.sleep(0.2)
        last.close()
        start.join(60)
    runner.stop(profile.id)
    assert said[0]["state"] == "running", said


def test_a_failure_that_was_forgotten_meanwhile_is_not_kept(tmp_path, monkeypatch):
    store = Store(tmp_path)
    profile = store.add(Profile(name="a", proxy_kind="none"))
    runner = Runner(store)

    def start(pid, *_):
        runner._paths(pid)[0].unlink()
        if forget:
            runner.forget(pid)
        return {"state": "failed", "error": "x"}

    monkeypatch.setattr(runner, "_start", start)
    for forget in (True, False):
        runner.start(profile.id)
        assert ("reason" in runner.status(profile.id)) is not forget


def test_the_wait_for_a_closing_browser_begins_when_it_is_met(monkeypatch):
    from stealthmaven_desktop import child

    now, said = [0.0], ["exitCode=21, signal=null", "exitCode=0, signal=null", ""]
    monkeypatch.setattr(child.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(child.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))

    def launch():
        now[0] += 0 if len(said) < 3 else child.CLOSING * 5  # a browser download
        if words := said.pop(0):
            raise RuntimeError(words)
        return "up"

    assert child._launch(launch, {}) == "up"
    said[:] = ["ProcessSingleton"] * 99
    with pytest.raises(RuntimeError):
        child._launch(launch, {})
    assert len(said) > 80
    said[:] = ["exitCode=1, signal=null", ""]
    with pytest.raises(RuntimeError):
        child._launch(launch, {})
    assert said == [""]  # another failure is not waited out


def test_an_open_browser_saves_its_cookies_and_is_known_by_them(tmp_path, monkeypatch):
    from stealthmaven_desktop import cookies

    # On these two the browsers are under the home this test replaces.
    kept = {"linux": ".cache/ms-playwright", "darwin": "Library/Caches/ms-playwright"}
    if sys.platform in kept and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / kept[sys.platform]))
    home = tmp_path / "home"
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    store = Store(tmp_path / "root")
    p = store.add(Profile(name="c", proxy_kind="none", timezone="UTC"))
    folder = store.profile_dir(p.id)
    line = "#HttpOnly_127.0.0.1\tFALSE\t/\tFALSE\t1999999999\tsid\t0123456789abcdef\n"
    cookies.queue(folder, cookies.parse(line))
    runner = Runner(store, lookup=False)
    try:
        first = runner.start(p.id)
        if first["state"] == "failed" and "install" in first.get("error", "").lower():
            pytest.skip(first["error"][:80])
        assert first["state"] == "running", first
        said = runner.export_cookies(p.id)
        saved = cookies.parse(Path(said["file"]).read_text(encoding="utf-8"))
        assert Path(said["file"]).parent == home / "Downloads"
        assert said["count"] == 1
        assert (saved[0]["name"], saved[0]["value"]) == ("sid", "0123456789abcdef")
    finally:
        runner.stop(p.id)
    assert cookies.known(folder).keys() == cookies.marks(saved).keys()
