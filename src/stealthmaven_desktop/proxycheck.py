"""Check a profile's proxy before starting it: where does it exit, and how fast.

Uses the same sticky NodeMaven session the profile's browser will use, so the
answer is about that profile's exit, not a random one.
"""

from __future__ import annotations

import os
import time
from urllib.parse import urlsplit

from . import exitos
from .keystore import Secrets, nodemaven_login
from .store import Profile, Store


def session(store: Store, profile: Profile) -> tuple[str, str]:
    """The profile's sticky session id and tag, as stealthmaven keeps them."""
    from stealthmaven import profiles
    from stealthmaven.proxy import new_session_id

    os.environ["STEALTHMAVEN_HOME"] = str(store.root)
    saved = profiles.open_or_create(profile.id, new_session_id, profile.family)
    return saved.session_id, saved.session_tag


def upstream(
    store: Store, secrets: Secrets | None, profile: Profile, other: str = ""
) -> dict[str, str] | None:
    """The proxy the profile's browser goes out through, as server / username / password;
    None for no proxy. With `other`, that NodeMaven session instead of the profile's own."""
    if profile.proxy_kind == "none":
        return None
    if profile.proxy_kind == "custom":
        from stealthmaven.proxy import ProxyTemplate

        from .child import launch_options

        password = secrets.get(Secrets.proxy_key(profile.id)) if secrets else ""
        url = launch_options(profile, password or "")["proxy"]
        return ProxyTemplate(url).for_session(session(store, profile)[0])
    login, password = nodemaven_login(secrets)
    if not (login and password):
        raise RuntimeError("no NodeMaven proxy login saved; add it in Settings")
    from nodemaven import Proxy

    if not other:
        session_id, tag = session(store, profile)
        other = tag + session_id
    params = {"country": profile.country} if profile.country else {}
    return Proxy(login=login, password=password, **params).session(other).playwright()


def check(
    store: Store, secrets: Secrets | None, profile: Profile, other: str = "", fits: bool = False
) -> dict:
    """Where the profile's proxy exits, and with `exit_os` set through which system. With
    `fits`, an exit that is not what the profile asks for is not ok."""
    from stealthmaven import geo
    from stealthmaven.relay import Relay, explain_failure

    proxy = upstream(store, secrets, profile, other)
    if proxy and urlsplit(proxy["server"]).scheme != "http":
        return {"ok": False, "error": "a SOCKS5 exit cannot be looked up; start the profile"}
    # The lookup itself cannot log in to a proxy; the relay does, as it does for the browser.
    relay = Relay(proxy) if proxy else None
    started = time.monotonic()
    system = None
    try:
        url = relay.start() if relay else None
        if profile.wanted_os:
            system = exitos.read(url)
            if fits and (not system or system[0] != profile.wanted_os):
                why = "" if system else explain_failure(relay) or ""
                return {"ok": False, "error": why, "os": system and system[0]}
            started = time.monotonic()
        found = geo.lookup(url, timeout=20)
        took = int((time.monotonic() - started) * 1000)
    except Exception as exc:  # noqa: BLE001 - shown to the user; neither message has the login
        refused = explain_failure(relay)
        # Without a word against the proxy, it is the lookup that failed, past the proxy.
        return {"ok": False, "error": refused or str(exc)[:200], "proxy_failed": bool(refused)}
    finally:
        if relay:
            relay.stop()
    country = found.country.lower()
    result = {
        "ok": True,
        "ip": found.ip,
        "country": country,
        "city": found.city or "",
        "timezone": found.timezone,
        "ms": took,
    }
    expected = profile.expected_country
    if expected and country != expected:
        result["warning"] = f"the profile has to exit in {expected}"
    if profile.wanted_os:
        # Two connections: only when both came from one address is the system this exit's.
        result["steady"] = not system or system[1] == found.ip
        result["os"] = system[0] if system and result["steady"] else None
        if fits and ("warning" in result or not result["os"]):
            return {**result, "ok": False}
    return result
