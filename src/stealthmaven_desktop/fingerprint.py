"""Whether what a profile's browser says about itself agrees, before its site is opened.

A page is served from 127.0.0.1 into a frame of a blank tab, where it leaves no line in the
browser's history. It reads what a site can read, in the page and in its workers, and sends it
back here together with the headers of its own request. A difference between them, or between
the time zone and the IP's place, is what a site takes for a browser that pretends.

What cannot be read there: the detailed client hints and service workers, which exist only in a
page that is not inside a blank one. `stealthmaven check` reads those.
"""

from __future__ import annotations

import json
import re
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from stealthmaven.check import FAIL, header_languages, judge_bare_candidates

#: How long the page may take, in seconds. After that the profile counts as not checked. The
#: first WebRTC connection of a Chromium takes over two of them.
TIMEOUT = 10.0
#: The same for Firefox: the ad blocker inside Camoufox holds every request, the site's too,
#: until it has read its lists.
TIMEOUT_FIREFOX = 20.0
#: The addresses of a tab with nothing in it.
BLANK = ("", "about:blank")
#: The largest answer the page is expected to send, in bytes.
_LARGEST = 100_000

_READ = """const read = async () => {
  const n = navigator;
  let gpu = null;
  try {
    const gl = new OffscreenCanvas(1, 1).getContext('webgl');
    gpu = gl.getParameter(gl.getExtension('WEBGL_debug_renderer_info').UNMASKED_RENDERER_WEBGL);
  } catch (e) {}
  return {timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, languages: [...n.languages],
          ua: n.userAgent, platform: n.platform, cores: n.hardwareConcurrency, gpu};
};
"""
_WORKERS = {
    "worker.js": _READ + "read().then(postMessage);",
    "shared.js": _READ + "onconnect = e => read().then(v => e.ports[0].postMessage(v));",
}
_PAGE = """<!doctype html><script>
%(read)s
// The two clocks in winter and in summer: many names stand for one time.
const clock = zone => [0, 6].map(month => new Intl.DateTimeFormat('en', {timeZone: zone,
  timeZoneName: 'longOffset'}).formatToParts(new Date(new Date().getFullYear(), month, 15))
  .find(p => p.type === 'timeZoneName').value).join();
const within = p =>
  Promise.race([p, new Promise(r => setTimeout(r, %(wait)d, null))]).catch(() => null);
(async () => {
  const zone = %(zone)s, out = {page: await read(), webdriver: navigator.webdriver};
  try { out.samePlace = zone ? clock(zone) === clock(undefined) : null; }
  catch (e) { out.samePlace = null; }
  const ice = async () => {
    const pc = new RTCPeerConnection(), found = [];
    pc.createDataChannel('x');
    pc.onicecandidate = e => {
      if (e.candidate && e.candidate.candidate) found.push(e.candidate.candidate);
    };
    const done = new Promise(r => { pc.onicegatheringstatechange = () => {
      if (pc.iceGatheringState === 'complete') r(); }; });
    await pc.setLocalDescription(await pc.createOffer());
    await Promise.race([done, new Promise(r => setTimeout(r, 2000))]);
    pc.close();
    return found;
  };
  [out.worker, out.shared] = await Promise.all([
    within(new Promise(r => { new Worker('worker.js').onmessage = e => r(e.data); })),
    within(new Promise(r => { new SharedWorker('shared.js').port.onmessage = e => r(e.data); }))]);
  // After the workers: the first connection stops the page for a while.
  out.candidates = %(webrtc)s ? await ice().catch(() => null) : null;
  await fetch('seen', {method: 'POST', body: JSON.stringify(out)});
})();
</script>"""

_OPEN = """url => { const frame = document.createElement('iframe');
  frame.id = 'check'; frame.style.display = 'none'; frame.src = url;
  document.body.append(frame); }"""
_CLOSE = "() => { const frame = document.getElementById('check'); if (frame) frame.remove(); }"

#: How a page's `navigator.platform` begins on the system its other values name.
_PLATFORMS = {"Windows": "Win", "macOS": "Mac", "Linux": "Linux"}
_SYSTEMS = {"Windows NT": "Windows", "Mac OS X": "macOS", "X11; Linux": "Linux"}


def judge(seen: dict, headers: dict, zone: str = "") -> list[dict]:
    """What does not agree: `what` it is about, and `text` for the person."""
    page = seen["page"]
    workers = [w for w in (seen.get("worker"), seen.get("shared")) if w]
    found = []

    def clash(what: str, text: str) -> None:
        found.append({"what": what, "text": text})

    def differs(field: str) -> bool:
        return any(w.get(field) != page.get(field) for w in workers)

    if seen.get("samePlace") is False:
        clash("timezone", f"The time zone is {page['timezone']}, but the IP is in {zone}")
    elif differs("timezone"):
        clash("timezone", "The time zone is not the same in all parts of a page")
    if differs("languages") or _languages_differ(page, headers):
        clash("languages", "The languages are not the same in all parts of a page and its requests")
    agent = _agent(page["ua"], headers, differs("ua"))
    if agent:
        clash("browser", agent)
    system = _system(page, headers) or (
        "The name of the system is not the same in all parts of a page"
        if differs("platform")
        else ""
    )
    if system:
        clash("system", system)
    if differs("cores") or differs("gpu"):
        clash("hardware", "The hardware is not the same in all parts of a page")
    return found + _leaks(seen)


def _leaks(seen: dict) -> list[dict]:
    """What a page is told that it should not be."""
    found = []
    if seen.get("webdriver"):
        text = "Pages are told that a program controls the browser"
        found.append({"what": "automation", "text": text})
    if judge_bare_candidates(seen.get("candidates")).status == FAIL:
        found.append({"what": "webrtc", "text": "WebRTC shows an address of this computer"})
    return found


def _languages_differ(page: dict, headers: dict) -> bool:
    asked = headers.get("Accept-Language")
    return asked is not None and header_languages(asked) != page["languages"]


def _agent(ua: str, headers: dict, differs: bool) -> str:
    if differs or headers.get("User-Agent") != ua:
        return "The name of the browser is not the same in all parts of a page and its requests"
    brands = headers.get("Sec-CH-UA") or ""
    if "Headless" in ua or "Headless" in brands:
        return "The browser says that it runs without a window"
    said = re.search(r"Chrome/(\d+)", ua)
    for hinted in re.findall(r'"(?:Chromium|Google Chrome)";v="(\d+)"', brands):
        if said and said[1] != hinted:
            return f"The browser says that it is version {said[1]} and version {hinted}"
    return ""


def _system(page: dict, headers: dict) -> str:
    named = next((name for words, name in _SYSTEMS.items() if words in page["ua"]), None)
    hinted = (headers.get("Sec-CH-UA-Platform") or "").strip('"')
    if named and hinted and hinted != named:
        return f"The browser says that it runs on {named} and on {hinted}"
    if named and not page["platform"].startswith(_PLATFORMS[named]):
        return f"The browser says that it runs on {named} and on {page['platform']}"
    return ""


class _Server(ThreadingHTTPServer):
    """Serves the page once under a path nobody else knows, and takes its answer."""

    daemon_threads = True

    def __init__(self, zone: str, webrtc: bool, wait: float):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.path = f"/{secrets.token_urlsafe(16)}/"
        self.url = f"http://127.0.0.1:{self.server_address[1]}{self.path}"
        page = _PAGE % {
            "read": _READ,
            "zone": json.dumps(zone).replace("<", "\\u003c"),
            "webrtc": json.dumps(webrtc),
            "wait": wait * 1000,
        }
        self.files = {"": (page, "text/html")}
        self.files.update({k: (v, "text/javascript") for k, v in _WORKERS.items()})
        self.headers: dict = {}
        self.seen: dict | None = None

    def handle_error(self, request, client_address) -> None:
        pass  # a tab that was closed meanwhile


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *args):
        pass

    def _file(self) -> str | None:
        path = self.server.path
        return self.path[len(path) :] if self.path.startswith(path) else None

    def _send(self, status: int, body: bytes = b"", kind: str = "text/plain") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - http.server's name
        name = self._file()
        if name not in self.server.files:
            return self._send(404)
        if not name:
            self.server.headers = {
                k: self.headers.get(k)
                for k in ("User-Agent", "Accept-Language", "Sec-CH-UA", "Sec-CH-UA-Platform")
            }
        text, kind = self.server.files[name]
        self._send(200, text.encode(), f"{kind}; charset=utf-8")

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        if self._file() != "seen" or not 0 < size <= _LARGEST:
            return self._send(404)
        try:
            said = json.loads(self.rfile.read(size))
        except ValueError:
            return self._send(400)
        if isinstance(said, dict) and isinstance(said.get("page"), dict):
            self.server.seen = said
        self._send(204)


def _blank(context, chromium: bool) -> tuple:
    """A blank tab, and whether it was opened for this. The person's own are not touched:
    after a start with the last tabs restored there may be none."""
    for page in context.pages:
        if page.url in BLANK:
            return page, False
    if not chromium or not context.pages:
        return context.new_page(), True
    session = context.new_cdp_session(context.pages[0])
    try:
        with context.expect_page(timeout=TIMEOUT * 1000) as opened:
            session.send("Target.createTarget", {"url": "about:blank", "background": True})
        return opened.value, True
    finally:
        session.detach()


def check(
    context,
    zone: str = "",
    *,
    chromium: bool = True,
    webrtc: bool = True,
    timeout: float | None = None,
) -> dict | None:
    """What the browser says of itself, compared with the time zone of its IP's place: `at`,
    `clashes`, `place` for whether the time was compared and `webrtc` for whether that was
    read. None when it did not say all of it, unless what it said already does not agree."""
    if timeout is None:
        timeout = TIMEOUT if chromium else TIMEOUT_FIREFOX
    server = _Server(zone, webrtc, wait=timeout / 2)  # half of it for the workers
    Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    page, ours = None, False
    try:
        page, ours = _blank(context, chromium)
        page.evaluate(_OPEN, server.url)
        deadline = time.monotonic() + timeout
        while server.seen is None and time.monotonic() < deadline:
            if page.url not in BLANK:  # the person went somewhere in it
                return None
            page.wait_for_timeout(25)  # through the driver, which has messages to read
        seen = server.seen
        if seen is None:
            return None
        clashes = judge(seen, server.headers, zone)
        read = seen.get("candidates") is not None
        whole = seen.get("worker") and seen.get("shared") and (read or not webrtc)
        if not whole and not clashes:
            return None
        place = seen.get("samePlace") is not None
        return {"at": time.time(), "clashes": clashes, "place": place, "webrtc": read}
    except Exception as exc:  # noqa: BLE001 - no reason to take the browser away
        print(f"fingerprint not checked: {type(exc).__name__}", file=sys.stderr)
        return None
    finally:
        _leave(page, ours)
        server.shutdown()
        server.server_close()


def _leave(page, ours: bool) -> None:
    try:
        if page and ours:
            page.close()
        elif page:
            page.evaluate(_CLOSE)
    except Exception:  # noqa: BLE001 - the tab is gone, or somewhere else by now
        pass
