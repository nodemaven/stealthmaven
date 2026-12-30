"""The local API: HTTP on 127.0.0.1, random port, bearer token.

A web page in one of the profiles must not be able to find or drive it:
- it listens on 127.0.0.1 only, on a port the OS picks;
- every /api call needs the token from `api.json`, which only this user can read;
- the Host header must name 127.0.0.1 or localhost (DNS rebinding);
- a request carrying another site's Origin is refused, and no CORS header is ever sent.

Routes are shaped like AdsPower's local API, so existing scripts port easily.
"""

from __future__ import annotations

import importlib.util
import json
import re
import secrets as token_bytes
import shutil
import sys
import threading
import time
import traceback
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, fields, replace
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import account, copies, exitos, history, proxycheck
from . import cookies as cookie_files
from .keystore import (
    NODEMAVEN_APIKEY,
    NODEMAVEN_LOGIN,
    NODEMAVEN_PASSWORD,
    Secrets,
    nodemaven_apikey,
    nodemaven_login,
)
from .runner import Runner
from .store import NOT_A_DAY, Profile, Store, place_code, private_write, split_password

STATIC = Path(__file__).parent / "ui"
#: How long an answer of the NodeMaven dashboard is used again, in seconds.
ACCOUNT_FRESH, CITIES_FRESH = 60, 3600
MAX_BODY = 20_000_000  # a cookie file of a long-used browser runs to several MB
_EDITABLE = {f.name for f in fields(Profile)} - {
    "id",
    "created",
    "last_used",
    "pinned_country",
    "pinned_timezone",
    "pinned_locale",
    "shares",
}
_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "lib.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
}
_ROUTE = re.compile(
    r"^/api/v1/profiles/([0-9a-f]{32})(?:/(start|stop|status|repin|new-exit|keep-ip|cookies|export-cookies|copies|check|history))?$"
)


def all_text(values: list) -> bool:
    return all(isinstance(v, str) for v in values)


class ApiError(Exception):
    def __init__(self, status: int, message: str, **more):
        super().__init__(message)
        self.status, self.more = status, more


class NoFit(ApiError):
    """The profile has no exit through the system it asks for."""


class Agent:
    """What the API serves: the store, the runner and the keyring."""

    def __init__(self, store: Store, runner: Runner, secrets: Secrets):
        self.store, self.runner, self.secrets = store, runner, secrets
        #: The last answer of `check` for each profile, while it speaks of its present exit.
        self._checks: dict[str, dict] = {}
        #: Raised by whatever gives a profile another exit; a check under way is then void.
        self._exits: dict[str, int] = {}
        #: Exits being checked before a start or looked for: how many were tried, None before
        #: the search itself, and a way to end it.
        self._searches: dict[str, dict] = {}
        self._search_lock = threading.Lock()
        self._import_lock = threading.Lock()
        #: What the dashboard said: (key, what, about) -> (when, the answer).
        self._answers: dict[tuple, tuple[float, Any]] = {}

    def _another_exit(self, profile_id: str) -> None:
        self._exits[profile_id] = self._exits.get(profile_id, 0) + 1
        self._checks.pop(profile_id, None)
        self.runner.forget(profile_id)
        if search := self._searches.get(profile_id):
            search["changed"] = True
            search["cancel"].set()

    def _view(self, profile: Profile) -> dict:
        return self._views([profile])[0]

    def _views(self, profiles: list[Profile]) -> list[dict]:
        views = [self._one(p) for p in profiles]
        now = {v["id"]: exit_ for v in views if (exit_ := self._present_exit(v))}
        exits = {**self.store.last_exits([v["id"] for v in views if v["id"] not in now]), **now}
        shared = self.store.shared({pid: e["ip"] for pid, e in now.items()}) if now else {}
        events = self.store.last_events()
        looks = self.store.looks([v["id"] for v in views])
        for view in views:
            pid = view["id"]
            view["shared"] = shared.get(pid)
            view["last_event"] = events.get(pid, 0)
            view["fingerprint"] = looks.get(pid)
            exit_ = exits.get(pid)
            view["exit"] = exit_ and {
                **exit_,
                "net": history.net_of(exit_["ip"]),
                "site": history.owner_of(view["site"]),
            }
        return views

    @staticmethod
    def _present_exit(view: dict) -> dict | None:
        """The exit the profile is on, or would be at a start, as far as it is known."""
        status, check = view["status"], view["check"] or {}
        running = status["state"] == "running"
        opened = {"ip": status.get("ip"), "country": status.get("exit_country")}
        opened.update(city=status.get("exit_city"), at=status.get("started"))
        found = {k: check.get(k) for k in ("ip", "country", "city", "at")}
        newer = found["ip"] and found["at"] > status.get("started", 0)
        if not running and status.get("reason") == "shared":
            found = {k: status.get(k) for k in ("ip", "country", "city", "at")}
        elif running and not newer:
            found = opened
        return found if found["ip"] else None

    def _one(self, profile: Profile) -> dict:
        data = asdict(profile)
        data["status"] = self.runner.status(profile.id)
        data["check"] = self._checks.get(profile.id)
        search = self._searches.get(profile.id)
        ended = not search or search["cancel"].is_set()
        data["search"] = None if ended else {"tried": search["tried"]}
        return data

    def list(self, query: dict) -> dict:
        found = self.store.list(folder=query.get("folder") or None, tag=query.get("tag") or None)
        return {"profiles": self._views(found)}

    def _apply(self, profile: Profile, body: dict) -> str:
        unknown = set(body) - _EDITABLE
        if unknown:
            raise ApiError(400, f"unknown fields: {', '.join(sorted(unknown))}")
        password = ""
        for key, value in body.items():
            kind = list if key == "tags" else str
            if not isinstance(value, kind) or (kind is list and not all_text(value)):
                raise ApiError(
                    400, f"{key}: expected {'a list of texts' if kind is list else 'text'}"
                )
            if key == "proxy_url" and value:
                try:
                    value, password = split_password(value)
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from None
            if key == "banned" and value > date.today().isoformat():
                # Here and not at every save: a clock set back must not lock the profile.
                raise ApiError(400, NOT_A_DAY)
            setattr(profile, key, value)
        return password

    @staticmethod
    def engines() -> dict:
        """Which browsers a profile can use here. Firefox comes with an extra package."""
        firefox = importlib.util.find_spec("camoufox") is not None
        return {"patchright": True, "chrome": True, "camoufox": firefox}

    def create(self, body: dict) -> dict:
        if "name" not in body:
            raise ApiError(400, "name is required")
        profile = Profile(name="")
        if "static_ip" in body:
            body = {k: v for k, v in body.items() if k != "static_ip"} | self._static(body)
        password = self._apply(profile, body)
        try:
            self.store.add(profile)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        if password:
            try:
                self.secrets.set(Secrets.proxy_key(profile.id), password)
            except RuntimeError as exc:
                self.store.delete(profile.id)  # it could never log in to its proxy
                raise ApiError(500, str(exc)) from None
        return self._view(profile)

    def get(self, profile_id: str) -> dict:
        return self._view(self._profile(profile_id))

    def update(self, profile_id: str, body: dict) -> dict:
        profile = self._profile(profile_id)
        before = profile.proxy_url
        source = (profile.proxy_kind, profile.place, profile.proxy_url)
        system = profile.wanted_os
        known = asdict(profile)
        for place in body.keys() & {"region", "city"}:
            if isinstance(body[place], str):  # the same place in other words is the same
                body = {**body, place: place_code(body[place])}
        # What is not named and was in the old country or region is not in the new one.
        if body.get("country", profile.country) != profile.country:
            body = {"region": "", "city": "", **body}
        if body.get("region", profile.region) != profile.region:
            body = {"city": "", **body}
        password = self._apply(profile, body)
        if source != (profile.proxy_kind, profile.place, profile.proxy_url):
            self._unpin(profile)  # another proxy exits elsewhere on purpose
        try:
            self.store.update(profile)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        changed = [k for k in body if known[k] != getattr(profile, k)]
        if "banned" in changed:
            changed.remove("banned")
            self.store.note(profile_id, "banned", day=profile.banned)
        if password and "proxy_url" not in changed:
            changed.append("proxy_url")
        if changed:
            self.store.note(profile_id, "changed", fields=sorted(changed))
        now = (profile.proxy_kind, profile.place, profile.proxy_url)
        if password or source != now or system != profile.wanted_os:
            self._another_exit(profile_id)  # what is known says nothing of what is asked now
        if password:
            try:
                self.secrets.set(Secrets.proxy_key(profile.id), password)
            except RuntimeError as exc:
                raise ApiError(500, str(exc)) from None
        elif profile.proxy_url != before:
            # The saved password belongs to the old proxy and must not go to another one.
            self.secrets.delete(Secrets.proxy_key(profile.id))
        return self._view(profile)

    def delete(self, profile_id: str) -> dict:
        self._profile(profile_id)
        self.runner.status(profile_id)  # clears a lock a crash left behind
        try:
            self.store.delete(profile_id)
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc
        self.secrets.delete(Secrets.proxy_key(profile_id))
        self._another_exit(profile_id)
        return {"deleted": profile_id}

    def start(self, profile_id: str, body: dict) -> dict:
        profile = self._profile(profile_id)
        if profile.wanted_os and self.runner.status(profile_id)["state"] == "stopped":
            exit_ = self._exits.get(profile_id)
            try:
                self._fit_system(profile_id)
            except NoFit as exc:
                if exit_ == self._exits.get(profile_id):
                    proxy = exitos.refused(str(exc))
                    self.runner.fail(profile_id, "failed" if proxy else "system", str(exc))
                raise
        try:
            state = self.runner.start(profile_id, cdp=body.get("cdp") is True)
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc
        # The start has just looked the exit up; an older check may say something else.
        last = self._checks.pop(profile_id, None) or {}
        if state["state"] != "running":
            raise ApiError(502, state["error"])
        if country := state.get("exit_country"):
            place = {"country": country, "city": state.get("exit_city"), "ip": state.get("ip")}
            place["timezone"] = state.get("exit_timezone")
            if last.get("ip") == place["ip"] and "os" in last:
                place["os"] = last["os"]
            self._checks[profile_id] = {"ok": True, **place, "at": time.time()}
        return state

    def status(self, profile_id: str) -> dict:
        self._profile(profile_id)
        return self.runner.status(profile_id)

    def stop(self, profile_id: str) -> dict:
        self._profile(profile_id)
        if search := self._searches.get(profile_id):
            search["cancel"].set()
        self.runner.stop(profile_id)
        return self.runner.status(profile_id)

    def repin(self, profile_id: str, body: dict | None = None) -> dict:
        """Forget the pinned exit: the next start pins the exit it gets. With a `country`,
        only an exit in that one."""
        country = (body or {}).get("country", "")
        if not (isinstance(country, str) and re.fullmatch(r"([a-z]{2})?", country)):
            raise ApiError(400, "country: two lowercase letters, such as us")
        self._profile(profile_id)
        with self._search_lock:  # a search asks for what held before this
            if search := self._searches.get(profile_id):
                search["changed"] = True
                search["cancel"].set()
        self.store.note(profile_id, "country", country=country)
        return self._pin(profile_id, country)

    def keep_ip(self, profile_id: str, body: dict) -> dict:
        """Let the profile share this IP with that other one of its site."""
        profile = self._profile(profile_id)
        net = history.net_of(body["ip"] if isinstance(body.get("ip"), str) else None)
        other = body["with"] if isinstance(body.get("with"), str) else ""
        if not net or not other:
            raise ApiError(400, "ip and with are required: the address, and the other's id")
        if other == profile_id or not history.same_site(profile.site, self._profile(other).site):
            raise ApiError(400, "with: expected another profile of the same site")
        share = f"{other} {net}"
        profile.shares = [*(s for s in profile.shares if s != share), share][-50:]
        self.store.update(profile)
        self.store.note(profile_id, "kept", body["ip"])
        if self.runner.status(profile_id).get("reason") == "shared":
            self.runner.forget(profile_id)
        return self._view(profile)

    def history(self, profile_id: str, query: dict) -> dict:
        self._profile(profile_id)
        if "from" in query or "to" in query:
            start, end = query.get("from", ""), query.get("to", "")
            if not all(re.fullmatch(r"[0-9]{1,12}", t) for t in (start, end)):
                raise ApiError(400, "from and to: expected both, in seconds since 1970")
            if int(start) > int(end):
                raise ApiError(400, "from and to: from is later than to")
            if int(end) - int(start) > history.SPAN:
                raise ApiError(400, f"from and to: at most {history.SPAN // 86400} days at once")
            return self.store.history_between(profile_id, int(start), int(end))
        before = query.get("before")
        if before is not None and not re.fullmatch(r"[0-9]{1,18}", before):
            raise ApiError(400, "before: expected the id of an event")
        events = self.store.history(profile_id, before and int(before))
        return {"events": events, "more": len(events) == history.PAGE}

    def copies(self, profile_id: str, body: dict | None = None) -> dict:
        """The copies of the browser data; with `copy`, go back to that one."""
        self._profile(profile_id)
        folder = self.store.profile_dir(profile_id)
        found = copies.listed(folder)
        if body is None:
            return {"copies": found}
        copy = next((c for c in found if c["id"] == body.get("copy")), None)
        if not copy:
            raise ApiError(400, "copy: expected the id of one of the profile's copies")
        try:
            with self.runner.held(profile_id):
                unread = copies.go_back(folder, copy["id"])
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc
        except (OSError, zipfile.BadZipFile, zlib.error) as exc:
            why = getattr(exc, "strerror", None) or exc  # without a path
            raise ApiError(500, f"could not go back, nothing was changed: {why}") from exc
        self.store.note(profile_id, "restored", copied=copy["at"], unread=unread)
        return {"copies": copies.listed(folder)}

    def copy_settings(self, body: dict | None) -> dict:
        """When copies are made, and how much space all of them take. `full` says that
        the disk has no room for more."""
        if body is not None:
            try:
                self.store.set_copies(body.get("when"))
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
        root = self.store.root
        folders = (f.parent for f in (root / "profiles").glob("*/copies"))
        return {
            "when": self.store.settings()["copies"],
            "size": sum(c["size"] for folder in folders for c in copies.listed(folder)),
            "full": shutil.disk_usage(root).free < copies.SPARE,
        }

    def new_settings(self, body: dict | None) -> dict:
        """What the window's form of a new profile starts with. Not for profiles that a
        script or a file makes: those say what they want."""
        if body is None:
            return self.store.settings()["new_profiles"]
        try:
            return self.store.set_new_profiles(body)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc

    def _pin(self, profile_id: str, country: str = "") -> dict:
        profile = self._profile(profile_id)
        self._unpin(profile)
        profile.pinned_country = country
        self.store.update(profile)
        self.runner.forget(profile_id)
        last = self._checks.get(profile_id)
        if last and last["ok"]:
            last.pop("warning", None)
            expected = profile.expected_country
            if expected and last["country"] != expected:
                last["warning"] = f"the profile has to exit in {expected}"
        return self._view(profile)

    @staticmethod
    def _unpin(profile: Profile) -> None:
        profile.pinned_country = profile.pinned_timezone = profile.pinned_locale = ""

    def new_exit(self, profile_id: str) -> dict:
        """Ask the proxy for another exit from the next start on, for one that is gone. With
        `exit_os` set, one through that system: this looks for up to a minute, and the
        present exit stays when none is found."""
        from stealthmaven.proxy import new_session_id

        profile = self._profile(profile_id)
        if self.runner.status(profile_id)["state"] != "stopped":
            raise ApiError(409, "the profile is running; stop it first")
        if profile.wanted_os:
            with self._searching(profile_id) as search:
                return self._find_exit(self._profile(profile_id), search)
        self.store.new_session(profile_id, new_session_id())
        self.store.note(profile_id, "new-ip")
        self._another_exit(profile_id)
        return self._pin(profile_id)

    @contextmanager
    def _searching(self, profile_id: str) -> Iterator[dict]:
        search = {"tried": None, "cancel": threading.Event(), "changed": False}
        with self._search_lock:
            old = self._searches.get(profile_id)
            if old and not old["cancel"].is_set():
                raise ApiError(409, "already looking for an exit for this profile")
            self._searches[profile_id] = search
        try:
            yield search
        finally:
            with self._search_lock:
                if self._searches.get(profile_id) is search:
                    del self._searches[profile_id]

    @staticmethod
    def _still_wanted(search: dict) -> None:
        if search["changed"]:
            raise ApiError(409, "the profile was changed meanwhile; try again")
        if search["cancel"].is_set():
            raise ApiError(409, "the search was cancelled")

    def _fit_system(self, profile_id: str) -> None:
        """Before a start: the exit has to run the system the profile asks for. A profile
        never opened gets another exit by itself; an account keeps the IP it is known by,
        and the person decides. A system that cannot be read stops nothing."""
        with self._searching(profile_id) as search:
            profile = self._profile(profile_id)
            result = self._checks.get(profile_id) or {"at": 0}
            if result.get("os") != profile.wanted_os or time.time() - result["at"] > 60:
                result = self.check(profile_id)
            self._still_wanted(search)
            system = result.get("os")
            unsteady = result.get("steady") is False  # an address for every connection
            wrong = "warning" in result or (system and system != profile.wanted_os)
            if not profile.last_used and (wrong or unsteady):
                self._find_exit(profile, search)
            elif system and system != profile.wanted_os:
                raise NoFit(
                    409,
                    f"the exit runs {exitos.name(system)}, the profile asks for "
                    f"{exitos.name(profile.wanted_os)}. Ask the proxy for a new IP, or "
                    "let the profile take any system",
                )

    def _find_exit(self, profile: Profile, search: dict) -> dict:
        from stealthmaven.proxy import new_session_id

        _, tag = proxycheck.session(self.store, profile)
        asked = replace(profile, pinned_country="")  # as for any new exit
        search["tried"] = 0

        def attempt(session: str) -> dict:
            found = proxycheck.check(self.store, self.secrets, asked, tag + session, fits=True)
            shared = self.store.shared({profile.id: found["ip"]}) if found["ok"] else {}
            if any(not other["kept"] for other in shared.values()):
                return {**found, "ok": False}
            return found

        try:
            session, found = exitos.search(
                profile.wanted_os,
                attempt,
                new_session_id,
                search["cancel"].is_set,
                lambda n: search.update(tried=n),
            )
        except RuntimeError as exc:
            self._still_wanted(search)
            raise NoFit(502, str(exc)) from exc
        with self._search_lock:
            self._still_wanted(search)
            if self.runner.status(profile.id)["state"] != "stopped":
                raise ApiError(409, "the profile was started meanwhile; its exit stays")
            self.store.new_session(profile.id, session)
            self.store.note(profile.id, "new-ip")
            self._another_exit(profile.id)
            self._checks[profile.id] = {**found, "at": time.time()}
            return self._pin(profile.id)

    def cookies(self, profile_id: str, body: dict) -> dict:
        """Queue cookies from a file's text; the profile's next start puts them in. Refused
        when another profile has the same, unless `anyway`: their sites would take the two
        for one browser."""
        profile = self._profile(profile_id)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text is required: the content of a JSON or cookies.txt file")
        try:
            parsed = cookie_files.parse(text)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        with self._import_lock:
            same = self._same_cookies(profile, parsed)
            if same and body.get("anyway") is not True:
                raise ApiError(
                    409,
                    f"{same['name']} has the same cookies of {same['domain']}, which could take "
                    "the two profiles for one browser. Send anyway: true to import them",
                    same=same,
                )
            queued = cookie_files.queue(self.store.profile_dir(profile_id), parsed)
        if same:
            said = {"other": same["name"], "other_id": same["id"], "domain": same["domain"]}
            self.store.note(profile_id, "same-cookies", **said)
        running = self.runner.status(profile_id)["state"] == "running"
        return {"queued": queued, "applies": "after a restart" if running else "at the next start"}

    def _same_cookies(self, profile: Profile, cookies: list[dict]) -> dict | None:
        """The profile that has most of the cookies that tell a browser apart, if one does."""
        mine = cookie_files.marks(cookies)
        most, found = 0, None
        for other in self.store.list() if mine else []:
            if other.id == profile.id:
                continue
            both = mine.keys() & cookie_files.known(self.store.profile_dir(other.id)).keys()
            if len(both) > most:
                domains = Counter(history.owner_of(mine[m]) for m in both)
                most = len(both)
                found = {"id": other.id, "name": other.name, "banned": other.banned}
                found["domain"] = domains.most_common(1)[0][0]
        return found

    def export_cookies(self, profile_id: str) -> dict:
        """Save the open browser's cookies as a file in Downloads."""
        self._profile(profile_id)
        try:
            return self.runner.export_cookies(profile_id)
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc

    def check(self, profile_id: str) -> dict:
        exit_ = self._exits.get(profile_id)
        profile = self._profile(profile_id)
        try:
            result = proxycheck.check(self.store, self.secrets, profile)
        except (RuntimeError, ValueError) as exc:
            raise ApiError(400, str(exc)) from exc
        if exit_ == self._exits.get(profile_id):
            self._note_new_ip(profile, result)
            self._checks[profile_id] = {**result, "at": time.time()}
            settled = result["ok"] and "warning" not in result
            state = self.runner.status(profile_id)
            refused = exitos.refused(state.get("error", ""))
            reason = state.get("reason")
            fits = reason == "system" and result.get("os") == profile.wanted_os
            if settled and (reason in ("moved", "shared") or fits or refused):
                self.runner.forget(profile_id)
        return result

    def _note_new_ip(self, profile: Profile, result: dict) -> None:
        """A running browser goes out through another IP than before: its site saw it there."""
        if result["ok"] and self.runner.status(profile.id)["state"] == "running":
            where = {"country": result.get("country"), "city": result.get("city")}
            self.store.moved_to(profile, result["ip"], **where)

    def nodemaven(self, body: dict | None) -> dict:
        if body is not None:
            login, password = body.get("login", ""), body.get("password", "")
            if not (isinstance(login, str) and isinstance(password, str) and login and password):
                raise ApiError(400, "login and password are required")
            try:
                self.secrets.set(NODEMAVEN_LOGIN, login.strip())
                self.secrets.set(NODEMAVEN_PASSWORD, password.strip())
            except RuntimeError as exc:
                raise ApiError(500, str(exc)) from None
            for profile in self.store.list():
                if profile.proxy_kind == "nodemaven":
                    self._another_exit(profile.id)  # what the old login found says nothing now
        return {"configured": all(nodemaven_login(self.secrets))}

    def _ask(self, what: str, call: Callable, fresh: float, about: str = "") -> Any:
        """An answer of the dashboard, asked again when the last one is older than `fresh`.
        One that comes late replaces no newer one, nor what was dropped with its key."""
        key = nodemaven_apikey(self.secrets)
        if not key:
            raise ApiError(409, "no NodeMaven dashboard key saved; add it in Settings")
        answers, slot = self._answers, (key, what, about)
        at, said = answers.get(slot, (0.0, None))
        if (now := time.time()) - at > fresh:
            said = call(key, about) if about else call(key)
            if now >= answers.get(slot, (0.0, None))[0]:
                answers[slot] = now, said
        return said

    def account(self, ask: bool = True) -> dict:
        """The traffic left. Without an answer, the last one stands, and `error` says why.
        With `ask` off, only what is known by now, at once."""
        key = nodemaven_apikey(self.secrets)
        result = {"key": bool(key), "error": ""}
        if not key:
            return result
        try:
            if ask:
                self._ask("me", account.me, ACCOUNT_FRESH)
        except RuntimeError as exc:
            result["error"] = str(exc)
            if isinstance(exc, account.KeyRefused):
                return result
        at, said = self._answers.get((key, "me", ""), (0.0, None))
        if said:
            login = nodemaven_login(self.secrets)[0]
            result |= {"at": at, "left": said["left"], "frozen": said["frozen"]}
            result["same"] = not login or login == said["login"]
        return result

    def save_key(self, body: dict) -> dict:
        """Save the dashboard key, if the dashboard takes it; an empty one is forgotten."""
        key = body.get("key")
        if not isinstance(key, str):
            raise ApiError(400, "key is required; an empty one forgets the saved key")
        if key := key.strip():
            try:
                said = account.me(key)
            except RuntimeError as exc:
                refused = isinstance(exc, account.KeyRefused)
                raise ApiError(400 if refused else 502, str(exc)) from None
            try:
                self.secrets.set(NODEMAVEN_APIKEY, key)
            except RuntimeError as exc:
                raise ApiError(500, str(exc)) from None
            self._answers = {(key, "me", ""): (time.time(), said)}
        else:
            self.secrets.delete(NODEMAVEN_APIKEY)
            self._answers = {}
        return self.account()

    def cities(self, query: dict) -> dict:
        country = query.get("country", "")
        if not re.fullmatch(r"[a-z]{2}", country):
            raise ApiError(400, "country: two lowercase letters, such as us")
        try:
            return {"cities": self._ask("cities", account.cities, CITIES_FRESH, country)}
        except RuntimeError as exc:
            raise ApiError(502, str(exc)) from None

    def static_ips(self) -> dict:
        """The account's static IPs, each with the profiles that go out through it."""
        try:
            found = self._ask("static", account.static_ips, ACCOUNT_FRESH)
        except RuntimeError as exc:
            raise ApiError(502, str(exc)) from None
        users: dict[tuple, list[str]] = {}
        for profile in self.store.list():
            if profile.proxy_kind == "custom":
                at = urlsplit(profile.proxy_url)
                users.setdefault((at.hostname, at.port), []).append(profile.id)
        ips = [{**ip, "profiles": users.get((ip["ip"], ip["port"]), [])} for ip in found["ips"]]
        return {"ips": ips, "unread": found["unread"]}

    def _static(self, body: dict) -> dict:
        """The proxy of a new profile that is to have one of the account's static IPs."""
        asked = body["static_ip"]
        found = self.static_ips()["ips"]
        ip = next((i for i in found if f"{i['order']}/{i['id']}" == asked), None)
        if not ip:
            raise ApiError(400, "static_ip: expected <order>/<id> of one of the static IPs")
        if not ip["protocol"]:
            raise ApiError(400, "static_ip: the order does not say that this is an HTTP proxy")
        if ip["protocol"] != "http":
            raise ApiError(400, "static_ip: browsers take no SOCKS5 proxy that needs a login")
        try:
            url = account.static_url(nodemaven_apikey(self.secrets), ip["order"], ip["id"])
        except ValueError as exc:
            raise ApiError(400, f"static_ip: {exc}") from None
        except RuntimeError as exc:
            raise ApiError(502, str(exc)) from None
        return {"proxy_kind": "custom", "proxy_url": url}

    def _profile(self, profile_id: str) -> Profile:
        try:
            return self.store.get(profile_id)
        except KeyError as exc:
            raise ApiError(404, "no such profile") from exc


def _log_error(root: Path, method: str, path: str) -> None:
    """Where the current exception came from, for `agent.log`. Request bodies are left out
    and so is the exception's message: both can carry a password."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(Path(root) / "agent.log", "a", encoding="utf-8") as log:
        kind, _, frames = sys.exc_info()
        where = "".join(traceback.format_tb(frames))
        log.write(f"{stamp} {method} {path}\n{where}{kind.__name__}\n\n")


def _handler(agent: Agent, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "stealthmaven-desktop"
        sys_version = ""

        def log_message(self, *args):
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def _allowed_origin(self) -> bool:
            port = self.server.server_address[1]
            host = self.headers.get("Host", "")
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return False
            # A page of another site can still request a file, as a script or an image.
            if self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
                return False
            origin = self.headers.get("Origin")
            return origin is None or origin in (
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
            )

        def _dispatch(self, method: str) -> None:
            if not self._allowed_origin():
                return self._json(403, {"error": "forbidden"})
            parts = urlsplit(self.path)
            if not parts.path.startswith("/api/"):
                if method != "GET":
                    return self._json(405, {"error": "method not allowed"})
                return self._static(parts.path)
            if self.headers.get("Authorization", "") != f"Bearer {token}":
                return self._json(401, {"error": "token required"})
            try:
                body = self._body() if method in ("POST", "PATCH") else None
                result = self._route(
                    method, parts.path, parse_qs(parts.query, keep_blank_values=True), body
                )
            except ApiError as exc:
                return self._json(exc.status, {"error": str(exc), **exc.more})
            except Exception:  # noqa: BLE001 - no traceback, path or secret to the caller
                _log_error(agent.store.root, method, parts.path)
                return self._json(500, {"error": "internal error, see the agent log"})
            return self._json(200, result)

        def _body(self) -> dict:
            text = self.headers.get("Content-Length") or "0"
            if not text.isdecimal():
                raise ApiError(400, "bad Content-Length")
            length = int(text)
            if length > MAX_BODY:
                # Read off, so that the answer is not lost to a reset connection.
                while length > 0 and (chunk := self.rfile.read(min(length, 1 << 20))):
                    length -= len(chunk)
                raise ApiError(413, f"request larger than {MAX_BODY // 1_000_000} MB")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw or b"{}")
            except ValueError as exc:
                raise ApiError(400, "body is not JSON") from exc
            if not isinstance(data, dict):
                raise ApiError(400, "body must be a JSON object")
            return data

        def _route(self, method: str, path: str, query: dict, body: dict | None) -> dict:
            q = {k: v[0] for k, v in query.items()}
            if path == "/api/v1/profiles":
                if method == "GET":
                    return agent.list(q)
                if method == "POST":
                    return agent.create(body or {})
            elif path == "/api/v1/engines" and method == "GET":
                return agent.engines()
            elif path == "/api/v1/account" and method == "GET":
                return agent.account(ask=q.get("ask") != "0")
            elif path == "/api/v1/cities" and method == "GET":
                return agent.cities(q)
            elif path == "/api/v1/static-ips" and method == "GET":
                return agent.static_ips()
            elif path == "/api/v1/settings/account" and method == "POST":
                return agent.save_key(body or {})
            elif path == "/api/v1/settings/nodemaven":
                if method in ("GET", "POST"):
                    return agent.nodemaven(body if method == "POST" else None)
            elif path == "/api/v1/settings/copies" and method in ("GET", "POST"):
                return agent.copy_settings(body if method == "POST" else None)
            elif path == "/api/v1/settings/new-profiles" and method in ("GET", "POST"):
                return agent.new_settings((body or {}) if method == "POST" else None)
            elif m := _ROUTE.match(path):
                pid, action = m.group(1), m.group(2)
                if action is None:
                    if method == "GET":
                        return agent.get(pid)
                    if method == "PATCH":
                        return agent.update(pid, body or {})
                    if method == "DELETE":
                        return agent.delete(pid)
                elif method == "POST" and action == "start":
                    return agent.start(pid, body or {})
                elif method == "POST" and action == "new-exit":
                    return agent.new_exit(pid)
                elif method == "POST" and action == "repin":
                    return agent.repin(pid, body)
                elif method == "POST" and action == "keep-ip":
                    return agent.keep_ip(pid, body or {})
                elif action == "copies" and method in ("GET", "POST"):
                    return agent.copies(pid, body or {} if method == "POST" else None)
                elif method == "GET" and action == "history":
                    return agent.history(pid, q)
                elif method == "POST" and action in ("stop", "check"):
                    return getattr(agent, action)(pid)
                elif method == "POST" and action == "cookies":
                    return agent.cookies(pid, body or {})
                elif method == "POST" and action == "export-cookies":
                    return agent.export_cookies(pid)
                elif method == "GET" and action == "status":
                    return agent.status(pid)
            raise ApiError(404, "no such route")

        def _static(self, path: str) -> None:
            # A fixed list: the path is never turned into a file name, so it cannot point
            # anywhere, a network share included.
            name = "index.html" if path in ("", "/") else path[1:]
            if name not in _FILES:
                return self._json(404, {"error": "not found"})
            self._send(200, (STATIC / name).read_bytes(), _FILES[name])

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_DELETE(self):
            self._dispatch("DELETE")

    return Handler


class ApiServer:
    def __init__(self, agent: Agent, root: Path):
        self.agent = agent
        self.token = token_bytes.token_urlsafe(32)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(agent, self.token))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.info = Path(root) / "api.json"
        private_write(self.info, json.dumps({"port": self.port, "token": self.token}))
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> ApiServer:
        self._thread.start()
        return self

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.info.unlink(missing_ok=True)
