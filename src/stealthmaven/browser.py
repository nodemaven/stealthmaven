"""Start Chromium through patchright with an identity that matches its exit.

    from stealthmaven import launch

    with launch(country="us") as browser:      # NodeMaven login from the environment
        page = browser.new_page()               # an ordinary Playwright page
        page.goto("https://example.com")

`launch()` returns a `Browser`: the patchright `BrowserContext` underneath, with
the identity it was given and the traffic it used. Anything a `BrowserContext`
has, a `Browser` has too.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from . import geo, identity, install, profiles, useragent
from . import screen as screens
from .proxy import NODEMAVEN_SESSION_TAG, ProxySource, new_session_id, pick_source
from .relay import Relay, explain_failure

#: Switches the identity sets itself, or that replace the browser's own list
#: rather than add to it (Chromium honours only the last `--disable-features`).
_RESERVED = (
    "--disable-features",
    "--enable-features",
    "--lang=",
    "--accept-lang",
    "--force-webrtc-ip-handling-policy",
    "--proxy-server",
    "--proxy-bypass-list",
    "--no-proxy-server",
    "--proxy-pac-url",
    "--proxy-auto-detect",
    "--screen-info",
    "--user-agent",
    "--remote-debugging-port",
    "--remote-debugging-address",
)


class Browser:
    """A running browser: `context` is the patchright `BrowserContext`. `screen`
    is the (width, height) stealthmaven gave it, or None for the machine's own."""

    def __init__(self, context, playwright, relay, ident, temp_dir, describe, screen=None) -> None:
        self.context = context
        self.identity = ident
        self.proxy = describe
        self.screen = screen
        #: With `cdp_port`, where other tools connect: http://127.0.0.1:<port>, and the
        #: browser's WebSocket URL. None otherwise.
        self.cdp_endpoint: str | None = None
        self.cdp_websocket: str | None = None
        self._pw = playwright
        self._relay = relay
        self._temp = temp_dir
        self._override = None

    def __getattr__(self, name):
        return getattr(self.context, name)

    def new_page(self):
        page = self.context.new_page()
        if self._override is not None:
            self._override.install(page)
        return page

    def _use_override(self, override: dict) -> None:
        """Client hints for every page: the ones open now, the ones `new_page` makes,
        and the ones the browser opens itself (popups, target=_blank)."""
        self._override = useragent.PageOverride(self.context, override)
        for page in self.context.pages:
            self._override.install(page)
        self.context.on("page", self._override.on_page)

    @property
    def local_ports(self) -> list[int]:
        """Ports this browser and its relay listen on, on 127.0.0.1."""
        ends = [self.cdp_endpoint, self._relay.url if self._relay else None]
        return [urlsplit(end).port for end in ends if end]

    def traffic(self) -> dict:
        """Bytes through the proxy so far, both ways, and per target host."""
        if self._relay is None:
            return {}
        return {
            "bytes_up": self._relay.bytes_up,
            "bytes_down": self._relay.bytes_down,
            "blocked": self._relay.blocked,
            "hosts": self._relay.hosts(),
        }

    def close(self) -> None:
        try:
            if self.context is not None:
                self.context.close()
        finally:
            self.context = None
            try:
                if self._pw is not None:
                    self._pw.stop()
            finally:
                self._pw = None
                if self._relay is not None:
                    self._relay.stop()
                if self._temp:
                    shutil.rmtree(self._temp, ignore_errors=True)
                    self._temp = None

    def __enter__(self) -> Browser:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def check_args(args) -> list[str]:
    for arg in args:
        if arg.startswith(_RESERVED):
            raise ValueError(
                f"{arg.split('=', 1)[0]} is set by stealthmaven or would replace the "
                "browser's own list; not accepted"
            )
    return list(args)


#: An extension that adds Google's network speech voices, which Google Chrome lists
#: and Chromium builds do not. It speaks through the browser's own speech API, so a
#: page sees ordinary voices; nothing is injected into the page.
VOICES_EXTENSION = Path(__file__).parent / "assets" / "voices"

_EXTENSION_SWITCHES = ("--load-extension=", "--disable-extensions-except=")


_VOICES_MANIFEST = json.loads((VOICES_EXTENSION / "manifest.json").read_text(encoding="ascii"))
_VOICES_WORKER = "/" + _VOICES_MANIFEST["background"]["service_worker"]
_VOICES_COUNT = len(_VOICES_MANIFEST["tts_engine"]["voices"])
_COUNT_OWN_VOICES = """() => new Promise(done => chrome.tts.getVoices(
  voices => done(voices.filter(v => v.extensionId === chrome.runtime.id).length)))"""


def wait_for_voices(context, timeout: float = 20.0) -> None:
    """Return once the browser lists the extension's voices. A page that asks for
    voices before the browser has registered them keeps the shorter list until it
    is reloaded, and the first page is opened right after launch. That takes about a
    second, and up to ten on a busy computer."""
    from patchright.sync_api import Error
    from patchright.sync_api import TimeoutError as NotYet

    deadline = time.monotonic() + timeout

    def ours(worker) -> bool:
        return worker.url.startswith("chrome-extension://") and worker.url.endswith(_VOICES_WORKER)

    try:
        # The list is read again and again: the event can be missed.
        while (worker := next(filter(ours, context.service_workers), None)) is None:
            left = (deadline - time.monotonic()) * 1000
            if left < 1:  # 0 would be no limit to the driver
                raise TimeoutError
            with contextlib.suppress(NotYet):
                context.wait_for_event("serviceworker", predicate=ours, timeout=min(250, left))
        while worker.evaluate(_COUNT_OWN_VOICES) < _VOICES_COUNT:
            if time.monotonic() > deadline:
                raise TimeoutError
            time.sleep(0.05)
    except (Error, TimeoutError):
        warnings.warn(
            f"the speech voices were not listed within {timeout:.0f} s; "
            "the first page may see fewer voices than Google Chrome",
            stacklevel=3,
        )


#: Parts of the path of an installed Google Chrome or Microsoft Edge, by system.
_BRANDED = (
    "google/chrome",
    "google chrome.app",
    "google-chrome",
    "microsoft/edge",
    "microsoft edge.app",
    "microsoft-edge",
)


def wants_voices(channel: str | None, executable_path: str | None = None) -> bool:
    """Whether a launch on `channel` gets the voices extension: the bundled
    Chromium (no channel, or "chromium") and other `executable_path` builds do. Google
    Chrome lists these voices itself, and Microsoft Edge lists its own and none of
    Google's, so adding them there would make the list match neither browser."""
    path = str(executable_path or "").replace("\\", "/").lower()
    if any(part in path for part in _BRANDED):
        return False
    return not channel or channel == "chromium"


def with_voices(args: list[str]) -> list[str]:
    """`args` with the voices extension loaded, merged into any extensions the caller
    loads: Chromium reads only the last of each switch, so a second one would drop
    either ours or theirs."""
    paths = [str(VOICES_EXTENSION)]
    rest = []
    for arg in args:
        if arg.startswith(_EXTENSION_SWITCHES):
            paths += [x for x in arg.split("=", 1)[1].split(",") if x and x not in paths]
        else:
            rest.append(arg)
    joined = ",".join(paths)
    return rest + [f"--disable-extensions-except={joined}", f"--load-extension={joined}"]


def _merge(base: dict, extra: dict) -> dict:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


#: NodeMaven blue for the browser's own frame and toolbar (Chrome's "user colour").
#: Only the person at the window sees it: pages cannot read the browser theme, and
#: the colour scheme pages see (light/dark) is left to the system.
THEME_COLOR = 0xFF1153FC
THEME_VARIANT = 3  # vibrant: the tint still shows on a dark system theme


def theme_prefs() -> dict:
    signed = THEME_COLOR - (1 << 32) if THEME_COLOR >= 1 << 31 else THEME_COLOR
    return {"browser": {"theme": {"user_color": signed, "color_variant": THEME_VARIANT}}}


def seed_prefs(user_data: str, prefs: dict) -> None:
    """Merge `prefs` into the profile's `Default/Preferences` before Chromium starts."""
    path = Path(user_data) / "Default" / "Preferences"
    current = {}
    if path.exists():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            current = {}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_merge(current, prefs)), encoding="utf-8")


def _upstream(source: ProxySource | None, session_id: str) -> dict[str, str] | None:
    return source.for_session(session_id) if source else None


def launch(
    *,
    proxy: str | None = None,
    country: str | None = None,
    region: str | None = None,
    city: str | None = None,
    profile: str | None = None,
    timezone: str | None = None,
    locale: str | None = None,
    lookup: bool = True,
    headless: bool = False,
    channel: str | None = None,
    executable_path: str | None = None,
    args=(),
    engine: str = "patchright",
    screen="auto",
    cdp_port: int | None = None,
    session_tag: str = NODEMAVEN_SESSION_TAG,
    sandbox: bool | None = None,
    accept_exit: Callable[[geo.Exit], None] | None = None,
    hide_port: Callable[[int], bool] | None = None,
) -> Browser:
    """Start a browser.

    proxy: a proxy URL, `{session}` where the provider's session id goes. Without
        it, STEALTHMAVEN_PROXY, then NODEMAVEN_LOGIN / NODEMAVEN_PASSWORD; with
        none of them, the machine's own address.
    country: NodeMaven only; another provider takes its country in the URL.
    region, city: NodeMaven only, by its codes, such as "new_york" and "new_york_city". A
        city needs its region, and a region its country. The exit is in or near the city.
    profile: keep the browser's profile under this name; without it the profile
        is temporary and removed on close.
    timezone, locale: override what the exit says.
    lookup: ask the exit where it is (on by default). Off, nothing is aligned
        unless `timezone` and `locale` are given.
    headless: off by default. A headless browser gets the screen below.
    engine: "patchright" (Chromium, the default) or "camoufox" (Firefox with its own
        fingerprint; needs `pip install "stealthmaven[camoufox]"`, and downloads
        its browser on first launch). The proxy, the exit lookup and the identity's
        timezone, languages and place are the same for both.
    screen: Chromium only. "auto" (default): where a window has no desktop to land
        on - a server, a Windows service, or `headless=True` - the browser runs
        headless with a 1920x1080 screen and a taskbar-sized work area, set by
        Chrome itself; on a desktop the real screen is left alone. `(w, h)` or
        "WxH" gives that screen always; None never.
    cdp_port: Chromium only. Also listen for the Chrome DevTools Protocol on
        127.0.0.1 at this port (0 picks a free one), so another tool can drive the
        same browser; `browser.cdp_endpoint` says where. Its client decides how
        visible the automation is: patchright's `connect_over_cdp` keeps it hidden,
        a stock CDP client may not.
    session_tag: NodeMaven only: what every gateway session id starts with, so the
        account's traffic shows what made it: lowercase letters and digits, at most
        24 (ValueError otherwise). A named profile keeps the tag it was made with.
    sandbox: Chromium only. Chromium's own sandbox around page processes. By default on
        Windows and macOS; off on Linux, where it cannot start for root and in many
        containers - pass True there if yours allows it.
    accept_exit: called with the exit once it is known and before the browser starts;
        what it raises ends the launch, so no page is asked through a wrong exit.
    hide_port: called with a port of this machine that a page asks for; True makes it
        look closed. The browser's own DevTools port and proxy port always do.
    """
    extra = _check_engine(engine, channel, args)
    size, port, extra = _chromium_options(engine, screen, headless, cdp_port, extra)
    source = pick_source(proxy, country, session_tag, region, city)
    if source is None:
        warnings.warn(DIRECT_WARNING, NoProxyWarning, stacklevel=2)
    temp_dir = None
    if profile:
        prof = profiles.open_or_create(profile, new_session_id, engine, session_tag)
        session_id, user_data = prof.session_id, str(prof.user_data)
        if source is not None and prof.session_tag != session_tag:
            # The tag is part of the gateway username: the profile's own keeps its exit.
            source = pick_source(proxy, country, prof.session_tag, region, city)
    else:
        session_id = new_session_id()
        temp_dir = user_data = tempfile.mkdtemp(prefix="stealthmaven-")
    relay = None
    try:
        # A temporary profile with a sticky source may take another exit when the
        # first one does not answer; a named profile keeps the exit it was made on.
        retries = LOOKUP_ATTEMPTS if (lookup and not profile and source and source.sticky) else 1
        relay, browser_proxy, found = _open_exit(source, session_id, lookup, retries)
        _before_start(relay, found, accept_exit, port, hide_port)
        ident = identity.build(found, timezone=timezone, locale=locale)
        if engine == "camoufox":
            context, pw = _start_camoufox(
                user_data, browser_proxy, ident, headless, executable_path
            )
        else:
            seed_prefs(user_data, _merge(ident.prefs(), theme_prefs()))
            context, pw, override = _start(
                user_data,
                browser_proxy,
                ident,
                extra,
                headless,
                channel,
                executable_path,
                size,
                sys.platform != "linux" if sandbox is None else sandbox,
            )
    except BaseException:
        if relay is not None:
            relay.stop()
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    describe = source.describe() if source else "direct"
    browser = Browser(context, pw, relay, ident, temp_dir, describe, size)
    if engine != "camoufox" and override:
        browser._use_override(override)
    if port:
        _attach_cdp(browser, port)
    return browser


def _before_start(relay, found, accept_exit, port, hide_port) -> None:
    if found and accept_exit:
        accept_exit(found)
    if relay is not None:
        relay.hide(lambda asked: asked == port or bool(hide_port and hide_port(asked)))


def _chromium_options(engine, screen, headless, cdp_port, extra):
    """The screen, the DevTools port and the switches they add; refused for Camoufox."""
    if engine == "camoufox":
        if screen not in ("auto", None):
            raise ValueError("screen applies to the patchright engine only")
        if cdp_port is not None:
            raise ValueError("cdp_port applies to the patchright engine only")
        return None, None, extra
    size = screens.resolve(screen, headless)
    if size and any(a.startswith("--window-size") for a in extra):
        raise ValueError("--window-size is set from screen; pass screen=None to set it")
    port = None
    if cdp_port is not None:
        port = cdp_port or _free_port()
        extra = extra + [f"--remote-debugging-port={port}"]
    return size, port, extra


def _attach_cdp(browser, port):
    try:
        browser.cdp_websocket = _cdp_websocket(port)
    except BaseException:
        browser.close()
        raise
    browser.cdp_endpoint = f"http://127.0.0.1:{port}"


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _cdp_websocket(port: int, attempts: int = 50) -> str:
    """The browser's DevTools WebSocket URL, asked of Chrome itself on loopback
    (http.client, so no system proxy setting can send it elsewhere)."""
    import http.client
    import time

    last = None
    for _ in range(attempts):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/json/version")
            return json.loads(conn.getresponse().read())["webSocketDebuggerUrl"]
        except (OSError, ValueError, KeyError) as exc:
            last = exc
            time.sleep(0.1)
        finally:
            conn.close()
    raise RuntimeError(f"Chrome did not open its DevTools port {port}: {last}")


ENGINES = ("patchright", "camoufox")
DIRECT_WARNING = (
    "no proxy configured (no proxy=, STEALTHMAVEN_PROXY or NODEMAVEN_LOGIN): the browser "
    "uses this machine's own address"
)


class NoProxyWarning(UserWarning):
    """launch() found no proxy and connects from this machine's own address."""


#: Exits tried for a temporary profile before launch() gives up on the lookup.
LOOKUP_ATTEMPTS = 3


def _open_exit(source, session_id, lookup, attempts):
    """The relay, the browser's proxy and the exit's location. An exit the gateway
    cannot reach fails its lookup; with `attempts` > 1 a new session is tried."""
    for attempt in range(attempts):
        upstream = _upstream(source, session_id if attempt == 0 else new_session_id())
        relay = None
        if upstream is None or urlsplit(upstream["server"]).scheme == "http":
            relay = Relay(upstream)
            browser_proxy = {"server": relay.start()}
        else:
            # The relay speaks HTTP to the upstream; anything else goes straight in.
            browser_proxy = upstream
        try:
            return relay, browser_proxy, (_lookup(browser_proxy, relay) if lookup else None)
        except geo.LookupFailed as exc:
            last = attempt == attempts - 1
            # Before stop(), which ends a CONNECT still waiting on the proxy: that wait
            # is part of the answer. Only once, as the probe in it can take seconds; and
            # in a finally, as the `except BaseException` below does not cover this block.
            try:
                why = explain_failure(relay) if last else None
            finally:
                if relay is not None:
                    relay.stop()
            if last:
                if why:
                    raise geo.LookupFailed(f"{exc}; {why}") from None
                raise
        except BaseException:  # Ctrl+C during the lookup: do not leave the relay running
            if relay is not None:
                relay.stop()
            raise
    raise AssertionError("unreachable")


def _check_engine(engine, channel, args) -> list[str]:
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {', '.join(ENGINES)}, got {engine!r}")
    if engine == "camoufox" and (channel or args):
        raise ValueError("channel and args apply to the patchright engine only")
    return check_args(args)


def _lookup(browser_proxy, relay):
    if relay is None:
        raise RuntimeError(
            "the exit can be looked up only through an HTTP proxy; pass "
            "timezone= and locale= with lookup=False for this one"
        )
    return geo.lookup(browser_proxy["server"])


def camoufox_config(ident) -> dict:
    """Camoufox properties for an identity: the same timezone and place as the
    Chromium engine, and WebRTC candidates that carry the exit's address. Camoufox
    builds the rest of the fingerprint itself."""
    config = {}
    if ident.timezone:
        config["timezone"] = ident.timezone
    if ident.geolocation:
        config["geolocation:latitude"] = ident.geolocation["latitude"]
        config["geolocation:longitude"] = ident.geolocation["longitude"]
        config["geolocation:accuracy"] = ident.geolocation["accuracy"]
    if ident.exit and ident.exit.ip.count(".") == 3:
        config["webrtc:ipv4"] = ident.exit.ip
    return config


#: Firefox preferences for the Camoufox engine.
FIREFOX_PREFS = {
    # Camoufox rewrites the address in a STUN candidate, but the STUN request itself
    # still leaves this machine directly, where a site's own STUN server sees the real
    # address. Proxied traffic only, as on Chromium.
    "media.peerconnection.ice.proxy_only": True,
    "media.peerconnection.ice.proxy_only_if_behind_proxy": True,
    # A fresh Firefox profile downloads its media plugins (Widevine from Google's
    # servers, OpenH264 from Cisco's): 35-50 MiB of proxy traffic per new profile.
    "media.gmp-manager.updateEnabled": False,
}


def browser_env() -> dict[str, str]:
    """This process's environment without the proxy logins: every page process and every
    program opened from the browser would inherit them."""
    secret = ("NODEMAVEN_", "STEALTHMAVEN_PROXY", "IPINFO_TOKEN")
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(secret)}


def _start_camoufox(user_data, browser_proxy, ident, headless, executable_path):
    try:
        from camoufox.sync_api import NewBrowser
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            'the camoufox engine needs: pip install "stealthmaven[camoufox]"'
        ) from exc
    if not executable_path:
        install.ensure_camoufox()
    pw = sync_playwright().start()
    try:
        with warnings.catch_warnings():
            # The place and timezone come from a lookup through this exit, which is
            # what Camoufox's geoip would do, so its advice to pass geoip does not apply.
            warnings.filterwarnings("ignore", message=".*geoip.*")
            context = NewBrowser(
                pw,
                persistent_context=True,
                user_data_dir=user_data,
                headless=headless,
                proxy=browser_proxy,
                config=camoufox_config(ident),
                locale=ident.languages,
                executable_path=executable_path,
                firefox_user_prefs=FIREFOX_PREFS,
                i_know_what_im_doing=True,
                env=browser_env(),
            )
    except BaseException:
        pw.stop()
        raise
    return context, pw


def _start(
    user_data,
    browser_proxy,
    ident,
    extra,
    headless,
    channel,
    executable_path,
    size=None,
    sandbox=False,
):
    from patchright.sync_api import sync_playwright

    pw = sync_playwright().start()
    try:
        override = None
        if not channel and not executable_path:
            install.ensure_chromium(pw.chromium.executable_path)
        if size:
            headless = True
        if headless and not channel and not executable_path:
            # New headless in the full Chrome binary rather than the separate
            # headless shell, which is a different, smaller build.
            executable_path = pw.chromium.executable_path
        if size:
            # The switch names the browser without "Headless" everywhere, service
            # workers included; the browser then puts the real client hints back
            # on each page (useragent.py says why both).
            override = useragent.override_for(pw, channel, executable_path, browser_proxy)
            extra = extra + screens.switches(size) + [f"--user-agent={override['userAgent']}"]
        voices = wants_voices(channel, executable_path)
        if voices:
            extra = with_voices(extra)
        context = pw.chromium.launch_persistent_context(
            user_data_dir=user_data,
            headless=headless,
            channel=channel,
            executable_path=executable_path,
            proxy=browser_proxy,
            no_viewport=True,
            timezone_id=ident.timezone,
            geolocation=ident.geolocation,
            args=ident.launch_args() + extra,
            chromium_sandbox=sandbox,
            env=browser_env(),
        )
        if voices:
            wait_for_voices(context)
        if override is not None:
            running = useragent.running_version(context)
            useragent.forget_if_stale(channel, executable_path, override, running)
    except BaseException:
        pw.stop()
        raise
    return context, pw, override
