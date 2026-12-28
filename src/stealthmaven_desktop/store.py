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
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ENGINES = ("patchright", "chrome", "camoufox")
PROXY_KINDS = ("nodemaven", "custom", "none")
_NAME = re.compile(r"^\S(.{0,98}\S)?$")
_COUNTRY = re.compile(r"^[a-z]{2}$")


def home() -> Path:
    """The app's data folder. `STEALTHMAVEN_DESKTOP_HOME` overrides it."""
    override = os.environ.get("STEALTHMAVEN_DESKTOP_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "stealthmaven-desktop"
    return Path.home() / ".local" / "share" / "stealthmaven-desktop"


@dataclass
class Profile:
    name: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    folder: str = ""
    tags: list[str] = field(default_factory=list)
    notes: str = ""
    engine: str = "patchright"
    proxy_kind: str = "nodemaven"
    #: NodeMaven: two-letter country, optional region and city as the gateway names them.
    country: str = ""
    region: str = ""
    city: str = ""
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
    created: float = field(default_factory=time.time)
    last_used: float = 0.0

    def check(self) -> None:
        if not _NAME.match(self.name):
            raise ValueError("name: 1-100 characters, no leading or trailing spaces")
        if self.engine not in ENGINES:
            raise ValueError(f"engine: one of {', '.join(ENGINES)}")
        if self.proxy_kind not in PROXY_KINDS:
            raise ValueError(f"proxy: one of {', '.join(PROXY_KINDS)}")
        if self.country and not _COUNTRY.match(self.country):
            raise ValueError("country: two lowercase letters, such as us")
        if self.proxy_kind == "custom":
            self._check_custom_proxy()

    def _check_custom_proxy(self) -> None:
        parts = urlsplit(self.proxy_url)
        if parts.scheme not in ("http", "socks5") or not parts.hostname or not parts.port:
            raise ValueError("custom proxy: http:// or socks5:// with a host and a port")
        if parts.password:
            raise ValueError("custom proxy: the password goes to the keyring, not the URL")
        if parts.scheme == "socks5":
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
    def family(self) -> str:
        """Whose browser data the profile holds: Chromium and Chrome share a kind."""
        return "camoufox" if self.engine == "camoufox" else "patchright"


def split_password(url: str) -> tuple[str, str]:
    """`url` without its password, and the password ('' if none)."""
    parts = urlsplit(url)
    if not parts.password:
        return url, ""
    user = parts.username or ""
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{user}@{host}" if user else host
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit(
        (parts.scheme, netloc, parts.path, parts.query, parts.fragment)
    ), parts.password


_SCHEMA = [
    # 1: profiles
    """
    CREATE TABLE profiles (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        data TEXT NOT NULL
    )
    """,
]
_COLUMNS = {f.name for f in fields(Profile)}


class Store:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else home()
        self.root.mkdir(parents=True, exist_ok=True)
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

    def _migrate(self) -> None:
        with self._db() as conn:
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
        self._follow_engine(profile)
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
        return profile

    def _follow_engine(self, profile: Profile) -> None:
        """A profile that has browsed keeps its kind of browser: the data of one cannot be
        read by the other. Before that, stealthmaven's own record is moved along."""
        old = self.get(profile.id)
        if old.family == profile.family:
            return
        folder = self.profile_dir(profile.id)
        if old.last_used or (folder / "running.lock").exists():
            raise ValueError(
                "engine: this profile's cookies and history belong to its present browser; "
                "make a new profile for the other one"
            )
        record = folder / "profile.json"
        if record.exists():
            meta = json.loads(record.read_text(encoding="utf-8"))
            meta["engine"] = profile.family
            record.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def delete(self, profile_id: str) -> None:
        """Remove the profile and its browser data. Refused while it runs."""
        if (self.profile_dir(profile_id) / "running.lock").exists():
            raise RuntimeError("the profile is running; stop it first")
        with self._db() as conn:
            gone = conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,)).rowcount
        if not gone:
            raise KeyError(profile_id)
        shutil.rmtree(self.profile_dir(profile_id), ignore_errors=True)
