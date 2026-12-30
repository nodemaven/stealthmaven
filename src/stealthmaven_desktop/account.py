"""What the NodeMaven dashboard says about the account: traffic left, cities, static IPs.

Asked with the account's dashboard key, from this computer and not through a proxy.
Answers carry passwords, so no error repeats any part of one.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, urlencode

from . import __version__

API = "https://dashboard.nodemaven.com/api/v2/base/"
ISP = "https://api.nodemaven.com/api/v1/isp/"
TIMEOUT = 20
#: The most the server gives at once.
CITIES_PAGE = 1000
ORDERS_PAGE = 100
#: No country or account comes near these; they end a list that never ends by itself.
MOST_CITIES = 20_000
MOST_ORDERS = 1000
_KEY = re.compile(r"[\x21-\x7e]{8,1000}")


class KeyRefused(RuntimeError):
    pass


class Unreachable(RuntimeError):
    """No answer, or not the one asked for. `status` is the HTTP status, 0 for none."""

    def __init__(self, status: int = 0):
        self.status = status
        said = f"answered with an error ({status})" if status else "does not answer"
        super().__init__(f"the NodeMaven dashboard {said}, try again later")


class _Stay(urllib.request.HTTPRedirectHandler):
    """Follows nothing: the key would go along to wherever the redirect points."""

    def redirect_request(self, *args):
        return None


def _get(url: str, key: str) -> Any:
    if not _KEY.fullmatch(key):
        raise KeyRefused("this does not look like a dashboard key")
    headers = {
        "Authorization": f"x-api-key {key}",
        "Accept": "application/json",
        "User-Agent": f"stealthmaven-desktop/{__version__}",
    }
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.build_opener(_Stay).open(request, timeout=TIMEOUT) as answer:
            return json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise KeyRefused(
                "the NodeMaven dashboard refused the key; copy the "
                "present one from Profile in the dashboard"
            ) from None
        raise Unreachable(exc.code) from None
    except (OSError, ValueError, http.client.HTTPException):
        # No connection, a timeout, a page instead of data, half an answer.
        raise Unreachable from None


def _rows(found: Any, *names: str) -> list[dict]:
    """The rows under these names in an answer."""
    for name in names:
        found = found.get(name) if isinstance(found, dict) else None
    if not isinstance(found, list):
        raise Unreachable
    return [row for row in found if isinstance(row, dict)]


def me(key: str) -> dict:
    """Bytes of traffic left, whether it is frozen, and whose proxy login this is."""
    said = _get(API + "users/me", key)
    left = said.get("data") if isinstance(said, dict) else None
    if type(left) is not int:  # true is one too, for isinstance
        raise Unreachable
    return {
        "left": max(left, 0),
        "frozen": str(said.get("is_traffic_frozen")).lower() in ("yes", "true"),
        "login": str(said.get("proxy_username", "")),
    }


def cities(key: str, country: str) -> list[dict]:
    """The cities of a country that the proxy can be asked for, by name."""
    rows: list[dict] = []
    while len(rows) < MOST_CITIES:
        ask = {"country__code": country, "limit": CITIES_PAGE, "offset": len(rows)}
        page = _rows(_get(f"{API}locations/cities/?{urlencode(ask)}", key), "results")
        rows += page
        if not page:
            break
    found = {}
    for row in rows:
        region = row.get("region")
        if not isinstance(region, dict) or not (row.get("code") and region.get("code")):
            continue
        city = {
            "city": str(row["code"]),
            "region": str(region["code"]),
            "name": str(row.get("name") or row["code"]),
            "region_name": str(region.get("name") or region["code"]),
            "many": row.get("availability") == "high",
        }
        found[city["region"], city["city"]] = city
    return sorted(found.values(), key=lambda c: (c["name"].casefold(), c["region_name"]))


def static_ips(key: str) -> dict:
    """The IPs of the account's present orders of static proxies, without their logins, and
    how many orders could not be read."""
    orders: list[dict] = []
    for page in range(1, MOST_ORDERS // ORDERS_PAGE + 1):
        try:
            found = _get(f"{ISP}?page={page}&page_size={ORDERS_PAGE}", key)
        except Unreachable as exc:
            if exc.status == 400:  # how an account without static proxies is answered
                return {"ips": [], "unread": 0}
            raise
        rows = _rows(found, "payload", "orders")
        orders += rows
        if len(rows) < ORDERS_PAGE:
            break
    active = [o for o in orders if o.get("status") == "active" and o.get("order_id")]
    with ThreadPoolExecutor(4) as pool:
        of_each = list(pool.map(lambda o: _try_order(key, str(o["order_id"])), active))
    if active and of_each.count(None) == len(active):
        raise Unreachable
    return {
        "unread": of_each.count(None),
        "ips": [
            {
                "order": str(order["order_id"]),
                "id": proxy_id,
                "ip": proxy["ip"],
                "port": proxy["port"],
                "country": str(order.get("country") or "").lower(),
                "city": str(order.get("city_name") or ""),
                "protocol": _protocol(order),
                "expires": str(order.get("provider_expiry_at") or ""),
            }
            for order, ips in zip(active, of_each, strict=True)
            for proxy_id, proxy in (ips or {}).items()
        ],
    }


def static_url(key: str, order: str, proxy_id: str) -> str:
    """The address of one of these IPs, with its login and password. HTTP only."""
    proxy = _order(key, order).get(proxy_id)
    if not proxy:
        raise ValueError("this IP is not in the order any more")
    host = f"[{proxy['ip']}]" if ":" in proxy["ip"] else proxy["ip"]
    login, password = (quote(proxy[k], safe="") for k in ("username", "password"))
    return f"http://{login}:{password}@{host}:{proxy['port']}"


def _protocol(order: dict) -> str:
    """http, socks5, or nothing when the order does not say one of them."""
    said = str(order.get("protocol", "")).lower()
    return {"http": "http", "socks": "socks5", "socks5": "socks5"}.get(said, "")


def _try_order(key: str, order: str) -> dict[str, dict] | None:
    """The same, and None for an order that cannot be read now: the others still can."""
    try:
        return _order(key, order)
    except Unreachable:
        return None


def _order(key: str, order: str) -> dict[str, dict]:
    """An order's IPs that work now, by their ids. None for an order that is gone."""
    try:
        found = _get(ISP + quote(order, safe=""), key)
    except Unreachable as exc:
        if exc.status in (400, 404):
            return {}
        raise
    payload = found.get("payload") if isinstance(found, dict) else None
    ips = payload.get("ips") if isinstance(payload, dict) else None
    if not isinstance(ips, dict):
        raise Unreachable
    good = {}
    for proxy_id, row in ips.items():
        try:
            proxy = {k: str(row[k]) for k in ("username", "password")}
            proxy["ip"] = str(ipaddress.ip_address(row["ip"]))
            proxy["port"] = int(row["port"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 < proxy["port"] < 65536:
            good[proxy_id] = proxy
    return good
