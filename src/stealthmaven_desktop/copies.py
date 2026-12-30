"""Copies of a profile's browser data, to go back to when it is damaged.

A copy is one file in the profile's folder, made when the browser has closed. It holds
cookies, logins, tabs and what sites keep, without what the browser can fetch again.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

#: When a copy is made: at every close, at the first one of a day, or never.
WHEN = ("close", "day", "never")
#: How many of the newest copies are kept: a person who opens a damaged profile and closes
#: it again still has the one before.
NEWEST = 2
#: Of how many days the last copy is kept besides.
DAYS = 3
#: How long what was there before a going back is kept, in seconds.
UNDO = 7 * 86400
#: What has to stay free on the disk, in bytes.
SPARE = 10**9

#: Folders at the top of the browser data, or in a Chromium profile there, that hold
#: caches, reports and downloads of the browser's own.
_LEFT_OUT = {
    "browsermetrics",
    "cache",
    "cache2",
    "code cache",
    "component_crx_cache",
    "crashpad",
    "crashes",
    "dawngraphitecache",
    "dawnwebgpucache",
    "extensions_crx_cache",
    "gpucache",
    "graphitedawncache",
    "grshadercache",
    "optimization_guide_model_store",
    "safebrowsing",
    "shader-cache",
    "shadercache",
    "startupcache",
    "thumbnails",
}
_LOCKS = {"lockfile", "parent.lock", ".parentlock"}


def patiently(action, attempts: int = 5) -> None:
    """An antivirus or a closing browser holds a file for a moment only."""
    for left in reversed(range(attempts)):
        try:
            return action()
        except OSError:
            if not left:
                raise
            time.sleep(0.3)


def _files(data: Path) -> list[Path]:
    found = []
    for folder, inside, names in os.walk(data):
        depth = len(Path(folder).relative_to(data).parts)
        if depth < 2:
            inside[:] = [d for d in inside if d.lower() not in _LEFT_OUT]
        for name in names:
            path = Path(folder, name)
            own = name in _LOCKS or name.startswith("BrowserMetrics")
            if not (depth == 0 and own) and path.is_file() and not path.is_symlink():
                found.append(path)
    return found


def _said(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def crashed(data: Path) -> bool:
    """Whether the browser did not close in order. Such data may be the damaged one, and
    must not take the place of a good copy. Both browsers write down how they ended."""
    chromium, firefox = data / "Default" / "Preferences", data / "sessionCheckpoints.json"
    if chromium.exists():
        said = _said(chromium)
        ended = said.get("profile") if isinstance(said, dict) else None
        return not isinstance(ended, dict) or ended.get("exit_type") != "Normal"
    if firefox.exists():
        said = _said(firefox)
        return not isinstance(said, dict) or not said.get("profile-before-change")
    return False


def listed(folder: Path) -> list[dict]:
    """The profile's copies, the newest first. `undo` is what was there before going back."""
    found = []
    for path in (folder / "copies").glob("*.zip"):
        at, _, undo = path.stem.partition("-")
        try:
            size = path.stat().st_size
        except OSError:  # thinned out this moment
            continue
        if at.isdigit():
            found.append({"id": path.stem, "at": int(at), "size": size, "undo": bool(undo)})
    return sorted(found, key=lambda c: c["at"], reverse=True)


def _day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))


def _thin_out(folder: Path, keep: str = "") -> None:
    """Leave the `NEWEST` copies, the last one of each of `DAYS` days, and what was there
    before each going back: a person may try one copy after another. Those go after
    `UNDO`, but for the newest."""
    days: set[str] = set()
    seen = undone = 0
    for copy in listed(folder):
        if copy["undo"]:
            undone += 1
            extra = undone > 1 and time.time() - copy["at"] > UNDO
        else:
            day = _day(copy["at"])
            extra = seen >= NEWEST and (day in days or len(days) >= DAYS)
            days.add(day)
            seen += 1
        if extra and copy["id"] != keep:
            (folder / "copies" / f"{copy['id']}.zip").unlink(missing_ok=True)


def _read(file: Path) -> None:
    with file.open("rb") as opened:
        while opened.read(1 << 20):
            pass


def _pack(pack: zipfile.ZipFile, data: Path, files: list[Path], unread: list | None) -> None:
    for file in files:
        try:
            # After one that stays unreadable, the others get no second try: there may be many.
            patiently(lambda file=file: _read(file), 1 if unread else 5)
        except OSError:
            if unread is None:
                raise
            unread.append(file)  # damaged data is why a person goes back
            continue
        pack.write(file, file.relative_to(data))


def make(
    folder: Path, undo: bool = False, keep: str = "", unread: list | None = None
) -> str | None:
    """Copy the browser data in the profile's `folder`, which no browser may be using.
    Returns the copy's id, None when there is nothing to copy. A file that cannot be read
    goes to `unread`; without that list it is an error."""
    data, copies = folder / "user-data", folder / "copies"
    files = _files(data)
    if not files:
        return None
    copies.mkdir(exist_ok=True)
    for left in copies.glob("*.part"):
        left.unlink()  # of a copy that was cut short
    if shutil.disk_usage(copies).free < sum(f.stat().st_size for f in files) + SPARE:
        raise OSError("too little space on the disk")
    at = int(time.time())
    while list(copies.glob(f"{at}*.zip")):
        at += 1
    name = f"{at}-undo" if undo else str(at)
    part = copies / f"{name}.part"
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with (
            open(fd, "wb") as out,
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, 1, strict_timestamps=False) as pack,
        ):
            _pack(pack, data, files, unread)
        os.replace(part, copies / f"{name}.zip")
    finally:
        part.unlink(missing_ok=True)
    _thin_out(folder, keep)
    return name


def after_close(folder: Path, when: str, saving: Callable[[], None]) -> str:
    """Make the copy that is due once the browser has closed. `saving` is called before one
    is. Returns why a copy that was due was not made, or ''."""
    try:
        made = [c for c in listed(folder) if not c["undo"]]
        today = bool(made) and _day(made[0]["at"]) == _day(time.time())
        if when == "never" or (when == "day" and today):
            return ""
        if crashed(folder / "user-data"):
            return "the browser did not close in order"
        saving()
        make(folder)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"no copy made: {exc}", file=sys.stderr)
        return str(getattr(exc, "strerror", None) or exc)  # without a path
    return ""


def settle(folder: Path) -> None:
    """Finish or undo a change of the browser data that was cut short."""
    data, old, new = (folder / n for n in ("user-data", "user-data.old", "user-data.new"))
    if old.exists() and not data.exists():
        old.rename(data)
    for left in (old, new):
        shutil.rmtree(left, ignore_errors=True)


def go_back(folder: Path, copy: str) -> int:
    """Put the browser data of a copy in place of the present one, which becomes a copy
    itself. Returns how many files of the present one could not be read and are in no copy.
    Raises with nothing changed when it cannot be done."""
    unread: list[Path] = []
    data, old, new = (folder / n for n in ("user-data", "user-data.old", "user-data.new"))
    settle(folder)
    if new.exists():
        raise OSError("files of an earlier try are in use")
    data.mkdir(exist_ok=True)  # it may be what was lost
    try:
        with zipfile.ZipFile(folder / "copies" / f"{copy}.zip") as pack:
            need = sum(i.file_size for i in pack.infolist())
            if shutil.disk_usage(folder).free < need + SPARE:
                raise OSError("too little space on the disk")
            pack.extractall(new)  # checks each file against its sum
        make(folder, undo=True, keep=copy, unread=unread)
        patiently(lambda: data.rename(old))
        try:
            patiently(lambda: new.rename(data))
        except OSError:
            patiently(lambda: old.rename(data))
            raise
    except RuntimeError as exc:  # zipfile, for a kind of file it cannot open
        raise zipfile.BadZipFile("the copy is damaged") from exc
    finally:
        shutil.rmtree(new, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)
    return len(unread)
