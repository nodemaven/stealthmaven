"""Check a profile's proxy before starting it: where does it exit, and how fast.

Uses the same sticky NodeMaven session the profile's browser will use, so the
answer is about that profile's exit, not a random one.
"""

from __future__ import annotations

import os
import time
from urllib.parse import urlsplit

from .keystore import Secrets, nodemaven_login
from .store import Profile, Store


def _session(store: Store, profile: Profile) -> tuple[str, str]:
    """The profile's sticky session id and tag, as stealthmaven keeps them."""
    from stealthmaven import profiles
    from stealthmaven.proxy import new_session_id

    os.environ["STEALTHMAVEN_HOME"] = str(store.root)
    saved = profiles.open_or_create(profile.id, new_session_id, profile.family)
    return saved.session_id, saved.session_tag


def upstream(store: Store, secrets: Secrets | None, profile: Profile) -> dict[str, str] | None:
    """The proxy the profile's browser goes out through, as server / username / password;
    None for no proxy."""
    if profile.proxy_kind == "none":
        return None
    session_id, tag = _session(store, profile)
    if profile.proxy_kind == "custom":
        from stealthmaven.proxy import ProxyTemplate

        from .child import launch_options

        password = secrets.get(Secrets.proxy_key(profile.id)) if secrets else ""
        url = launch_options(profile, password or "")["proxy"]
        return ProxyTemplate(url).for_session(session_id)
    login, password = nodemaven_login(secrets)
    if not (login and password):
        raise RuntimeError("no NodeMaven proxy login saved; add it with the NodeMaven login button")
    from nodemaven import Proxy

    params = {"country": profile.country} if profile.country else {}
    return Proxy(login=login, password=password, **params).session(tag + session_id).playwright()


def check(store: Store, secrets: Secrets | None, profile: Profile) -> dict:
    from stealthmaven import geo
    from stealthmaven.relay import Relay, explain_failure

    proxy = upstream(store, secrets, profile)
    if proxy and urlsplit(proxy["server"]).scheme != "http":
        return {"ok": False, "error": "a SOCKS5 exit cannot be looked up; start the profile"}
    # The lookup itself cannot log in to a proxy; the relay does, as it does for the browser.
    relay = Relay(proxy) if proxy else None
    started = time.monotonic()
    try:
        found = geo.lookup(relay.start() if relay else None, timeout=20)
        took = int((time.monotonic() - started) * 1000)
    except Exception as exc:  # noqa: BLE001 - shown to the user; neither message has the login
        return {"ok": False, "error": explain_failure(relay) or str(exc)[:200]}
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
    if profile.pinned_country and country != profile.pinned_country:
        result["warning"] = f"the profile is pinned to {profile.pinned_country}"
    return result
