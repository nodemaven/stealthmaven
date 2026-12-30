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
import re
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import cookies as cookie_files
from . import copies, exitos, fingerprint
from .cookies import load_into
from .store import Profile, Store

#: Exit codes the runner turns into messages.
EXIT_MOVED = 3
EXIT_FAILED = 4
EXIT_SHARED = 5
#: How often a running browser is noted in the history, in seconds.
BEAT = 300.0
#: How often the fingerprints of a running browser's cookies are renewed, in seconds.
MARKING = 60.0
#: A file by this name asks a running browser for its cookies, and the other one answers.
EXPORT, EXPORTED = "export.json", "exported.json"
#: How long a start waits for the profile's last browser to be gone.
CLOSING = 20.0
#: How a start ends when another Chromium has the profile. It says so in the language of the
#: system, so its exit code counts: 21 is a profile in use, 0 a start handed to that browser.
IN_USE = ("ProcessSingleton", "exitCode=21,", "exitCode=0,")


def at_a_screen() -> bool:
    from stealthmaven import screen

    return screen.resolve("auto", False) is None


class Moved(Exception):
    """The proxy exits in another country than the one the profile is pinned to."""


class Shared(Exception):
    """Another profile of the same site was opened from this IP before."""


def _chromium_options(profile: Profile, cdp: bool) -> dict:
    options: dict = {"engine": "patchright"}
    if cdp:
        options["cdp_port"] = 0
    if profile.engine == "chrome":
        options["channel"] = "chrome"
    if at_a_screen():
        # Tabs come back, and with them the logins sites keep for one session only.
        # Not without a screen: pages there get their client hints page by page, and a
        # tab that loads by itself would go out without them.
        options["args"] = ["--restore-last-session"]
    return options


def launch_options(
    profile: Profile, proxy_password: str = "", lookup: bool = True, cdp: bool = False
) -> dict:
    """Arguments for `stealthmaven.launch` for this profile (without secrets in the
    environment, which the caller sets)."""
    options: dict = {"profile": profile.id, "lookup": lookup}
    if profile.engine == "camoufox":
        options["engine"] = "camoufox"
    else:
        options.update(_chromium_options(profile, cdp))
    options.update(profile.place)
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
    """Whether the exit is in another country than the profile's own."""
    expected = profile.expected_country
    return bool(expected and country and country.lower() != expected)


def _launch(launch, options: dict, attempts: int = 3, pause: float = 2.0):
    """`launch`, asked again when the exit did not answer: a residential exit can be away
    for a moment. The session stays the same, so the profile keeps its exit. A refusal that
    will not pass by itself is not repeated.

    A browser stopped a moment ago may still be closing on a busy computer, and holds the
    profile until it is gone."""
    from stealthmaven.geo import LookupFailed

    attempt, closing = 1, None
    while True:
        wait = pause
        try:
            return launch(**options)
        except LookupFailed as exc:
            if attempt == attempts or exitos.refused(str(exc)):
                raise
            attempt += 1
        except Exception as exc:  # noqa: BLE001 - the driver has no type for it
            if not any(words in str(exc) for words in IN_USE):
                raise
            if closing is None:
                closing = time.monotonic() + CLOSING
                print("the profile's last browser is still open, waiting", file=sys.stderr)
            wait = min(pause, closing - time.monotonic())
            if wait <= 0:
                raise
        time.sleep(wait)


_DOWNLOADS = "{374DE290-123F-4565-9164-39C4925E467B}"  # Windows' name for the folder


def downloads_folder() -> Path:
    """The person's own: it can be moved, and on Linux it has a name in their language."""
    try:
        if sys.platform == "win32":
            import winreg

            where = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, where) as key:
                named = os.path.expandvars(winreg.QueryValueEx(key, _DOWNLOADS)[0])
        else:
            config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
            text = Path(config, "user-dirs.dirs").read_text(encoding="utf-8")
            named = re.search(r'^XDG_DOWNLOAD_DIR="(.+)"', text, re.M)[1]
            named = named.replace("$HOME", str(Path.home()))
        if Path(named).is_absolute():
            return Path(named)
    except (OSError, ValueError, TypeError):
        pass  # nothing is said about it: the usual place
    return Path.home() / "Downloads"


def hand_over(context, chromium: bool) -> None:
    """Give the window back to the person at it. Under a driver a page's question is
    answered Cancel at once and a downloaded file goes to a temporary folder."""
    context.on("dialog", lambda dialog: None)  # with a listener, the dialog stays open
    if chromium:
        session = context.new_cdp_session(context.pages[0] if context.pages else context.new_page())
        session.send("Browser.setDownloadBehavior", {"behavior": "default"})
        session.detach()
        return
    for page in context.pages:
        page.on("download", save_download)
    context.on("page", lambda page: page.on("download", save_download))


def save_download(download) -> None:
    folder = downloads_folder()
    target = cookie_files.free_name(folder, download.suggested_filename)
    try:
        download.save_as(target)
    except Exception as exc:  # noqa: BLE001 - a cancelled download, or a full disk
        print(f"download not saved: {type(exc).__name__}", file=sys.stderr)


def open_site(context, site: str) -> None:
    """Go to the profile's site, unless the last tabs came back."""
    if not site or any(page.url not in ("", "about:blank") for page in context.pages):
        return
    page = context.pages[0] if context.pages else context.new_page()
    try:
        page.goto(f"https://{site}/", wait_until="commit", timeout=15_000)
    except Exception as exc:  # noqa: BLE001 - the page shows it to the person
        print(f"the site did not open: {type(exc).__name__}", file=sys.stderr)


def app_ports(root: Path) -> set[int]:
    """Ports of this app and of every running profile, which pages must not find."""
    found = set()
    for path in [root / "api.json", *(root / "profiles").glob("*/status.json")]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found.update([data.get("port"), *data.get("ports", [])])
    return found - {None}


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def wait_until_closed(context, stop: Path, step_ms: int = 500, beat=lambda: None) -> None:
    """Return when the browser is closed or `stop` appears. `beat` is called every step.

    The wait has to go through the driver: a plain sleep leaves its messages unread, and
    once they pile up the browser stops loading pages for everyone connected to it."""
    while not stop.exists():
        beat()
        try:
            context.wait_for_event("close", timeout=step_ms)
            return
        except Exception as exc:  # noqa: BLE001
            # Chromium comes from patchright and Firefox from playwright, each with a
            # TimeoutError of its own. Anything else means the browser went away.
            if type(exc).__name__ != "TimeoutError":
                return


class Opening:
    """The start's line in the profile's history. It is written before the browser comes up,
    so that of two accounts starting on one IP the second is told."""

    def __init__(self, store: Store, profile: Profile):
        self.store, self.profile = store, profile
        self.event: int | None = None
        self.told = 0.0

    def accept(self, found) -> None:
        """Refuse an exit the account must not be seen on. Called before the browser starts:
        a restored tab would show the account from there."""
        profile, country = self.profile, found.country.lower()
        if moved(profile, country):
            self.store.note(profile.id, "moved", found.ip, country=country)
            raise Moved(
                f"the exit is in {country}, the profile has to exit in "
                f"{profile.expected_country}. Ask the proxy for a new IP, or "
                "keep this country",
                country,
            )
        self.store.drop_unopened(profile.id)  # an earlier attempt of this start
        event, other = self.store.open_from(profile, found.ip, country=country, city=found.city)
        if other:
            raise Shared(
                f"{other['name']} was opened from this IP before, and is an account of the same "
                "site. Ask the proxy for a new IP, or let the two share it",
                {"ip": found.ip, "country": country, "city": found.city},
            )
        self.event = event

    def up(self, version: str | None = None) -> None:
        if self.event is None:  # an exit that cannot be looked up
            self.event = self.store.note(self.profile.id, "opened")
        self.store.mark(self.event, up=True, **({"browser": version} if version else {}))
        self.told = time.monotonic()

    def look(self, context, zone: str | None, version: str | None) -> None:
        """See whether what the browser says of itself agrees. WebRTC takes two seconds to
        read and depends on the browser alone: once for each version of it."""
        profile = self.profile
        if profile.proxy_kind == "custom" and profile.proxy_url.startswith("socks"):
            return  # Chromium asks such a proxy for this computer's own pages too
        try:
            last = self.store.last_look(profile.id) or {}
            known = bool(version and last.get("webrtc")) and (
                (last["browser"], last["engine"]) == (version, profile.engine)
                and not any(c["what"] == "webrtc" for c in last["clashes"])
            )
            seen = fingerprint.check(
                context, zone or "", chromium=profile.family == "patchright", webrtc=not known
            )
            if seen:
                seen = {**seen, "webrtc": seen["webrtc"] or known, "engine": profile.engine}
                self.store.mark(self.event, look=seen)
        except sqlite3.Error as exc:  # no reason to take the browser away
            print(f"fingerprint not written: {exc}", file=sys.stderr)

    def __enter__(self) -> Opening:
        return self

    def __exit__(self, *_) -> None:
        self.closed()

    def beat(self) -> None:
        """Say now and then that the browser is still there: it may end without a word."""
        if time.monotonic() - self.told > BEAT:
            self.closed()

    def closed(self) -> None:
        if self.event is None:
            return
        self.told = time.monotonic()
        try:
            self.store.still_open(self.profile.id)
        except sqlite3.Error as exc:  # no reason to take the browser away
            print(f"history not written: {exc}", file=sys.stderr)


def _tidy(folder: Path) -> None:
    """Remove what was asked of an earlier browser, and finish what a crash cut short."""
    for left in ("stop", EXPORT, EXPORTED):
        (folder / left).unlink(missing_ok=True)
    copies.settle(folder)


class Cookies:
    """The open browser's cookies: their fingerprints, kept up to date, and a file of them
    when the app asks for one."""

    def __init__(self, context, store: Store, profile: Profile):
        self.context, self.store, self.profile = context, store, profile
        self.folder = store.profile_dir(profile.id)
        self.due = 0.0

    def beat(self) -> None:
        if (request := self.folder / EXPORT).exists():
            self._export(request)
        if time.monotonic() > self.due:
            self.remember()

    def remember(self) -> None:
        self.due = time.monotonic() + MARKING
        try:
            cookie_files.remember(self.folder, self.context.cookies())
        except Exception as exc:  # noqa: BLE001 - the browser is closing, or a file is in use
            print(f"cookies not marked: {type(exc).__name__}", file=sys.stderr)

    def last(self, stop: Path) -> None:
        if stop.exists():  # else the browser is gone, and its cookies with it
            self.remember()

    def _export(self, request: Path) -> None:
        try:
            asked = json.loads(request.read_text(encoding="utf-8"))
            request.unlink()
        except (OSError, ValueError):
            return  # half written: the next step reads it
        try:
            found = self.context.cookies()
            file = cookie_files.save(downloads_folder(), self.profile.name, found)
            answer = {"file": str(file), "count": len(found)}
        except Exception as exc:  # noqa: BLE001 - told to the person who asked
            answer = {"error": getattr(exc, "strerror", None) or type(exc).__name__}
        # Whatever fails from here on is no reason to take the browser away.
        if "file" in answer:
            self.remember()  # before the answer: the file may be given to another at once
            try:
                self.store.note(self.profile.id, "cookies-saved", count=len(found))
            except sqlite3.Error as exc:
                print(f"export not noted: {type(exc).__name__}", file=sys.stderr)
        try:
            copies.patiently(lambda: _write(self.folder / EXPORTED, {**asked, **answer}))
        except OSError as exc:
            print(f"export not told: {type(exc).__name__}", file=sys.stderr)


def run(root: Path, profile_id: str, lookup: bool = True, cdp: bool = False) -> int:
    store = Store(root)
    profile = store.get(profile_id)
    folder = store.profile_dir(profile_id)
    status, stop = folder / "status.json", folder / "stop"
    _tidy(folder)
    os.environ["STEALTHMAVEN_HOME"] = str(root)
    os.environ.pop("STEALTHMAVEN_PROXY", None)

    from stealthmaven import install, launch, useragent

    # The first start on a machine downloads the browser, which may take many minutes.
    install.on_download = lambda running: _write(
        status, {"state": "installing" if running else "starting"}
    )
    options = launch_options(profile, os.environ.pop("SMD_PROXY_PASSWORD", ""), lookup, cdp)
    opening = Opening(store, profile)
    options["accept_exit"] = opening.accept
    options["hide_port"] = lambda port: port in app_ports(root)
    try:
        browser = _launch(launch, options)
    except Moved as exc:
        _write(status, {"state": "moved", "error": exc.args[0], "country": exc.args[1]})
        return EXIT_MOVED
    except Shared as exc:
        _write(status, {"state": "shared", "error": exc.args[0], **exc.args[1]})
        return EXIT_SHARED
    except Exception as exc:  # noqa: BLE001 - the message goes back to the window
        _write(status, {"state": "failed", "error": str(exc)[:500]})
        return EXIT_FAILED
    with opening, browser:
        version = useragent.running_version(browser.context)
        opening.up(version)
        if browser.screen is None:
            hand_over(browser.context, chromium=profile.family == "patchright")
        ident = browser.identity
        exit_ = ident.exit
        country = exit_.country.lower() if exit_ else None
        profile = store.get(profile_id)  # it may have been edited while the browser started
        if country and not (profile.pinned_country and profile.pinned_timezone):
            profile.pinned_country = country
            profile.pinned_timezone = ident.timezone or ""
            profile.pinned_locale = ident.locale
        profile.last_used = time.time()
        store.update(profile)
        imported, refused = load_into(browser.context, folder)
        if imported:
            store.note(profile_id, "cookies", count=imported)
        opening.look(browser.context, exit_ and exit_.timezone, version)
        cookie_error = None
        if refused:
            names = ", ".join(refused[:3])
            cookie_error = f"{len(refused)} cookies were not valid and were left out: {names}"
        _write(
            status,
            {
                "state": "running",
                "pid": os.getpid(),
                "cdp": browser.cdp_endpoint,
                "cdp_ws": browser.cdp_websocket,
                "ports": browser.local_ports,
                "timezone": ident.timezone,
                "locale": ident.locale,
                "exit_country": country,
                "exit_city": exit_.city if exit_ else None,
                "exit_timezone": exit_.timezone if exit_ else None,
                "ip": exit_.ip if exit_ else None,
                "started": time.time(),
                "cookies_imported": imported,
                **({"error": cookie_error} if cookie_error else {}),
            },
        )
        if not cdp:  # a script opens its own pages
            open_site(browser.context, opening.profile.site)  # the one that was checked
        jar = Cookies(browser.context, store, profile)
        wait_until_closed(browser.context, stop, beat=lambda: (opening.beat(), jar.beat()))
        jar.last(stop)
    saving = {"state": "saving"}
    why = copies.after_close(folder, store.settings()["copies"], lambda: _write(status, saving))
    if why:
        store.note(profile_id, "no-copy", why=why)
    status.unlink(missing_ok=True)
    stop.unlink(missing_ok=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stealthmaven_desktop.child")
    parser.add_argument("--root", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--cdp", action="store_true")
    parser.add_argument("--no-lookup", action="store_true", help=argparse.SUPPRESS)
    a = parser.parse_args(argv)
    root = Path(a.root)
    store = Store(root)
    lock = store.profile_dir(a.profile) / "running.lock"
    try:
        return run(root, a.profile, lookup=not a.no_lookup, cdp=a.cdp)
    finally:
        try:
            store.drop_unopened(a.profile)  # while the lock keeps the next start away
        finally:
            lock.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
