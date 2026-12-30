"""What happened to each profile, and which profiles one site has seen on one IP.

A site that meets two accounts on one IP can connect them. So every opening is kept with
the IP it went out through, and an IP counts as shared when a profile of the same site is on
it, or was within `MEMORY`. The one that came there first keeps it; the later one is told.
"""

from __future__ import annotations

import ipaddress
import json
import sqlite3
import time
from urllib.parse import urlsplit

#: How long an opening from an IP counts against another profile, in seconds.
MEMORY = 30 * 86400
#: How long a start may take before its line stops counting, should nobody have removed it.
STARTING = 3700.0
#: How many events of a profile are handed out at once.
PAGE = 200
#: How long a time may be asked for at once, in seconds.
SPAN = 31 * 86400

#: The events that say where a profile goes out. SQLite takes an index for them only when a
#: query has these very words. Openings without an IP, as with SOCKS5, are left out.
_ABOUT_EXITS = "(net IS NOT NULL OR kind IN ('new-ip', 'changed'))"

SCHEMA = [
    """
    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile TEXT NOT NULL,
        at REAL NOT NULL,
        kind TEXT NOT NULL,
        net TEXT,
        data TEXT NOT NULL,
        written REAL NOT NULL
    )
    """,
    "CREATE INDEX events_by_profile ON events (profile, id, written)",
    "CREATE INDEX events_by_net ON events (net, at) WHERE net IS NOT NULL",
    f"CREATE INDEX events_by_exit ON events (profile, id) WHERE {_ABOUT_EXITS}",
]


#: Second-level names under which countries hand out domains, as in shop.co.uk.
_SHARED_NAMES = {"ac", "co", "com", "edu", "go", "gob", "gov", "ne", "net", "nom", "or", "org"}

#: Fields whose change sends a profile out elsewhere, beside those of its proxy.
ELSEWHERE = ("country", "region", "city")
#: Fields whose change makes the browser say something else of itself.
SAYS = ("engine", "timezone", "locale")


def site_of(text: str) -> str:
    """The host in what a person typed or pasted as a site, with a port of its own. '' for
    nothing."""
    text = text.strip().lower()
    if not text:
        return ""
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        host, port = "", None
    if "." not in host.strip(".") or ":" in host or any(c.isspace() for c in host):
        raise ValueError("site: write it as in the address bar, such as facebook.com")
    return f"{host}:{port}" if port and port not in (80, 443) else host


def owner_of(site: str) -> str:
    """The domain somebody registered: shop.example for ads.shop.example. Sites under one
    are run by one company, which sees them all."""
    host = site.partition(":")[0]
    labels = host.split(".")
    if labels[-1].isdigit():  # an address
        return host
    of_a_country = len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in _SHARED_NAMES
    return ".".join(labels[-3 if of_a_country else -2 :])


def same_site(one: str, other: str) -> bool:
    return bool(one and other) and owner_of(one) == owner_of(other)


def net_of(ip: str | None) -> str | None:
    """What a site takes for one connection: the address, or for IPv6 its /64."""
    try:
        address = ipaddress.ip_address(ip or "")
    except ValueError:
        return None
    if address.version == 4:
        return str(address)
    return str(ipaddress.ip_network((address, 64), strict=False))


def add(
    conn: sqlite3.Connection,
    profile_id: str,
    kind: str,
    ip: str | None = None,
    site: str = "",
    **data,
) -> int:
    """`site` is the profile's at an opening; it comes with whatever makes an IP count."""
    if ip:
        data["ip"] = ip
    net = net_of(ip) if kind in ("opened", "ip") else None
    if net:
        data["site"] = site
    now = time.time()
    sql = "INSERT INTO events (profile, at, kind, net, data, written) VALUES (?, ?, ?, ?, ?, ?)"
    return conn.execute(sql, (profile_id, now, kind, net, json.dumps(data), now)).lastrowid


def mark(conn: sqlite3.Connection, event: int, **data) -> bool:
    """Add to what an event says. False when it is gone."""
    row = conn.execute("SELECT data FROM events WHERE id = ?", (event,)).fetchone()
    if row:
        new = json.dumps({**json.loads(row[0]), **data})
        sql = "UPDATE events SET data = ?, written = ? WHERE id = ?"
        conn.execute(sql, (new, time.time(), event))
    return bool(row)


def of(
    conn: sqlite3.Connection, profile_id: str, before: int | None = None, limit: int = PAGE
) -> list[dict]:
    """The profile's events, the newest first; with `before`, those older than that one."""
    sql = "SELECT id, at, kind, data FROM events WHERE profile = ? AND id < ?"
    newest = 2**63 - 1 if before is None else before
    return _told(conn.execute(f"{sql} ORDER BY id DESC LIMIT ?", (profile_id, newest, limit)))


def _told(rows) -> list[dict]:
    return [{**json.loads(data), "id": n, "at": at, "kind": kind} for n, at, kind, data in rows]


def between(conn: sqlite3.Connection, profile_id: str, start: float, end: float) -> dict:
    """What happened in that time, the newest first, and in `before` the last opening
    before it, to compare with. None there when the profile was not opened before."""
    sql = "SELECT id, at, kind, data FROM events WHERE profile = ?"
    rows = conn.execute(f"{sql} AND at >= ? AND at < ? ORDER BY id DESC", (profile_id, start, end))
    old = f"{sql} AND at < ? AND kind IN ('opened', 'ip') ORDER BY id DESC"
    before = (
        e for row in conn.execute(old, (profile_id, start)) for e in _told([row]) if e.get("up")
    )
    return {"events": _told(rows), "before": next(before, None)}


def last_look(conn: sqlite3.Connection, profile_id: str) -> dict | None:
    """What was seen of the browser at the last opening that looked: `look`, with `browser`."""
    sql = "SELECT data FROM events WHERE profile = ? AND kind = 'opened' ORDER BY id DESC"
    for (data,) in conn.execute(sql, (profile_id,)):
        said = json.loads(data)
        if said.get("look"):
            return {**said["look"], "browser": said.get("browser")}
    return None


def looks(conn: sqlite3.Connection, profile_ids: list[str]) -> dict[str, dict]:
    """For each profile what its last opening saw of its browser. Not when there was nothing
    seen then, and not after a change of its IP, its browser or what that says: it has to be
    looked at again."""
    found = {}
    sql = (
        "SELECT kind, data FROM events WHERE profile = ? "
        "AND kind IN ('opened', 'ip', 'new-ip', 'changed') ORDER BY id DESC"
    )
    for pid in profile_ids:
        for kind, data in conn.execute(sql, (pid,)):  # ends after the newest few
            said = json.loads(data)
            if kind == "opened" and said.get("up"):
                if said.get("look"):
                    found[pid] = said["look"]
                break
            if kind in ("ip", "new-ip") or _said_otherwise(said.get("fields", [])):
                break
    return found


def _said_otherwise(fields: list[str]) -> bool:
    return any(f in (*ELSEWHERE, *SAYS) or f.startswith("proxy_") for f in fields)


def drop_unopened(conn: sqlite3.Connection, profile_id: str) -> None:
    """Remove what starts that ended without a browser had written."""
    sql = "SELECT id, data FROM events WHERE profile = ? AND kind = 'opened'"
    for event, data in conn.execute(sql, (profile_id,)).fetchall():
        if not json.loads(data).get("up"):
            conn.execute("DELETE FROM events WHERE id = ?", (event,))


def present(conn: sqlite3.Connection, profile_id: str) -> tuple[int, dict] | None:
    """The event of the IP the open browser is on: its opening, or a later change of IP."""
    sql = "SELECT id, data FROM events WHERE profile = ? AND kind IN ('opened', 'ip')"
    row = conn.execute(f"{sql} ORDER BY id DESC LIMIT 1", (profile_id,)).fetchone()
    return (row[0], json.loads(row[1])) if row else None


def delete(conn: sqlite3.Connection, profile_id: str) -> None:
    """Remove the profile's events, and its name from those of others."""
    conn.execute("DELETE FROM events WHERE profile = ?", (profile_id,))
    sql = "SELECT id, data FROM events WHERE kind IN ('shared', 'same-cookies')"
    for event, data in conn.execute(sql).fetchall():
        said = json.loads(data)
        if said.get("other_id") == profile_id:
            mark(conn, event, other="", other_id="")


def last_written(conn: sqlite3.Connection) -> dict[str, float]:
    """When each profile's history last changed."""
    return dict(conn.execute("SELECT profile, MAX(written) FROM events GROUP BY profile"))


def last_exits(conn: sqlite3.Connection, profile_ids: list[str]) -> dict[str, dict]:
    """Where each profile's browser last went out: ip, country, city, at. Not for one that
    was given another proxy or asked for a new IP since: it will go out elsewhere."""
    found = {}
    sql = (
        "SELECT at, kind, net, data FROM events "
        f"WHERE profile = ? AND {_ABOUT_EXITS} ORDER BY id DESC"
    )
    for pid in profile_ids:
        for at, kind, net, data in conn.execute(sql, (pid,)):  # ends after the newest few
            if kind == "new-ip":
                break
            said = json.loads(data)
            if kind == "changed" and any(
                f in ELSEWHERE or f.startswith("proxy_") for f in said.get("fields", [])
            ):
                break
            if net and said.get("up"):
                place = {k: said.get(k) for k in ("ip", "country", "city")}
                found[pid] = {**place, "at": said.get("until", at)}
                break
    return found


def _stays(conn: sqlite3.Connection, net: str, site: str, known: dict) -> dict[str, tuple]:
    """Which accounts of `site` are on this IP or were within `MEMORY`: profile id -> (order,
    last there). The order is by when the present stay began: one without a longer gap
    between two openings. Openings on `site` go before others, which it did not see. A
    profile that is for another site by now counts by those on this one alone."""
    now = time.time()
    stays: dict[str, tuple[float, float, float]] = {}
    rows = conn.execute("SELECT profile, at, data FROM events WHERE net = ? ORDER BY at", (net,))
    for pid, at, data in rows:
        if pid not in known:
            continue
        said = json.loads(data)
        there = same_site(said.get("site", ""), site)
        if not there and not same_site(known[pid].site, site):
            continue
        if not said.get("up") and now - at > STARTING:
            continue
        came, as_site, last = stays.get(pid, (at, float("inf"), at))
        if at - last > MEMORY:
            came, as_site = at, float("inf")
        if as_site == float("inf") and there:
            as_site = at
        stays[pid] = (came, as_site, max(last, said.get("until", at)))
    return {
        pid: ((as_site, came), last)
        for pid, (came, as_site, last) in stays.items()
        if now - last <= MEMORY
    }


def shared(conn: sqlite3.Connection, profiles: list, ips: dict[str, str]) -> dict[str, dict]:
    """For each profile id in `ips`, the profile of its site that came to that IP before it,
    if there is one. `kept` says that the person let the two share it."""
    known = {p.id: p for p in profiles}
    found, stays = {}, {}
    for pid, ip in ips.items():
        net = net_of(ip)
        mine = known.get(pid)
        if not mine or not mine.site or not net:
            continue
        key = net, owner_of(mine.site)
        if key not in stays:
            stays[key] = _stays(conn, net, mine.site, known)
        since = stays[key].get(pid, ((float("inf"), float("inf")), 0))[0]
        earlier = [
            (f"{other} {net}" in mine.shares, order, last, known[other])
            for other, (order, last) in stays[key].items()
            if other != pid and order < since
        ]
        if earlier:
            kept, _, last, other = min(earlier, key=lambda e: e[:2])  # one not allowed first
            said = {"id": other.id, "name": other.name, "at": last, "kept": kept}
            found[pid] = {**said, "banned": other.banned}
    return found
