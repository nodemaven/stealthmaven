"""The local API: HTTP on 127.0.0.1, random port, bearer token.

A web page in one of the profiles must not be able to find or drive it:
- it listens on 127.0.0.1 only, on a port the OS picks;
- every /api call needs the token from `api.json`, which only this user can read;
- the Host header must name 127.0.0.1 or localhost (DNS rebinding);
- a request carrying another site's Origin is refused, and no CORS header is ever sent.

Routes are shaped like AdsPower's local API, so existing scripts port easily.
"""

from __future__ import annotations

import json
import re
import secrets as token_bytes
import threading
import time
import traceback
from dataclasses import asdict, fields
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import cookies as cookie_files
from . import proxycheck
from .keystore import NODEMAVEN_LOGIN, NODEMAVEN_PASSWORD, Secrets
from .runner import Runner
from .store import Profile, Store, split_password

STATIC = Path(__file__).parent / "ui"
_EDITABLE = {f.name for f in fields(Profile)} - {
    "id",
    "created",
    "last_used",
    "pinned_country",
    "pinned_timezone",
    "pinned_locale",
}
_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
}
_ROUTE = re.compile(
    r"^/api/v1/profiles/([0-9a-f]{32})(?:/(start|stop|status|repin|cookies|check))?$"
)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Agent:
    """What the API serves: the store, the runner and the keyring."""

    def __init__(self, store: Store, runner: Runner, secrets: Secrets):
        self.store, self.runner, self.secrets = store, runner, secrets

    def _view(self, profile: Profile) -> dict:
        data = asdict(profile)
        data["status"] = self.runner.status(profile.id)
        return data

    def list(self, query: dict) -> dict:
        found = self.store.list(folder=query.get("folder"), tag=query.get("tag"))
        return {"profiles": [self._view(p) for p in found]}

    def _apply(self, profile: Profile, body: dict) -> str:
        unknown = set(body) - _EDITABLE
        if unknown:
            raise ApiError(400, f"unknown fields: {', '.join(sorted(unknown))}")
        password = ""
        for key, value in body.items():
            if key == "proxy_url" and value:
                value, password = split_password(value)
            setattr(profile, key, value)
        return password

    def create(self, body: dict) -> dict:
        if "name" not in body:
            raise ApiError(400, "name is required")
        profile = Profile(name=body["name"])
        password = self._apply(profile, body)
        try:
            self.store.add(profile)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        if password:
            self.secrets.set(Secrets.proxy_key(profile.id), password)
        return self._view(profile)

    def get(self, profile_id: str) -> dict:
        return self._view(self._profile(profile_id))

    def update(self, profile_id: str, body: dict) -> dict:
        profile = self._profile(profile_id)
        password = self._apply(profile, body)
        try:
            self.store.update(profile)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        if password:
            self.secrets.set(Secrets.proxy_key(profile.id), password)
        return self._view(profile)

    def delete(self, profile_id: str) -> dict:
        self._profile(profile_id)
        try:
            self.store.delete(profile_id)
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc
        self.secrets.delete(Secrets.proxy_key(profile_id))
        return {"deleted": profile_id}

    def start(self, profile_id: str) -> dict:
        self._profile(profile_id)
        try:
            return self.runner.start(profile_id)
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc

    def stop(self, profile_id: str) -> dict:
        self._profile(profile_id)
        self.runner.stop(profile_id)
        return self.runner.status(profile_id)

    def repin(self, profile_id: str) -> dict:
        """Forget the pinned exit: the next start pins whatever exit it gets."""
        profile = self._profile(profile_id)
        profile.pinned_country = profile.pinned_timezone = profile.pinned_locale = ""
        self.store.update(profile)
        return self._view(profile)

    def cookies(self, profile_id: str, body: dict) -> dict:
        """Queue cookies from a file's text; the profile's next start puts them in."""
        self._profile(profile_id)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text is required: the content of a JSON or cookies.txt file")
        try:
            parsed = cookie_files.parse(text)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        queued = cookie_files.queue(self.store.profile_dir(profile_id), parsed)
        running = self.runner.status(profile_id)["state"] == "running"
        return {"queued": queued, "applies": "after a restart" if running else "at the next start"}

    def check(self, profile_id: str) -> dict:
        profile = self._profile(profile_id)
        try:
            return proxycheck.check(self.store, self.secrets, profile)
        except (RuntimeError, ValueError) as exc:
            raise ApiError(400, str(exc)) from exc

    def nodemaven(self, body: dict | None) -> dict:
        if body is not None:
            login, password = body.get("login", ""), body.get("password", "")
            if not (isinstance(login, str) and isinstance(password, str) and login and password):
                raise ApiError(400, "login and password are required")
            self.secrets.set(NODEMAVEN_LOGIN, login.strip())
            self.secrets.set(NODEMAVEN_PASSWORD, password.strip())
        configured = bool(
            self.secrets.get(NODEMAVEN_LOGIN) and self.secrets.get(NODEMAVEN_PASSWORD)
        )
        return {"configured": configured}

    def _profile(self, profile_id: str) -> Profile:
        try:
            return self.store.get(profile_id)
        except KeyError as exc:
            raise ApiError(404, "no such profile") from exc


def _log_error(root: Path, method: str, path: str) -> None:
    """The current exception, for `agent.log`. Request bodies are left out: they can
    carry a password."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(Path(root) / "agent.log", "a", encoding="utf-8") as log:
        log.write(f"{stamp} {method} {path}\n{traceback.format_exc()}\n")


def _handler(agent: Agent, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "stealthmaven-desktop"
        sys_version = ""

        def log_message(self, *args):
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def _allowed_origin(self) -> bool:
            port = self.server.server_address[1]
            host = self.headers.get("Host", "")
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return False
            origin = self.headers.get("Origin")
            return origin is None or origin in (
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
            )

        def _dispatch(self, method: str) -> None:
            if not self._allowed_origin():
                return self._json(403, {"error": "forbidden"})
            parts = urlsplit(self.path)
            if not parts.path.startswith("/api/"):
                if method != "GET":
                    return self._json(405, {"error": "method not allowed"})
                return self._static(parts.path)
            if self.headers.get("Authorization", "") != f"Bearer {token}":
                return self._json(401, {"error": "token required"})
            try:
                body = self._body() if method in ("POST", "PATCH") else None
                result = self._route(method, parts.path, parse_qs(parts.query), body)
            except ApiError as exc:
                return self._json(exc.status, {"error": str(exc)})
            except Exception:  # noqa: BLE001 - no traceback, path or secret to the caller
                _log_error(agent.store.root, method, parts.path)
                return self._json(500, {"error": "internal error, see the agent log"})
            return self._json(200, result)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                raise ApiError(413, "request too large")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw or b"{}")
            except ValueError as exc:
                raise ApiError(400, "body is not JSON") from exc
            if not isinstance(data, dict):
                raise ApiError(400, "body must be a JSON object")
            return data

        def _route(self, method: str, path: str, query: dict, body: dict | None) -> dict:
            q = {k: v[0] for k, v in query.items()}
            if path == "/api/v1/profiles":
                if method == "GET":
                    return agent.list(q)
                if method == "POST":
                    return agent.create(body or {})
            elif path == "/api/v1/settings/nodemaven":
                if method in ("GET", "POST"):
                    return agent.nodemaven(body if method == "POST" else None)
            elif m := _ROUTE.match(path):
                pid, action = m.group(1), m.group(2)
                if action is None:
                    if method == "GET":
                        return agent.get(pid)
                    if method == "PATCH":
                        return agent.update(pid, body or {})
                    if method == "DELETE":
                        return agent.delete(pid)
                elif method == "POST" and action in ("start", "stop", "repin", "check"):
                    return getattr(agent, action)(pid)
                elif method == "POST" and action == "cookies":
                    return agent.cookies(pid, body or {})
                elif method == "GET" and action == "status":
                    return agent.runner.status(pid)
            raise ApiError(404, "no such route")

        def _static(self, path: str) -> None:
            name = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (STATIC / name).resolve()
            if STATIC.resolve() not in target.parents or not target.is_file():
                return self._json(404, {"error": "not found"})
            kind = _TYPES.get(target.suffix, "application/octet-stream")
            self._send(200, target.read_bytes(), kind)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_DELETE(self):
            self._dispatch("DELETE")

    return Handler


class ApiServer:
    def __init__(self, agent: Agent, root: Path):
        self.token = token_bytes.token_urlsafe(32)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(agent, self.token))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.info = Path(root) / "api.json"
        self.info.write_text(json.dumps({"port": self.port, "token": self.token}), encoding="utf-8")
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> ApiServer:
        self._thread.start()
        return self

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.info.unlink(missing_ok=True)
