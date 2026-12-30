"""Profiles on disk: metadata in SQLite, browser data in a folder per profile.

Secrets never go into the database: proxy passwords live in the OS keyring
(see `keystore.py`), keyed by profile id.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import copies, exitos, history

ENGINES = ("patchright", "chrome", "camoufox")
PROXY_KINDS = ("nodemaven", "custom", "none")
NOT_A_DAY = "banned: a day that has come, as in 2026-01-31, or empty"
_NAME = re.compile(r"^\S(.{0,98}\S)?$")
_COUNTRY = re.compile(r"^[a-z]{2}$")
#: The gateway's own codes, such as new_york_city. A hyphen would end the value there.
_PLACE = re.compile(r"^[^\s:@-]{1,100}$")


def home() -> Path:
    """The app's data folder. `STEALTHMAVEN_DESKTOP_HOME` overrides it."""
    override = os.environ.get("STEALTHMAVEN_DESKTOP_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "stealthmaven-desktop"
    return Path.home() / ".local" / "share" / "stealthmaven-desktop"


def place_code(text: str) -> str:
    """The gateway's code of a city or region, from the code or the name."""
    return re.sub(r"\s+", "_", text.strip()).lower()


@dataclass
class Profile:
    name: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    folder: str = ""
    tags: list[str] = field(default_factory=list)
    notes: str = ""
    #: The host of the account's site: opened at start, and one site's profiles must not
    #: share an IP.
    site: str = ""
    engine: str = "patchright"
    proxy_kind: str = "nodemaven"
    #: NodeMaven: two-letter country.
    country: str = ""
    #: NodeMaven: a city and its region there, by the gateway's codes. Asked for and not
    #: insisted on: where an IP is, down to the city, is known only roughly.
    region: str = ""
    city: str = ""
    #: NodeMaven: the system of the exit device, a key of `exitos.NAMES`, '' for any.
    exit_os: str = ""
    #: Custom proxy as scheme://user@host:port; its password is in the keyring.
    proxy_url: str = ""
    #: Fixed values instead of the ones taken from the exit ('' = from the exit).
    timezone: str = ""
    locale: str = ""
    #: What the first good launch saw, so a later launch can notice a moved exit. The sticky
    #: NodeMaven session itself is kept by stealthmaven in the profile folder.
    pinned_country: str = ""
    pinned_timezone: str = ""
    pinned_locale: str = ""
    #: What the person let this profile share: "<the other's id> <IP, as history.net_of>".
    shares: list[str] = field(default_factory=list)
    #: The day the site banned the account, as 2026-01-31. '' for one that is not.
    banned: str = ""
    created: float = field(default_factory=time.time)
    last_used: float = 0.0

    def check(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError("name: 1-100 characters, no leading or trailing spaces")
        self.site = history.site_of(self.site)
        if self.engine not in ENGINES:
            raise ValueError(f"engine: one of {', '.join(ENGINES)}")
        if self.proxy_kind not in PROXY_KINDS:
            raise ValueError(f"proxy: one of {', '.join(PROXY_KINDS)}")
        if self.country and not _COUNTRY.fullmatch(self.country):
            raise ValueError("country: two lowercase letters, such as us")
        self._check_place()
        if self.exit_os and self.exit_os not in exitos.NAMES:
            raise ValueError(f"exit system: one of {', '.join(exitos.NAMES)}, or empty")
        if self.banned:
            self._check_banned()
        # Whatever the kind: the URL is saved with the profile either way.
        if self.proxy_url or self.proxy_kind == "custom":
            self._check_custom_proxy()

    def _check_place(self) -> None:
        self.region, self.city = place_code(self.region), place_code(self.city)
        for name, value, needs in (
            ("region", self.region, self.country),
            ("city", self.city, self.region),
        ):
            if value and not _PLACE.match(value):
                raise ValueError(f"{name}: a code from the list of cities, such as new_york")
            if value and not needs:
                other = "country" if name == "region" else "region"
                raise ValueError(f"{name}: needs its {other} too")

    def _check_banned(self) -> None:
        try:
            day = date.fromisoformat(self.banned)
        except ValueError:
            day = None
        if day is None or self.banned != day.isoformat():
            raise ValueError(NOT_A_DAY)

    def _check_custom_proxy(self) -> None:
        _, password = split_password(self.proxy_url)
        parts = urlsplit(self.proxy_url)
        if password:
            raise ValueError("custom proxy: the password goes to the keyring, not the URL")
        if parts.scheme == "socks5" and self.proxy_kind == "custom":
            if parts.username:
                raise ValueError(
                    "custom proxy: browsers take SOCKS5 without a login only; "
                    "use the provider's HTTP port"
                )
            if not (self.timezone and self.locale):
                raise ValueError(
                    "custom proxy: SOCKS5 needs a fixed timezone and language, because "
                    "its exit cannot be looked up"
                )

    @property
    def expected_country(self) -> str:
        """Where the exit has to be: the country the account was opened from, or before
        that the one asked of the proxy. '' for any."""
        return self.pinned_country or (self.country if self.proxy_kind == "nodemaven" else "")

    @property
    def place(self) -> dict[str, str]:
        """What is asked of the NodeMaven gateway about where the exit is."""
        asked = {k: getattr(self, k) for k in ("country", "region", "city")}
        return {k: v for k, v in asked.items() if v and self.proxy_kind == "nodemaven"}

    @property
    def wanted_os(self) -> str:
        """The system the exit has to run, '' for any."""
        return self.exit_os if self.proxy_kind == "nodemaven" else ""

    @property
    def family(self) -> str:
        """Whose browser data the profile holds: Chromium and Chrome share a kind."""
        return "camoufox" if self.engine == "camoufox" else "patchright"


#: host:port or host:port:login:password, as many providers hand their proxies out.
_PLAIN = re.compile(r"^([^\s:/@]+):(\d{1,5})(?::([^:\s]+):(\S+))?$")
_PROXY_FORM = (
    "custom proxy: write it as http://login:password@host:port, or socks5://host:port. "
    "In the login and password, write / as %2F, ? as %3F, # as %23 and % as %25"
)


def split_password(url: str) -> tuple[str, str]:
    """A proxy URL without its password, and the password ('' if none). Anything that is
    not plainly a proxy URL is refused: a misread one could leave the password in the part
    that is saved. The error repeats nothing of the input, for the same reason."""
    url = url.strip()
    if plain := _PLAIN.match(url):
        host, port, user, password = plain.groups()
        login = f"{quote(user, safe='')}:{quote(password, safe='')}@" if user else ""
        url = f"http://{login}{host}:{port}"
    try:
        parts = urlsplit(url)
        port, host = parts.port, parts.hostname or ""
    except ValueError:
        raise ValueError(_PROXY_FORM) from None
    # host:port@login:password, the other way round, reads as a host named after the login.
    swapped = "." not in host and "." in (parts.username or "")
    extra = parts.path not in ("", "/") or parts.query or parts.fragment
    if parts.scheme not in ("http", "socks5") or not (port and host) or swapped or extra:
        raise ValueError(_PROXY_FORM)
    if parts.password and not parts.username:
        raise ValueError(_PROXY_FORM)
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    return f"{parts.scheme}://{netloc}", parts.password or ""


def private_write(path: Path, text: str, new: bool = False) -> None:
    """Write a file only this user can read. On Windows the app's folder sees to that. With
    `new`, one that is there already is left alone: FileExistsError."""
    if not new:
        path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(fd, "w", encoding="utf-8") as file:
        file.write(text)


_SCHEMA = [
    # 1: profiles
    """
    CREATE TABLE profiles (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        data TEXT NOT NULL
    )
    """,
    # 2-5: what happened to them
    *history.SCHEMA,
]
_COLUMNS = {f.name for f in fields(Profile)}
_SETTINGS = threading.Lock()  # one writer of the settings at a time
#: What the form of a new profile starts with: the default, what is allowed, and that in words.
#: `all` opens the form with all its settings shown.
NEW_PROFILES = {
    "country": (
        "",
        lambda v: isinstance(v, str) and (not v or bool(_COUNTRY.fullmatch(v))),
        "two lowercase letters, such as us, or empty for any",
    ),
    "engine": ("patchright", lambda v: v in ENGINES, f"one of {', '.join(ENGINES)}"),
    "all": (False, lambda v: isinstance(v, bool), "true or false"),
}


class Store:
    def __init__(self, root: Path | None = None):
        self.root = (Path(root) if root else home()).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            self.root.chmod(0o700)
        self.db_path = self.root / "profiles.db"
        self._migrate()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @contextmanager
    def alone(self) -> Iterator[sqlite3.Connection]:
        """While this is held, no other process writes to the database or is in here."""
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def _migrate(self) -> None:
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")  # a step and its number go in together
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            for number, statement in enumerate(_SCHEMA[version:], start=version + 1):
                conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {number}")

    def profile_dir(self, profile_id: str) -> Path:
        return self.root / "profiles" / profile_id

    def user_data(self, profile_id: str) -> Path:
        return self.profile_dir(profile_id) / "user-data"

    @staticmethod
    def _load(data: str) -> Profile:
        raw = json.loads(data)
        return Profile(**{k: v for k, v in raw.items() if k in _COLUMNS})

    def add(self, profile: Profile) -> Profile:
        profile.check()
        try:
            with self._db() as conn:
                conn.execute(
                    "INSERT INTO profiles (id, name, data) VALUES (?, ?, ?)",
                    (profile.id, profile.name, json.dumps(asdict(profile))),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"a profile named {profile.name!r} already exists") from exc
        self.user_data(profile.id).mkdir(parents=True, exist_ok=True)
        return profile

    def get(self, profile_id: str) -> Profile:
        with self._db() as conn:
            row = conn.execute("SELECT data FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if row is None:
            raise KeyError(profile_id)
        return self._load(row[0])

    def list(self, folder: str | None = None, tag: str | None = None) -> list[Profile]:
        with self._db() as conn:
            rows = conn.execute("SELECT data FROM profiles ORDER BY name COLLATE NOCASE").fetchall()
        found = [self._load(r[0]) for r in rows]
        if folder is not None:
            found = [p for p in found if p.folder == folder]
        if tag is not None:
            found = [p for p in found if tag in p.tags]
        return found

    def update(self, profile: Profile) -> Profile:
        profile.check()
        moved = self._engine_changed(profile)
        try:
            with self._db() as conn:
                changed = conn.execute(
                    "UPDATE profiles SET name = ?, data = ? WHERE id = ?",
                    (profile.name, json.dumps(asdict(profile)), profile.id),
                ).rowcount
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"a profile named {profile.name!r} already exists") from exc
        if not changed:
            raise KeyError(profile.id)
        if moved:
            self._edit_record(profile.id, engine=profile.family)
        return profile

    def note(self, profile_id: str, kind: str, ip: str | None = None, **data) -> int:
        """Write into the profile's history. Returns the event's number."""
        with self._db() as conn:
            return history.add(conn, profile_id, kind, ip, **data)

    def open_from(self, profile: Profile, ip: str, **data) -> tuple[int, dict | None]:
        """Note that the profile opens from `ip`, unless a profile of its site did before:
        that one is returned instead. One step, so of two starts at once one is told. The
        site is the one `profile` has here, which is the one its browser goes to."""
        profile_id, site = profile.id, profile.site
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            profiles = [replace(p, site=site) if p.id == profile_id else p for p in self.list()]
            other = history.shared(conn, profiles, {profile_id: ip}).get(profile_id)
            if other and not other["kept"]:
                said = {"other": other["name"], "other_id": other["id"]}
                return history.add(conn, profile_id, "shared", ip, **said), other
            return history.add(conn, profile_id, "opened", ip, site, **data), None

    def mark(self, event: int, **data) -> bool:
        """Add to what an event says. False when it is gone."""
        with self._db() as conn:
            return history.mark(conn, event, **data)

    def still_open(self, profile_id: str) -> None:
        """Note that the profile's browser is there now, on the IP it was last seen on."""
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if now := history.present(conn, profile_id):
                history.mark(conn, now[0], until=time.time())

    def moved_to(self, profile: Profile, ip: str, **data) -> None:
        """Note that the open browser goes out through `ip`, if that is news. Its time on
        the IP before ends here; that one counts for `history.MEMORY` from now."""
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = history.present(conn, profile.id)
            if now and now[1].get("ip") == ip:
                return
            if now:
                history.mark(conn, now[0], until=time.time())
            # The open browser is the one that started, on the site it started with.
            site = now[1].get("site", profile.site) if now else profile.site
            if now and "browser" in now[1]:
                data["browser"] = now[1]["browser"]
            history.add(conn, profile.id, "ip", ip, site, up=True, **data)

    def drop_unopened(self, profile_id: str) -> None:
        """Forget starts that ended without a browser: no site saw them."""
        with self._db() as conn:
            history.drop_unopened(conn, profile_id)

    def history_between(self, profile_id: str, start: float, end: float) -> dict:
        with self._db() as conn:
            return history.between(conn, profile_id, start, end)

    def settings(self) -> dict:
        """The app's own settings; a file that cannot be read counts as none."""
        try:
            said = json.loads((self.root / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            said = {}
        said = said if isinstance(said, dict) else {}
        when, new = said.get("copies"), said.get("new_profiles")
        new = new if isinstance(new, dict) else {}
        return {
            "copies": when if when in copies.WHEN else copies.WHEN[0],
            "new_profiles": {
                k: new[k] if k in new and fits(new[k]) else default
                for k, (default, fits, _) in NEW_PROFILES.items()
            },
        }

    def _set(self, change) -> dict:
        """Write the settings with what `change` does to them."""
        ready = self.root / "settings.tmp"
        with _SETTINGS:
            settings = self.settings()
            change(settings)
            ready.write_text(json.dumps(settings), encoding="utf-8")
            os.replace(ready, self.root / "settings.json")
        return settings

    def set_copies(self, when: str) -> None:
        if when not in copies.WHEN:
            raise ValueError(f"when: one of {', '.join(copies.WHEN)}")
        self._set(lambda settings: settings.update(copies=when))

    def set_new_profiles(self, change: dict) -> dict:
        """What the form of a new profile starts with. What is not named stays."""
        for name, value in change.items():
            if name not in NEW_PROFILES:
                raise ValueError(f"{name}: not a setting of new profiles")
            _, fits, rule = NEW_PROFILES[name]
            if not fits(value):
                raise ValueError(f"{name}: {rule}")
        return self._set(lambda s: s["new_profiles"].update(change))["new_profiles"]

    def history(self, profile_id: str, before: int | None = None) -> list[dict]:
        with self._db() as conn:
            return history.of(conn, profile_id, before)

    def last_events(self) -> dict[str, float]:
        with self._db() as conn:
            return history.last_written(conn)

    def last_exits(self, profile_ids: list[str]) -> dict[str, dict]:
        with self._db() as conn:
            return history.last_exits(conn, profile_ids)

    def last_look(self, profile_id: str) -> dict | None:
        with self._db() as conn:
            return history.last_look(conn, profile_id)

    def looks(self, profile_ids: list[str]) -> dict[str, dict]:
        with self._db() as conn:
            return history.looks(conn, profile_ids)

    def shared(self, ips: dict[str, str], profiles: list[Profile] | None = None) -> dict:
        """Which of these profiles, each on its IP, another one of its site was before."""
        profiles = profiles or self.list()
        with self._db() as conn:
            return history.shared(conn, profiles, ips)

    def new_session(self, profile_id: str, session_id: str) -> None:
        """Give the profile another sticky proxy session, and so another exit."""
        self._edit_record(profile_id, session_id=session_id)

    def _engine_changed(self, profile: Profile) -> bool:
        """Whether the profile goes to the other kind of browser. Refused once it has
        browsed: the data of one cannot be read by the other."""
        old = self.get(profile.id)
        if old.family == profile.family:
            return False
        folder = self.profile_dir(profile.id)
        if old.last_used or (folder / "running.lock").exists():
            raise ValueError(
                "engine: this profile's cookies and history belong to its present browser; "
                "make a new profile for the other one"
            )
        return True

    def _edit_record(self, profile_id: str, **values) -> None:
        """Change stealthmaven's own record of the profile, if it has made one yet."""
        record = self.profile_dir(profile_id) / "profile.json"
        if record.exists():
            meta = json.loads(record.read_text(encoding="utf-8"))
            record.write_text(json.dumps({**meta, **values}, indent=2), encoding="utf-8")

    def delete(self, profile_id: str) -> None:
        """Remove the profile and its browser data. Refused while it runs, and the profile
        stays if its data does: cookies must not be left behind with nothing naming them."""
        self.get(profile_id)
        folder = self.profile_dir(profile_id)
        if (folder / "running.lock").exists():
            raise RuntimeError("the profile is running; stop it first")
        going = folder.with_name(f"{profile_id}.deleting")
        if folder.exists():
            try:
                # Fails while any file in it is open, before anything is lost.
                copies.patiently(lambda: folder.rename(going))
            except OSError:
                raise RuntimeError(
                    "another program is using the profile's files; nothing was deleted, try again"
                ) from None
        if going.exists():
            try:
                copies.patiently(lambda: shutil.rmtree(going))
            except OSError:
                raise RuntimeError(
                    f"part of the browser data could not be deleted, in {going}; delete again"
                ) from None
        with self._db() as conn:
            conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            history.delete(conn, profile_id)
