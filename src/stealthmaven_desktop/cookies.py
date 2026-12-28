"""Cookie files people bring from other tools, turned into Playwright cookies.

Two formats: JSON (a list, as Cookie-Editor, EditThisCookie or Playwright export
it) and the Netscape cookies.txt layout. Cookies are kept in the profile folder
until its next start puts them into the browser, then the file is removed.
"""

from __future__ import annotations

import json
from pathlib import Path

from .store import private_write

PENDING = "pending-cookies.json"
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


def queue(folder: Path, cookies: list[dict]) -> int:
    """Add cookies for the next start; a later file replaces earlier cookies of the same key."""
    path = folder / PENDING
    kept = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    key = lambda c: (c["name"], c["domain"], c["path"])  # noqa: E731
    merged = {key(c): c for c in kept}
    merged.update({key(c): c for c in cookies})
    private_write(path, json.dumps(list(merged.values())))
    return len(merged)


def load_into(context, folder: Path) -> tuple[int, list[str]]:
    """Put the queued cookies into the browser and remove the file. Returns how many went
    in and the names of those the browser refused: one bad cookie does not cost the rest."""
    path = folder / PENDING
    if not path.exists():
        return 0, []
    cookies = json.loads(path.read_text(encoding="utf-8"))
    refused = []
    try:
        context.add_cookies(cookies)
    except Exception:  # noqa: BLE001 - all or nothing; find the ones it will not take
        for cookie in cookies:
            try:
                context.add_cookies([cookie])
            except Exception:  # noqa: BLE001
                refused.append(cookie["name"])
    path.unlink()
    return len(cookies) - len(refused), refused
