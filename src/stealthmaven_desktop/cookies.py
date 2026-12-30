"""Cookie files people bring from other tools, turned into Playwright cookies.

Two formats: JSON (a list, as Cookie-Editor, EditThisCookie or Playwright export
it) and the Netscape cookies.txt layout. Cookies are kept in the profile folder
until its next start puts them into the browser, then the file is removed.

And back: what an open browser holds, as a JSON file other tools take. Of the cookies a
profile has, only fingerprints are kept, to tell when another one is given the same.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from .store import private_write

PENDING = "pending-cookies.json"
MARKS = "cookie-marks.json"
#: What tells one browser from another: a long unbroken run with a digit in it. Without one a
#: value may be a setting, such as a language or a time zone, which strangers have in common.
TELLING = re.compile(r"(?=[A-Za-z_-]*\d)[\w-]{16,}", re.ASCII)
_SAME_SITE = {
    "lax": "Lax",
    "strict": "Strict",
    "none": "None",
    "no_restriction": "None",
}


def _from_json_item(item: dict) -> dict:
    if not isinstance(item, dict) or not item.get("name") or "value" not in item:
        raise ValueError("each cookie needs a name and a value")
    domain = str(item.get("domain") or "")
    if not domain:
        raise ValueError(f"cookie {item['name']!r} has no domain")
    expires = item.get("expires", item.get("expirationDate"))
    if item.get("session") or expires in (None, "", 0):
        expires = -1
    try:
        stamp = float(expires)
    except (TypeError, ValueError):
        raise ValueError(f"cookie {item['name']!r}: expiry is not a number") from None
    cookie = {
        "name": str(item["name"]),
        "value": str(item["value"]),
        "domain": domain,
        "path": str(item.get("path") or "/"),
        "expires": stamp,
        "httpOnly": bool(item.get("httpOnly", False)),
        "secure": bool(item.get("secure", False)),
    }
    same = _SAME_SITE.get(str(item.get("sameSite") or "").lower())
    if same:
        cookie["sameSite"] = same
        if same == "None":
            cookie["secure"] = True  # browsers drop SameSite=None without Secure
    part = item.get("partitionKey")  # of a site inside another one: which one that is
    if isinstance(part, dict):
        if isinstance(part.get("hasCrossSiteAncestor"), bool):
            cookie["_crHasCrossSiteAncestor"] = part["hasCrossSiteAncestor"]
        part = part.get("topLevelSite")
    if part and isinstance(part, str):
        cookie["partitionKey"] = part
    else:
        cookie.pop("_crHasCrossSiteAncestor", None)
    return cookie


def _from_netscape(text: str) -> list[dict]:
    cookies = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.lstrip()  # the last field may be empty: its tab has to stay
        http_only = line.startswith("#HttpOnly_")
        if http_only:
            line = line[len("#HttpOnly_") :]
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 7:
            raise ValueError(f"line {number}: expected 7 tab-separated fields")
        domain, _subdomains, path, secure, expires, name, value = parts
        try:
            stamp = float(expires)
        except ValueError as exc:
            raise ValueError(f"line {number}: expiry is not a number") from exc
        cookies.append(
            {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path or "/",
                "expires": stamp if stamp > 0 else -1,
                "httpOnly": http_only,
                "secure": secure.upper() == "TRUE",
            }
        )
    return cookies


def parse(text: str) -> list[dict]:
    """Cookies from either format; raises ValueError naming what is wrong."""
    text = text.removeprefix("\ufeff")
    stripped = text.lstrip()
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError as exc:
            raise ValueError("the JSON does not parse") from exc
        if isinstance(data, dict):
            data = data.get("cookies", [])
        if not isinstance(data, list):
            raise ValueError("expected a JSON list of cookies")
        cookies = [_from_json_item(item) for item in data]
    else:
        cookies = _from_netscape(text)
    if not cookies:
        raise ValueError("no cookies found")
    return cookies


def _key(c: dict) -> tuple:
    """What a browser tells two cookies apart by."""
    site = c.get("partitionKey")
    return c["name"], c["domain"], c["path"], site, site and c.get("_crHasCrossSiteAncestor", True)


def queue(folder: Path, cookies: list[dict]) -> int:
    """Add cookies for the next start; a later file replaces earlier cookies of the same key."""
    path = folder / PENDING
    kept = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    merged = {_key(c): c for c in [*kept, *cookies]}
    private_write(path, json.dumps(list(merged.values())))
    return len(merged)


def marks(cookies: list[dict]) -> dict[str, str]:
    """Fingerprints of the cookies that tell one browser from another, each with its domain.
    A value cannot be read back from one."""
    found = {}
    for c in cookies:
        if TELLING.search(c["value"]):
            domain = c["domain"].lstrip(".").lower()
            text = json.dumps([domain, c["name"], c["value"]])
            found[hashlib.sha256(text.encode()).hexdigest()] = domain
    return found


def remember(folder: Path, cookies: list[dict]) -> None:
    """Keep the fingerprints of what the profile's browser holds now."""
    _keep(folder, marks(cookies))


def _keep(folder: Path, found: dict[str, str]) -> None:
    ready = folder / "cookie-marks.tmp"
    private_write(ready, json.dumps(found))
    os.replace(ready, folder / MARKS)


def _read_marks(folder: Path, name: str = MARKS, read=dict) -> dict[str, str]:
    """Fingerprints from a file. One that cannot be read counts as none."""
    try:
        return read(json.loads((folder / name).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def known(folder: Path) -> dict[str, str]:
    """Fingerprints of the profile's cookies: in its browser when that was last open, and
    waiting for its next start."""
    return {**_read_marks(folder), **_read_marks(folder, PENDING, marks)}


_AS_EXPORTED = {"Lax": "lax", "Strict": "strict", "None": "no_restriction"}


def as_file(cookies: list[dict]) -> str:
    """The browser's cookies as Cookie-Editor writes them, which most tools can read."""
    items = []
    for c in cookies:
        item = {k: c[k] for k in ("domain", "name", "value", "path", "httpOnly", "secure")}
        item["hostOnly"] = not c["domain"].startswith(".")
        item["sameSite"] = _AS_EXPORTED.get(c.get("sameSite"), "unspecified")
        item["session"] = c.get("expires", -1) <= 0
        if not item["session"]:
            item["expirationDate"] = c["expires"]
        if c.get("partitionKey"):
            inside = c.get("_crHasCrossSiteAncestor", True)
            item["partitionKey"] = {
                "topLevelSite": c["partitionKey"],
                "hasCrossSiteAncestor": inside,
            }
        items.append(item)
    return json.dumps(items, indent=2, ensure_ascii=False)


def free_name(folder: Path, name: str) -> Path:
    """`name` in the folder, with a number when a file there has it."""
    name = Path(name)
    target, n = folder / name.name, 1
    while target.exists():
        target, n = folder / f"{name.stem} ({n}){name.suffix}", n + 1
    return target


def save(folder: Path, profile_name: str, cookies: list[dict]) -> Path:
    """Write the cookies to a new file in `folder`, which only this user can read."""
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", profile_name)
    title = title.encode()[:180].decode(errors="ignore")  # names of files have a limit
    folder.mkdir(parents=True, exist_ok=True)
    text = as_file(cookies)
    while True:
        target = free_name(folder, f"cookies of {title} {date.today().isoformat()}.json")
        try:
            private_write(target, text, new=True)
            return target
        except FileExistsError:  # taken since it was looked up
            continue
        except BaseException:
            target.unlink(missing_ok=True)  # half of the logins, under a name that says all
            raise


def load_into(context, folder: Path) -> tuple[int, list[str]]:
    """Put the queued cookies into the browser and remove the file. Returns how many went
    in and the names of those the browser refused: one bad cookie does not cost the rest."""
    path = folder / PENDING
    if not path.exists():
        return 0, []
    cookies = json.loads(path.read_text(encoding="utf-8"))
    taken, refused = cookies, []
    try:
        context.add_cookies(cookies)
    except Exception:  # noqa: BLE001 - all or nothing; find the ones it will not take
        taken = []
        for cookie in cookies:
            try:
                context.add_cookies([cookie])
                taken.append(cookie)
            except Exception:  # noqa: BLE001
                refused.append(cookie["name"])
    # Before they are gone from here: another profile may be given them.
    _keep(folder, {**_read_marks(folder), **marks(taken)})
    path.unlink()
    return len(taken), refused
