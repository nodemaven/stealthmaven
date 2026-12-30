"""Secrets in the OS keyring (Windows Credential Manager, macOS Keychain, Secret Service).

Nothing here writes a secret to disk in plain text or to a log.
"""

from __future__ import annotations

import os
from typing import Protocol

SERVICE = "stealthmaven-desktop"
NODEMAVEN_LOGIN = "nodemaven-login"
NODEMAVEN_PASSWORD = "nodemaven-password"
NODEMAVEN_APIKEY = "nodemaven-apikey"


def nodemaven_login(secrets: Secrets | None) -> tuple[str, str]:
    """NodeMaven Proxy Username and Password: the keyring first, then NODEMAVEN_LOGIN /
    NODEMAVEN_PASSWORD from the environment (servers with no interactive keyring)."""
    login = password = ""
    if secrets:
        login = secrets.get(NODEMAVEN_LOGIN) or ""
        password = secrets.get(NODEMAVEN_PASSWORD) or ""
    if not (login and password):
        login = os.environ.get("NODEMAVEN_LOGIN", "")
        password = os.environ.get("NODEMAVEN_PASSWORD", "")
    return login.strip(), password.strip()


def nodemaven_apikey(secrets: Secrets | None) -> str:
    """The key of the NodeMaven dashboard: the keyring first, then NODEMAVEN_APIKEY from
    the environment."""
    saved = secrets.get(NODEMAVEN_APIKEY) if secrets else ""
    return (saved or os.environ.get("NODEMAVEN_APIKEY", "")).strip()


class Backend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


class MemoryBackend:
    """For tests: the same calls, kept in a dict."""

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        self.items.pop((service, username), None)


class Secrets:
    def __init__(self, backend: Backend | None = None):
        if backend is None:
            import keyring

            backend = keyring
        self.backend = backend

    def get(self, key: str) -> str | None:
        try:
            return self.backend.get_password(SERVICE, key)
        except Exception:  # noqa: BLE001 - a server may have no keyring: nothing is saved there
            return None

    def set(self, key: str, value: str) -> None:
        try:
            self.backend.set_password(SERVICE, key, value)
        except Exception as exc:  # noqa: BLE001 - each system raises errors of its own
            raise RuntimeError(
                f"the system keyring did not save the password ({type(exc).__name__})"
            ) from None

    def delete(self, key: str) -> None:
        try:
            self.backend.delete_password(SERVICE, key)
        except Exception:  # noqa: BLE001 - keyring raises its own error for a missing entry
            pass

    @staticmethod
    def proxy_key(profile_id: str) -> str:
        return f"proxy-password:{profile_id}"
