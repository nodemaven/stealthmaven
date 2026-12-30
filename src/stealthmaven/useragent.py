"""A User-Agent without "Headless", everywhere, with the browser's own client hints.

Headless Chrome names itself `HeadlessChrome` in every User-Agent it sends. Two ways
to rename it, and neither is enough alone:

- the `--user-agent` switch reaches every context, service workers included, but
  leaves the high-entropy client hints (`platformVersion`, `fullVersionList`) empty;
- a DevTools override keeps the hints but never reaches a service worker.

So both: the switch carries the name everywhere, and each page - with its workers
and frames - gets the browser's real client hints over DevTools before it runs.
The real values are read once per browser build from a headless start on a local
page and kept in stealthmaven's home folder.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import tempfile
import threading
from pathlib import Path

from . import profiles

READ = """async () => {
  const d = navigator.userAgentData;
  const he = await d.getHighEntropyValues(['architecture', 'bitness', 'fullVersionList',
    'model', 'platformVersion', 'uaFullVersion', 'wow64', 'formFactors']);
  return {ua: navigator.userAgent, platform: navigator.platform, brands: d.brands,
          mobile: d.mobile, uaPlatform: d.platform, he};
}"""

_PAGE = b"<!doctype html><title>ua</title>"


def _cache_file() -> Path:
    return profiles.home() / "ua-metadata.json"


#: Where each Chrome or Edge channel installs itself, by platform: a channel has no
#: path of its own, and the cache key needs the file an update replaces.
_CHANNEL_DIRS = {
    "win32": {
        "chrome": r"Google\Chrome\Application\chrome.exe",
        "chrome-beta": r"Google\Chrome Beta\Application\chrome.exe",
        "chrome-dev": r"Google\Chrome Dev\Application\chrome.exe",
        "chrome-canary": r"Google\Chrome SxS\Application\chrome.exe",
        "msedge": r"Microsoft\Edge\Application\msedge.exe",
        "msedge-beta": r"Microsoft\Edge Beta\Application\msedge.exe",
        "msedge-dev": r"Microsoft\Edge Dev\Application\msedge.exe",
        "msedge-canary": r"Microsoft\Edge SxS\Application\msedge.exe",
    },
    "linux": {
        "chrome": "/opt/google/chrome/chrome",
        "chrome-beta": "/opt/google/chrome-beta/chrome",
        "chrome-dev": "/opt/google/chrome-unstable/chrome",
        "msedge": "/opt/microsoft/msedge/msedge",
        "msedge-beta": "/opt/microsoft/msedge-beta/msedge",
        "msedge-dev": "/opt/microsoft/msedge-dev/msedge",
    },
    "darwin": {
        "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "chrome-beta": "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta",
        "chrome-dev": "/Applications/Google Chrome Dev.app/Contents/MacOS/Google Chrome Dev",
        "chrome-canary": (
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary"
        ),
        "msedge": "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    },
}


def channel_executable(channel: str) -> str | None:
    """The installed file for a channel, if it is where the channel puts it."""
    import sys

    platform = "linux" if sys.platform.startswith("linux") else sys.platform
    rel = _CHANNEL_DIRS.get(platform, {}).get(channel)
    if rel is None:
        return None
    if platform != "win32":
        return rel if os.path.exists(rel) else None
    drive = os.environ.get("HOMEDRIVE", "C:")
    roots = [
        os.environ.get("LOCALAPPDATA"),
        # A service started with a stripped environment may lack these two.
        os.environ.get("PROGRAMFILES") or os.path.join(drive + os.sep, "Program Files"),
        os.environ.get("PROGRAMFILES(X86)") or os.path.join(drive + os.sep, "Program Files (x86)"),
    ]
    for root in roots:
        if root and os.path.exists(os.path.join(root, rel)):
            return os.path.join(root, rel)
    return None


def _newest_version_dir(folder: str) -> str:
    """Chrome on Windows unpacks each version into a folder named after it, beside the
    executable; an update adds one."""
    import re

    found = []
    try:
        for name in os.listdir(folder):
            if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", name):
                found.append(tuple(int(x) for x in name.split(".")))
    except OSError:
        return ""
    return ".".join(map(str, max(found))) if found else ""


def _build_key(executable: str) -> str:
    """The executable, its size and time, and the newest version folder beside it: a
    browser update changes the key."""
    try:
        st = os.stat(executable)
    except OSError:
        return executable
    version = _newest_version_dir(os.path.dirname(executable))
    return f"{executable}|{st.st_size}|{int(st.st_mtime)}|{version}"


def cache_key(channel, executable_path) -> str:
    if executable_path:
        return _build_key(executable_path)
    if channel:
        found = channel_executable(channel)
        return _build_key(found) if found else channel
    return "chromium"


def running_version(context) -> str | None:
    """The version of the browser a context runs in: from its Browser object, or over
    DevTools where a persistent context does not expose one. None without a page to ask
    through: one opened for that would stay among the person's tabs."""
    browser = getattr(context, "browser", None)
    if browser is not None:
        return browser.version
    try:
        if not context.pages:
            return None
        product = context.new_cdp_session(context.pages[0]).send("Browser.getVersion")["product"]
        return product.split("/", 1)[-1]
    except Exception:  # noqa: BLE001 - only a staleness hint; never fail a launch on it
        return None


def forget_if_stale(channel, executable_path, override: dict, running_version: str | None) -> bool:
    """Drop the cached entry when the browser that started is not the build it was read
    from (an update the key could not see); the next start reads it again."""
    cached = (override or {}).get("userAgentMetadata", {}).get("fullVersion")
    if not running_version or not cached or running_version == cached:
        return False
    cache = _cache_file()
    try:
        stored = json.loads(cache.read_text(encoding="utf-8"))
        stored.pop(cache_key(channel, executable_path), None)
        cache.write_text(json.dumps(stored, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass
    return True


def override_from(real: dict) -> dict:
    """A `Network.setUserAgentOverride` body: the real values, the name fixed."""
    he = real["he"]
    return {
        "userAgent": real["ua"].replace("HeadlessChrome/", "Chrome/"),
        "platform": real["platform"],
        "userAgentMetadata": {
            "brands": real["brands"],
            "fullVersionList": he.get("fullVersionList", []),
            "fullVersion": he.get("uaFullVersion", ""),
            "platform": real["uaPlatform"],
            "platformVersion": he.get("platformVersion", ""),
            "architecture": he.get("architecture", ""),
            "model": he.get("model", ""),
            "mobile": bool(real["mobile"]),
            "bitness": he.get("bitness", ""),
            "wow64": bool(he.get("wow64", False)),
            "formFactors": he.get("formFactors", []),
        },
    }


class _Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server's name
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(_PAGE)))
        self.end_headers()
        self.wfile.write(_PAGE)

    def log_message(self, *args):
        pass


def read_real(pw, channel, executable_path, proxy) -> dict:
    """The browser's own User-Agent and client hints, from a headless start on a page
    served from 127.0.0.1 (client hints need a secure context; loopback is one, and
    a proxy never sees it). Background requests go through `proxy`."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = tempfile.mkdtemp(prefix="stealthmaven-ua-")
    try:
        context = pw.chromium.launch_persistent_context(
            profile, headless=True, channel=channel, executable_path=executable_path,
            proxy=proxy,
        )  # fmt: skip
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
            return page.evaluate(READ)
        finally:
            context.close()
    finally:
        server.shutdown()
        import shutil

        shutil.rmtree(profile, ignore_errors=True)


def override_for(pw, channel, executable_path, proxy) -> dict:
    """The override for this browser build, from the cache or a fresh read."""
    key = cache_key(channel, executable_path)
    cache = _cache_file()
    try:
        stored = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    if key in stored:
        return stored[key]
    found = override_from(read_real(pw, channel, executable_path, proxy))
    stored[key] = found
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(stored, indent=1), encoding="utf-8")
    except OSError:
        pass  # a read-only home only costs the next start a re-read
    return found


class PageOverride:
    """Puts an override on pages, and through them on their workers and frames,
    before they run. Keeps the DevTools sessions alive for the pages' lifetime."""

    def __init__(self, context, override: dict) -> None:
        self.context = context
        self.override = override
        self._sessions = {}
        self._ids = 0
        self._lock = threading.Lock()

    def install(self, page) -> bool:
        """True when the page got the override now, False when it already had it."""
        key = id(page)
        if key in self._sessions:
            return False
        session = self.context.new_cdp_session(page)
        self._sessions[key] = session
        session.on("Target.attachedToTarget", functools.partial(self._attached, session))
        session.send("Network.setUserAgentOverride", self.override)
        session.send(
            "Target.setAutoAttach",
            {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": False},
        )
        page.on("close", lambda _: self._sessions.pop(key, None))
        return True

    def on_page(self, page) -> None:
        """A page the browser opened itself (a popup, target=_blank): it may have
        loaded before this ran, without the hints - load it again once if so."""
        try:
            # A popup has an opener. A page opened by a script connected over DevTools has
            # none, and a reload would tear it down under that script.
            if self.install(page) and page.opener() and page.url not in ("", "about:blank"):
                page.reload()
        except Exception:  # noqa: BLE001 - a page closed already needs nothing
            pass

    def _attached(self, session, event) -> None:
        sid = event["sessionId"]
        self._send(session, sid, "Network.setUserAgentOverride", self.override)
        if event.get("waitingForDebugger"):
            self._send(session, sid, "Runtime.runIfWaitingForDebugger", {})

    def _send(self, session, sid, method, params) -> None:
        with self._lock:
            self._ids += 1
            message = {"id": self._ids, "method": method, "params": params}
        try:
            session.send(
                "Target.sendMessageToTarget", {"sessionId": sid, "message": json.dumps(message)}
            )
        except Exception:  # noqa: BLE001 - a worker that already ended
            pass
