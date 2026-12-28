"""One running profile: `python -m stealthmaven_desktop.child --root R --profile ID`.

Started by the runner, one process per profile, so a browser crash takes down
that profile only. Secrets arrive in the environment, never on the command line:
NODEMAVEN_LOGIN / NODEMAVEN_PASSWORD for the gateway, SMD_PROXY_PASSWORD for a
custom proxy. Writes `status.json` in the profile folder once the browser is up
and removes it, with the lock, on the way out.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .cookies import take as take_cookies
from .store import Profile, Store

#: Exit codes the runner turns into messages.
EXIT_MOVED = 3
EXIT_FAILED = 4


def launch_options(profile: Profile, proxy_password: str = "", lookup: bool = True) -> dict:
    """Arguments for `stealthmaven.launch` for this profile (without secrets in the
    environment, which the caller sets)."""
    options: dict = {"profile": profile.id, "lookup": lookup}
    if profile.engine == "camoufox":
        options["engine"] = "camoufox"
    else:
        options["engine"] = "patchright"
        options["cdp_port"] = 0
        if profile.engine == "chrome":
            options["channel"] = "chrome"
    if profile.proxy_kind == "nodemaven" and profile.country:
        options["country"] = profile.country
    if profile.proxy_kind == "custom":
        parts = urlsplit(profile.proxy_url)
        netloc = parts.netloc
        if proxy_password and parts.username:
            netloc = netloc.replace(f"{parts.username}@", f"{parts.username}:{proxy_password}@", 1)
        options["proxy"] = urlunsplit((parts.scheme, netloc, parts.path, "", ""))
        if parts.scheme == "socks5":
            options["lookup"] = False  # the lookup speaks HTTP to the proxy
    if profile.timezone:
        options["timezone"] = profile.timezone
    if profile.locale:
        options["locale"] = profile.locale
    return options


def moved(profile: Profile, country: str | None) -> bool:
    """Whether the exit left the country the profile was pinned to."""
    return bool(profile.pinned_country and country and country.lower() != profile.pinned_country)


def _launch(launch, options: dict, attempts: int = 3, pause: float = 2.0):
    """`launch`, asked again when the exit did not answer: a residential exit can be away
    for a moment. The session stays the same, so the profile keeps its exit. A refusal that
    will not pass by itself (407 wrong login, 402 no traffic) is not repeated."""
    from stealthmaven.geo import LookupFailed

    for attempt in range(1, attempts + 1):
        try:
            return launch(**options)
        except LookupFailed as exc:
            if attempt == attempts or any(code in str(exc) for code in (" 407", " 402")):
                raise
            time.sleep(pause)


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def leave_client_pages_alone(browser) -> None:
    """Stop stealthmaven reloading pages that a script opened over CDP.

    On a machine with no screen it loads every page it did not open itself once more, to
    give it client hints. That is meant for popups; under a connected script it tears down
    the page the script is working in. A popup has an opener, a script's page has none."""
    override = browser._override
    if override is None:
        return

    def on_page(page):
        try:
            if override.install(page) and page.opener() and page.url not in ("", "about:blank"):
                page.reload()
        except Exception:  # noqa: BLE001 - a page closed already needs nothing
            pass

    browser.context.remove_listener("page", override.on_page)
    browser.context.on("page", on_page)


def wait_until_closed(context, stop: Path, step_ms: int = 500) -> None:
    """Return when the browser is closed or `stop` appears.

    The wait has to go through the driver: a plain sleep leaves its messages unread, and
    once they pile up the browser stops loading pages for everyone connected to it."""
    while not stop.exists():
        try:
            context.wait_for_event("close", timeout=step_ms)
            return
        except Exception as exc:  # noqa: BLE001
            # Chromium comes from patchright and Firefox from playwright, each with a
            # TimeoutError of its own. Anything else means the browser went away.
            if type(exc).__name__ != "TimeoutError":
                return


def run(root: Path, profile_id: str, lookup: bool = True) -> int:
    store = Store(root)
    profile = store.get(profile_id)
    folder = store.profile_dir(profile_id)
    status, stop = folder / "status.json", folder / "stop"
    stop.unlink(missing_ok=True)
    os.environ["STEALTHMAVEN_HOME"] = str(root)
    os.environ.pop("STEALTHMAVEN_PROXY", None)

    from stealthmaven import launch

    options = launch_options(profile, os.environ.pop("SMD_PROXY_PASSWORD", ""), lookup)
    try:
        browser = _launch(launch, options)
    except Exception as exc:  # noqa: BLE001 - the message goes back to the window
        _write(status, {"state": "failed", "error": str(exc)[:500]})
        return EXIT_FAILED
    with browser:
        leave_client_pages_alone(browser)
        ident = browser.identity
        exit_ = ident.exit
        country = exit_.country.lower() if exit_ else None
        if moved(profile, country):
            _write(
                status,
                {
                    "state": "moved",
                    "error": f"the exit is in {country}, the profile is pinned to "
                    f"{profile.pinned_country}; pick a new exit or change the country",
                },
            )
            return EXIT_MOVED
        profile = store.get(profile_id)  # it may have been edited while the browser started
        if country and not profile.pinned_country:
            profile.pinned_country = country
            profile.pinned_timezone = ident.timezone or ""
            profile.pinned_locale = ident.locale
        profile.last_used = time.time()
        store.update(profile)
        imported, cookie_error = 0, None
        queued = take_cookies(folder)
        if queued:
            try:
                browser.context.add_cookies(queued)
                imported = len(queued)
            except Exception as exc:  # noqa: BLE001 - reported, the browser keeps running
                cookie_error = f"cookie import failed: {str(exc)[:200]}"
        _write(
            status,
            {
                "state": "running",
                "pid": os.getpid(),
                "cdp": browser.cdp_endpoint,
                "cdp_ws": browser.cdp_websocket,
                "timezone": ident.timezone,
                "locale": ident.locale,
                "exit_country": country,
                "started": time.time(),
                "cookies_imported": imported,
                **({"error": cookie_error} if cookie_error else {}),
            },
        )
        wait_until_closed(browser.context, stop)
    status.unlink(missing_ok=True)
    stop.unlink(missing_ok=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stealthmaven_desktop.child")
    parser.add_argument("--root", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--no-lookup", action="store_true", help=argparse.SUPPRESS)
    a = parser.parse_args(argv)
    root = Path(a.root)
    lock = Store(root).profile_dir(a.profile) / "running.lock"
    try:
        return run(root, a.profile, lookup=not a.no_lookup)
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
