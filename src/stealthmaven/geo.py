"""What the exit looks like from outside: its address, country, timezone and place.

Asked through the browser's own proxy session before the browser starts, so the
answer describes the exit the browser will use. The answer is one small JSON
document from ipinfo.io; IPINFO_TOKEN, when set, is sent with it for accounts
whose plan needs one.
"""

from __future__ import annotations

import http.client
import json
import os
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

TIMEOUT = 15.0
IPINFO = "https://ipinfo.io/json"


class LookupFailed(RuntimeError):
    """No service answered with a usable country and timezone."""


@dataclass(frozen=True)
class Exit:
    ip: str
    country: str  # ISO 3166-1 alpha-2, upper case
    timezone: str  # IANA name
    latitude: float | None = None
    longitude: float | None = None
    city: str | None = None
    source: str = ""


def parse_ipinfo(data: dict) -> Exit | None:
    country, timezone = data.get("country"), data.get("timezone")
    if not data.get("ip") or not country or not timezone:
        return None
    lat = lon = None
    loc = str(data.get("loc") or "")
    if "," in loc:
        try:
            lat, lon = (float(v) for v in loc.split(",", 1))
        except ValueError:
            lat = lon = None
    return Exit(data["ip"], country.upper(), timezone, lat, lon, data.get("city"), "ipinfo.io")


def default_services():
    """The services asked, in order. The token is never part of an error message:
    failures name the host only."""
    token = os.environ.get("IPINFO_TOKEN", "").strip()
    url = IPINFO + (f"?token={quote(token, safe='')}" if token else "")
    return ((url, parse_ipinfo),)


def _connection(url: str, proxy_url: str | None, timeout: float, tls=None):
    """A connection to `url`'s host, through `proxy_url` when given.

    Built by hand rather than through urllib's proxy handling, which consults
    `no_proxy` and the Windows proxy settings and may go around the proxy: the
    answer would then describe this machine instead of the exit."""
    target = urlsplit(url)
    secure = target.scheme == "https"
    port = target.port or (443 if secure else 80)
    if proxy_url is None:
        if secure:
            conn = http.client.HTTPSConnection(target.hostname, port, timeout=timeout, context=tls)
        else:
            conn = http.client.HTTPConnection(target.hostname, port, timeout=timeout)
        return conn, target
    proxy = urlsplit(proxy_url)
    if secure:
        conn = http.client.HTTPSConnection(proxy.hostname, proxy.port, timeout=timeout, context=tls)
        conn.set_tunnel(target.hostname, port)
    else:
        conn = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=timeout)
    return conn, target


def _fetch(url: str, proxy_url: str | None, timeout: float, tls=None) -> dict:
    conn, target = _connection(url, proxy_url, timeout, tls)
    secure = target.scheme == "https"
    path = (target.path or "/") + (f"?{target.query}" if target.query else "")
    # A plain-HTTP request through a proxy names the whole URL.
    request_target = url if (proxy_url and not secure) else path
    try:
        conn.request(
            "GET", request_target, headers={"Accept": "application/json", "Host": target.netloc}
        )
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
        return json.loads(response.read(65536).decode("utf-8"))
    finally:
        conn.close()


def lookup(proxy_url: str | None = None, *, timeout: float = TIMEOUT, services=None) -> Exit:
    """The exit behind `proxy_url` (an unauthenticated HTTP proxy, such as the
    relay), or this machine's own address when it is None."""
    reasons = []
    for url, parse in services if services is not None else default_services():
        try:
            found = parse(_fetch(url, proxy_url, timeout))
        except Exception as exc:  # noqa: BLE001 - any failure moves to the next service
            reasons.append(f"{url.split('/')[2]}: {type(exc).__name__}")
            continue
        if found is not None:
            return found
        reasons.append(f"{url.split('/')[2]}: no country or timezone in the answer")
    raise LookupFailed("could not read the exit's location (" + "; ".join(reasons) + ")")
