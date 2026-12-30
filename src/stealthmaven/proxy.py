"""Where a browser gets its exit from.

An identity keeps one exit for as long as it lives, so it needs a *sticky*
session: the same exit for every request the browser makes. Most residential
gateways select a sticky exit by putting a session id in the proxy username,
and each spells it differently, so a provider is described by a URL with a
`{session}` placeholder where its id goes:

    http://user-session-{session}:pass@gate.example.com:7000

A URL without the placeholder is accepted and reported as rotating: every
request may leave from a different address, so the timezone and language the
browser was given may describe an exit that is no longer the one in use.
"""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import unquote, urlsplit

PLACEHOLDER = "{session}"
_SCHEMES = ("http", "https", "socks5")

#: Starts every session id sent to NodeMaven's gateway, so NodeMaven can tell this
#: browser's traffic from other traffic on the same account. Nothing else is sent.
NODEMAVEN_SESSION_TAG = "stealthmaven"
#: The same for a browser driven by `stealthmaven mcp`.
NODEMAVEN_MCP_SESSION_TAG = "stealthmavenmcp"
#: The gateway splits its username on hyphens, so a tag is letters and digits only.
_TAG = re.compile(r"[a-z0-9]{1,24}")
#: What examples put where the NodeMaven credentials go, compared case-insensitively.
#: Copied as they are, they reach the gateway, which answers 407, and the first sign
#: of it would be a failed exit lookup on the first page.
PLACEHOLDERS = frozenset({"...", "\u2026", "<proxy username>", "<proxy password>"})


class ProxySource(Protocol):
    """Anything that can hand a browser a proxy for a given session id."""

    sticky: bool

    def for_session(self, session_id: str) -> dict[str, str]:
        """A Playwright `proxy=` dict for this session."""

    def describe(self) -> str:
        """A one-line description that never contains the password."""


def _netloc(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def new_session_id() -> str:
    """Twelve hex characters: legal in every username format seen so far."""
    return secrets.token_hex(6)


@dataclass(frozen=True)
class ProxyTemplate:
    """A proxy URL with an optional `{session}` placeholder."""

    url: str

    def __post_init__(self) -> None:
        # No message here repeats any part of the URL: it carries the password.
        try:
            parts = urlsplit(self.url.replace(PLACEHOLDER, "session"))
            host, port = parts.hostname, parts.port
        except ValueError:
            raise ValueError(
                "proxy URL could not be parsed; percent-encode # / ? @ : in the "
                "username and password"
            ) from None
        if parts.scheme not in _SCHEMES:
            raise ValueError(f"proxy scheme must be one of {', '.join(_SCHEMES)}")
        if not host or not port:
            raise ValueError("proxy URL needs a host and a port, e.g. http://user:pass@host:port")
        if parts.scheme == "socks5" and parts.username:
            # Chromium does not implement SOCKS5 authentication, so the browser
            # would connect without credentials and the gateway would refuse it.
            raise ValueError(
                "Chromium cannot authenticate to a SOCKS5 proxy. Use the provider's "
                "HTTP port, or whitelist this machine's address and drop the credentials."
            )

    @property
    def sticky(self) -> bool:
        return PLACEHOLDER in self.url

    def for_session(self, session_id: str) -> dict[str, str]:
        parts = urlsplit(self.url.replace(PLACEHOLDER, session_id))
        proxy = {"server": f"{parts.scheme}://{_netloc(parts.hostname, parts.port)}"}
        if parts.username:
            proxy["username"] = unquote(parts.username)
        if parts.password:
            proxy["password"] = unquote(parts.password)
        return proxy

    def describe(self) -> str:
        # No userinfo at all: some providers put an API key in the username.
        parts = urlsplit(self.url.replace(PLACEHOLDER, "session"))
        kind = "sticky" if self.sticky else "rotating - no {session} placeholder"
        return f"{parts.scheme}://{_netloc(parts.hostname, parts.port)} ({kind})"


def check_session_tag(tag: str) -> None:
    """Raise ValueError unless `tag` can start a NodeMaven session id."""
    if not isinstance(tag, str) or not _TAG.fullmatch(tag):
        raise ValueError("session_tag: lowercase letters and digits, at most 24")


class NodeMavenSource:
    """NodeMaven's gateway, built by the `nodemaven` SDK.

    Takes the Proxy Username and Proxy Password from the dashboard out of
    NODEMAVEN_LOGIN and NODEMAVEN_PASSWORD, so credentials never pass through
    the command line or shell history.
    """

    sticky = True

    def __init__(
        self, country: str | None = None, *, session_tag: str = NODEMAVEN_SESSION_TAG, **params: str
    ) -> None:
        from nodemaven import Proxy

        check_session_tag(session_tag)

        login = os.environ.get("NODEMAVEN_LOGIN")
        password = os.environ.get("NODEMAVEN_PASSWORD")
        if not (login and login.strip()) or not (password and password.strip()):
            from .brand import signup

            raise RuntimeError(
                "no NodeMaven proxy login: set NODEMAVEN_LOGIN and NODEMAVEN_PASSWORD "
                "(Proxy Username and Proxy Password in the dashboard). No account yet: " + signup()
            )
        for name, value, field in (
            ("NODEMAVEN_LOGIN", login, "Proxy Username"),
            ("NODEMAVEN_PASSWORD", password, "Proxy Password"),
        ):
            if value.strip().lower() in PLACEHOLDERS:
                raise RuntimeError(
                    f"{name} still holds the placeholder from the example: set it to the "
                    f"{field} from the NodeMaven dashboard"
                )
        if country:
            params["country"] = country
        self._proxy = Proxy(login=login, password=password, **params)
        self._params = params
        self._tag = session_tag

    def for_session(self, session_id: str) -> dict[str, str]:
        return self._proxy.session(self._tag + session_id).playwright()

    def describe(self) -> str:
        shown = ", ".join(f"{k}={v}" for k, v in sorted(self._params.items())) or "any country"
        return f"NodeMaven gateway ({shown}, sticky)"


def pick_source(
    proxy: str | None = None,
    country: str | None = None,
    session_tag: str = NODEMAVEN_SESSION_TAG,
    region: str | None = None,
    city: str | None = None,
) -> ProxySource | None:
    """The proxy a browser uses: an explicit URL, then STEALTHMAVEN_PROXY, then a
    NodeMaven login from the environment. None means the machine's own address.
    `session_tag` starts NodeMaven session ids; other providers ignore it."""
    check_session_tag(session_tag)
    if (region and not country) or (city and not region):
        raise ValueError("a region needs its country, and a city its region and country")
    url = proxy or os.environ.get("STEALTHMAVEN_PROXY")
    if url:
        if country:
            raise ValueError(
                "country applies to the NodeMaven gateway; with another provider, "
                "put the country in its proxy URL"
            )
        return ProxyTemplate(url)
    if os.environ.get("NODEMAVEN_LOGIN") or os.environ.get("NODEMAVEN_PASSWORD"):
        # refuses when only one of the two is set
        place = {k: v for k, v in (("region", region), ("city", city)) if v}
        return NodeMavenSource(country=country, session_tag=session_tag, **place)
    if country:
        raise RuntimeError(
            "country needs a proxy: set NODEMAVEN_LOGIN and NODEMAVEN_PASSWORD, or pass a proxy URL"
        )
    return None
