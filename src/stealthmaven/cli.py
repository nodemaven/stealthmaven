"""stealthmaven command line."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__, brand, geo, profiles
from .browser import launch
from .identity import build
from .proxy import NODEMAVEN_MCP_SESSION_TAG, new_session_id, pick_source
from .relay import Relay


def _identity_line(ident) -> str:
    where = f"{ident.exit.country}, {ident.exit.city or '?'}" if ident.exit else "not looked up"
    return (
        f"exit: {where} | timezone {ident.timezone or 'system'} | "
        f"languages {','.join(ident.languages)}"
    )


def _proxy_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--proxy", help="proxy URL, {session} where the session id goes")
    p.add_argument("--country", help="NodeMaven exit country, e.g. us")


def _engine_option(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--engine",
        choices=["patchright", "camoufox"],
        default="patchright",
        help="patchright (Chromium, default) or camoufox (Firefox)",
    )


def _screen_option(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--screen",
        default="auto",
        help='Chromium screen: "auto" (default; headless with 1920x1080 where there is no '
        'desktop), "WxH", or "off"',
    )


def _screen(value: str):
    return None if value == "off" else value


def _cmd_open(a) -> int:
    print(brand.banner(), file=sys.stderr)
    with launch(
        proxy=a.proxy,
        country=a.country,
        profile=a.profile,
        timezone=a.timezone,
        locale=a.locale,
        lookup=not a.no_lookup,
        headless=a.headless,
        channel=a.channel,
        engine=a.engine,
        screen=_screen(a.screen),
    ) as browser:
        print(_identity_line(browser.identity), file=sys.stderr)
        if browser.screen and not a.headless:
            w, h = browser.screen
            why = "a screen was given" if a.screen != "auto" else "no desktop here"
            print(f"{why}: running headless (no window) with a {w}x{h} screen", file=sys.stderr)
        page = browser.pages[0] if browser.pages else browser.new_page()
        if a.url:
            page.goto(a.url)
        else:
            page.set_content(brand.start_page(browser.identity, browser.proxy, browser.screen))
        stop = "close the browser, or press Ctrl+C, to stop"
        print("press Ctrl+C to stop" if browser.screen else stop, file=sys.stderr)
        try:
            browser.context.wait_for_event("close", timeout=0)
        except KeyboardInterrupt:
            pass
    return 0


def _cmd_serve(a) -> int:
    print(brand.banner(), file=sys.stderr)
    with launch(
        proxy=a.proxy,
        country=a.country,
        profile=a.profile,
        timezone=a.timezone,
        locale=a.locale,
        lookup=not a.no_lookup,
        headless=a.headless,
        channel=a.channel,
        screen=_screen(a.screen),
        cdp_port=a.port,
    ) as browser:
        print(_identity_line(browser.identity), file=sys.stderr)
        print(browser.cdp_endpoint, flush=True)
        print(f"websocket: {browser.cdp_websocket}", file=sys.stderr)
        print("Ctrl+C to stop", file=sys.stderr)
        try:
            browser.context.wait_for_event("close", timeout=0)
        except KeyboardInterrupt:
            pass
    return 0


def _cmd_check(a) -> int:
    from . import check

    if not a.json:
        print(brand.banner(), file=sys.stderr)
    with launch(
        proxy=a.proxy,
        country=a.country,
        profile=a.profile,
        headless=a.headless,
        channel=a.channel,
        engine=a.engine,
        screen=_screen(a.screen),
    ) as browser:
        if not a.json:
            print(_identity_line(browser.identity), file=sys.stderr)
        results = check.run(
            browser,
            progress=None if a.json else lambda name: print(f"  {name}...", file=sys.stderr),
        )
    print(check.to_json(results) if a.json else check.render(results, check.color_ok(sys.stdout)))
    return 1 if check.failed(results) else 0


def _cmd_exit(a) -> int:
    source = pick_source(a.proxy, a.country)
    upstream = source.for_session(new_session_id()) if source else None
    relay = Relay(upstream)
    try:
        found = geo.lookup(relay.start())
    except geo.LookupFailed as exc:
        if relay.refusal:  # the gateway's own status line: 407 wrong password, 402 no traffic
            raise geo.LookupFailed(f"{exc}; the proxy answered: {relay.refusal}") from None
        raise
    finally:
        relay.stop()
    ident = build(found)
    print(json.dumps({
        "country": found.country, "city": found.city, "timezone": found.timezone,
        "languages": ident.languages, "source": found.source,
        "proxy": source.describe() if source else "direct",
    }, indent=2))  # fmt: skip
    return 0


def _cmd_mcp(a) -> int:
    from .mcp import McpServer, Session

    options = {
        "proxy": a.proxy,
        "country": a.country,
        "profile": a.profile,
        "lookup": not a.no_lookup,
        "headless": a.headless,
        "channel": a.channel,
        "engine": a.engine,
        "screen": _screen(a.screen),
        "session_tag": NODEMAVEN_MCP_SESSION_TAG,
    }
    if not a.http:
        from .mcp import claim_stdout

        McpServer(Session(options), stdout=claim_stdout()).serve()
        return 0
    import io
    import os

    from .mcp_http import HttpTransport, announce

    token = os.environ.get("STEALTHMAVEN_MCP_TOKEN")
    if a.allow_host and not token:
        print("refusing: --allow-host exposes the server; set STEALTHMAVEN_MCP_TOKEN",
              file=sys.stderr)  # fmt: skip
        return 2
    print(brand.banner(), file=sys.stderr)
    if not token:
        print(
            "no STEALTHMAVEN_MCP_TOKEN: any program on this machine can drive the browser",
            file=sys.stderr,
        )
    server = McpServer(Session(options), stdout=io.StringIO())  # replies go over HTTP
    HttpTransport(server, allowed_hosts=a.allow_host or (), token=token).serve(
        port=a.port, ready=announce
    )
    return 0


def _cmd_install(a) -> int:
    from . import install

    code = install.run_installer(install.chromium_command(with_deps=a.with_deps))
    if code != 0:
        return code
    if a.camoufox:
        try:
            import camoufox  # noqa: F401
        except ImportError:
            print('the camoufox engine needs: pip install "stealthmaven[camoufox]"',
                  file=sys.stderr)  # fmt: skip
            return 2
        code = install.run_installer(install.camoufox_command())
    return code


def _cmd_profiles(a) -> int:
    if a.delete:
        if not profiles.delete(a.delete):
            print(f"no profile named {a.delete}", file=sys.stderr)
            return 1
        return 0
    for prof in profiles.list_profiles():
        print(prof.name)
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="stealthmaven", description=__doc__)
    p.add_argument("--version", action="version", version=f"stealthmaven {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    o = sub.add_parser("open", help="open a browser with an identity from its exit")
    o.add_argument("url", nargs="?")
    _proxy_options(o)
    o.add_argument("--profile", help="keep the profile under this name")
    o.add_argument("--timezone", help="override the exit's timezone, e.g. Europe/Berlin")
    o.add_argument("--locale", help="override the exit's language, e.g. de-DE")
    o.add_argument("--no-lookup", action="store_true", help="do not ask the exit where it is")
    o.add_argument("--headless", action="store_true", help="no window (easier to detect)")
    o.add_argument("--channel", help="chrome to use the installed Google Chrome")
    _engine_option(o)
    _screen_option(o)
    o.set_defaults(func=_cmd_open)

    s = sub.add_parser("serve", help="start a browser and print its CDP endpoint for other tools")
    _proxy_options(s)
    s.add_argument("--port", type=int, default=0, help="DevTools port on 127.0.0.1 (0: any free)")
    s.add_argument("--profile", help="keep the profile under this name")
    s.add_argument("--timezone", help="override the exit's timezone")
    s.add_argument("--locale", help="override the exit's language")
    s.add_argument("--no-lookup", action="store_true", help="do not ask the exit where it is")
    s.add_argument("--headless", action="store_true", help="no window")
    s.add_argument("--channel", help="chrome to use the installed Google Chrome")
    _screen_option(s)
    s.set_defaults(func=_cmd_serve)

    c = sub.add_parser("check", help="run public bot detectors against this identity")
    _proxy_options(c)
    c.add_argument("--profile", help="check the profile with this name")
    c.add_argument("--headless", action="store_true", help="no window")
    c.add_argument("--channel", help="chrome to use the installed Google Chrome")
    c.add_argument("--json", action="store_true", help="results as JSON")
    _engine_option(c)
    _screen_option(c)
    c.set_defaults(func=_cmd_check)

    e = sub.add_parser("exit", help="show where the exit is and what the browser would say")
    _proxy_options(e)
    e.set_defaults(func=_cmd_exit)

    m = sub.add_parser("mcp", help="MCP server over stdio for AI agents")
    _proxy_options(m)
    m.add_argument("--profile", help="keep the profile under this name")
    m.add_argument("--no-lookup", action="store_true", help="do not ask the exit where it is")
    m.add_argument("--headless", action="store_true", help="no window (easier to detect)")
    m.add_argument("--channel", help="chrome to use the installed Google Chrome")
    _engine_option(m)
    _screen_option(m)
    m.add_argument(
        "--http", action="store_true", help="Streamable HTTP on 127.0.0.1 instead of stdio"
    )
    m.add_argument("--port", type=int, default=8931, help="HTTP port (default 8931)")
    m.add_argument(
        "--allow-host",
        action="append",
        metavar="HOST",
        help="also accept this Host/Origin, e.g. a tunnel's name (needs STEALTHMAVEN_MCP_TOKEN)",
    )
    m.set_defaults(func=_cmd_mcp)

    i = sub.add_parser("install", help="download the browser now rather than on first use")
    i.add_argument(
        "--with-deps", action="store_true", help="also install system libraries (Linux, needs root)"
    )
    i.add_argument("--camoufox", action="store_true", help="also fetch Camoufox (Firefox)")
    i.set_defaults(func=_cmd_install)

    pr = sub.add_parser("profiles", help="list saved profiles, or delete one")
    pr.add_argument("--delete", metavar="NAME")
    pr.set_defaults(func=_cmd_profiles)
    return p


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    try:
        return a.func(a)
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
