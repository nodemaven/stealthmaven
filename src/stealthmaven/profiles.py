"""Named browser profiles kept on disk.

A profile is a Chromium user-data directory plus the session id of the exit it
was made on, so opening it again asks the gateway for the same sticky exit.
Whether the gateway still has that exit is the gateway's business: the exit is
looked up again on every launch and the identity follows it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .proxy import NODEMAVEN_SESSION_TAG, check_session_tag

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def home() -> Path:
    """STEALTHMAVEN_HOME, else the platform's per-user data folder."""
    override = os.environ.get("STEALTHMAVEN_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "stealthmaven"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "stealthmaven"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "stealthmaven"


@dataclass
class Profile:
    name: str
    path: Path
    session_id: str
    created: float
    engine: str = "patchright"
    #: The NodeMaven session tag the profile was made with. It is part of the
    #: gateway username, so keeping it keeps the profile's exit; profiles saved
    #: before tags varied used the plain one.
    session_tag: str = NODEMAVEN_SESSION_TAG

    @property
    def user_data(self) -> Path:
        return self.path / "user-data"

    def save(self) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        meta = {
            "name": self.name,
            "session_id": self.session_id,
            "created": self.created,
            "engine": self.engine,
            "session_tag": self.session_tag,
        }
        (self.path / "profile.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _check(name: str) -> None:
    if not _NAME.match(name):
        raise ValueError(
            "profile name: letters, digits, '.', '_' and '-', up to 64 characters, "
            "starting with a letter or digit"
        )


def open_or_create(
    name: str, new_session_id, engine: str = "patchright", session_tag: str = NODEMAVEN_SESSION_TAG
) -> Profile:
    """A profile belongs to one engine: a Chromium profile directory is not a Firefox one.
    A new profile keeps `session_tag`; an existing one keeps the tag it was made with."""
    _check(name)
    path = home() / "profiles" / name
    meta_file = path / "profile.json"
    if meta_file.exists():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        made_by = meta.get("engine", "patchright")
        if made_by != engine:
            raise ValueError(f"profile {name} was made by the {made_by} engine, not {engine}")
        return Profile(
            name,
            path,
            meta["session_id"],
            meta.get("created", 0.0),
            made_by,
            meta.get("session_tag", NODEMAVEN_SESSION_TAG),
        )
    check_session_tag(session_tag)  # it is saved, so a bad one would break every later launch
    profile = Profile(name, path, new_session_id(), time.time(), engine, session_tag)
    profile.save()
    return profile


def list_profiles() -> list[Profile]:
    root = home() / "profiles"
    found = []
    for meta_file in sorted(root.glob("*/profile.json")):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        found.append(
            Profile(
                meta["name"],
                meta_file.parent,
                meta["session_id"],
                meta.get("created", 0.0),
                meta.get("engine", "patchright"),
                meta.get("session_tag", NODEMAVEN_SESSION_TAG),
            )
        )
    return found


def delete(name: str) -> bool:
    _check(name)
    path = home() / "profiles" / name
    if not (path / "profile.json").exists():
        return False
    shutil.rmtree(path)
    return True
