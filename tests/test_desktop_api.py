"""The local API over real HTTP on 127.0.0.1, with a stub runner (no browsers)."""

import http.client
import json

import pytest

from stealthmaven_desktop.api import Agent, ApiServer
from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.store import Store

SECRET = "-".join(["pw", "in", "a", "message"])


class StubRunner:
    def __init__(self):
        self.running: set[str] = set()

    def status(self, pid):
        return (
            {"state": "running", "cdp": "http://127.0.0.1:1"}
            if pid in self.running
            else {"state": "stopped"}
        )

    def start(self, pid, cdp=False):
        if pid in self.running:
            raise RuntimeError("the profile is already running")
        self.running.add(pid)
        return self.status(pid)

    def stop(self, pid):
        self.running.discard(pid)

    def forget(self, pid):
        self.forgotten = pid


@pytest.fixture
def api(tmp_path):
    store = Store(tmp_path)
    secrets = Secrets(MemoryBackend())
    server = ApiServer(Agent(store, StubRunner(), secrets), tmp_path).start()
    yield server, secrets, tmp_path
    server.close()


def call(server, method, path, body=None, token=True, host=None, origin=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{server.port}"}
    if token:
        headers["Authorization"] = f"Bearer {server.token}"
    if origin:
        headers["Origin"] = origin
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return (
        resp.status,
        (
            json.loads(raw)
            if raw and resp.getheader("Content-Type", "").startswith("application/json")
            else raw
        ),
        resp.getheader("Access-Control-Allow-Origin"),
    )


def test_an_empty_time_is_not_taken_for_none(api):
    server, _, _ = api
    _, made, _ = call(server, "POST", "/api/v1/profiles", {"name": "a", "proxy_kind": "none"})
    path = f"/api/v1/profiles/{made['id']}/history"
    assert call(server, "GET", path)[0] == 200
    for empty in ("?from=&to=", "?from=1&to=", "?before="):
        assert call(server, "GET", path + empty)[0] == 400
    assert len(call(server, "GET", "/api/v1/profiles?folder=&tag=")[1]["profiles"]) == 1


def test_without_the_token_the_api_answers_401_and_no_cors_header(api):
    server, _, _ = api
    status, body, cors = call(server, "GET", "/api/v1/profiles", token=False)
    assert status == 401 and cors is None


def test_another_host_or_origin_is_refused(api):
    server, _, _ = api
    assert call(server, "GET", "/api/v1/profiles", host="evil.example")[0] == 403
    assert call(server, "GET", "/api/v1/profiles", origin="https://evil.example")[0] == 403
    assert (
        call(server, "GET", "/api/v1/profiles", origin=f"http://127.0.0.1:{server.port}")[0] == 200
    )


def test_create_start_stop_delete_through_the_api(api):
    server, _, _ = api
    status, made, _ = call(server, "POST", "/api/v1/profiles", {"name": "fb 01", "country": "us"})
    assert status == 200 and made["status"] == {"state": "stopped"}
    pid = made["id"]
    status, started, _ = call(server, "POST", f"/api/v1/profiles/{pid}/start")
    assert status == 200 and started["state"] == "running"
    assert call(server, "POST", f"/api/v1/profiles/{pid}/start")[0] == 409
    assert call(server, "POST", f"/api/v1/profiles/{pid}/stop")[1] == {"state": "stopped"}
    status, edited, _ = call(server, "PATCH", f"/api/v1/profiles/{pid}", {"tags": ["warm"]})
    assert edited["tags"] == ["warm"]
    assert call(server, "DELETE", f"/api/v1/profiles/{pid}")[0] == 200
    assert call(server, "GET", f"/api/v1/profiles/{pid}")[0] == 404


def test_a_proxy_password_in_the_url_goes_to_the_keyring(api):
    server, secrets, root = api
    status, made, _ = call(
        server,
        "POST",
        "/api/v1/profiles",
        {"name": "c", "proxy_kind": "custom", "proxy_url": "http://u:pa55word@p.example:3128"},
    )
    assert status == 200 and made["proxy_url"] == "http://u@p.example:3128"
    assert secrets.get(Secrets.proxy_key(made["id"])) == "pa55word"
    assert b"pa55word" not in (root / "profiles.db").read_bytes()


def test_bad_input_is_400_with_a_reason_and_pinned_fields_are_not_writable(api):
    server, _, _ = api
    assert call(server, "POST", "/api/v1/profiles", {"country": "us"})[0] == 400
    status, body, _ = call(
        server, "POST", "/api/v1/profiles", {"name": "x", "pinned_country": "de"}
    )
    assert status == 400 and "pinned_country" in body["error"]


def test_nodemaven_login_is_saved_and_never_echoed(api):
    server, secrets, _ = api
    assert call(server, "GET", "/api/v1/settings/nodemaven")[1] == {"configured": False}
    status, body, _ = call(
        server, "POST", "/api/v1/settings/nodemaven", {"login": "me", "password": "secret-1"}
    )
    assert status == 200 and body == {"configured": True}
    assert secrets.get("nodemaven-password") == "secret-1"


def test_static_files_do_not_escape_the_ui_folder(api):
    server, _, _ = api
    assert call(server, "GET", "/../api.py", token=False)[0] == 404
    assert call(server, "GET", "/%2e%2e/api.py", token=False)[0] == 404


def test_cookies_are_queued_from_a_file_and_bad_files_are_400(api):
    server, _, root = api
    made = call(server, "POST", "/api/v1/profiles", {"name": "k"})[1]
    text = "127.0.0.1\tFALSE\t/\tFALSE\t0\tsid\tabc\n"
    status, body, _ = call(server, "POST", f"/api/v1/profiles/{made['id']}/cookies", {"text": text})
    assert status == 200 and body == {"queued": 1, "applies": "at the next start"}
    assert (root / "profiles" / made["id"] / "pending-cookies.json").exists()
    bad = call(server, "POST", f"/api/v1/profiles/{made['id']}/cookies", {"text": "x\ty\n"})
    assert bad[0] == 400


def test_check_without_a_nodemaven_login_says_so(api, monkeypatch):
    monkeypatch.delenv("NODEMAVEN_LOGIN", raising=False)
    monkeypatch.delenv("NODEMAVEN_PASSWORD", raising=False)
    server, _, _ = api
    made = call(server, "POST", "/api/v1/profiles", {"name": "n", "country": "us"})[1]
    status, body, _ = call(server, "POST", f"/api/v1/profiles/{made['id']}/check")
    assert status == 400 and "NodeMaven" in body["error"]


def test_an_internal_error_is_written_to_the_agent_log(api, monkeypatch):
    server, _, root = api

    def broken(self, pid, cdp=False):
        raise ZeroDivisionError(SECRET)

    monkeypatch.setattr(StubRunner, "start", broken)
    made = call(server, "POST", "/api/v1/profiles", {"name": "b"})[1]
    status, body, _ = call(server, "POST", f"/api/v1/profiles/{made['id']}/start")
    assert status == 500 and SECRET not in body["error"]
    log = (root / "agent.log").read_text(encoding="utf-8")
    assert "ZeroDivisionError" in log and SECRET not in log


def test_the_last_check_stays_with_the_profile_until_its_proxy_changes(api, monkeypatch):
    server, _, _ = api
    found = {"ok": True, "ip": "192.0.2.1", "country": "us", "city": "", "timezone": "", "ms": 5}
    monkeypatch.setattr("stealthmaven_desktop.proxycheck.check", lambda *a: dict(found))
    pid = call(server, "POST", "/api/v1/profiles", {"name": "a", "country": "us"})[1]["id"]
    path = f"/api/v1/profiles/{pid}"

    def last():
        return call(server, "GET", path)[1]["check"]

    assert last() is None
    call(server, "POST", path + "/check")
    assert last()["ip"] == "192.0.2.1" and last()["at"] > 0
    call(server, "PATCH", path, {"notes": "n"})
    assert last()
    call(server, "PATCH", path, {"country": "de"})
    assert last() is None
    call(server, "POST", path + "/check")
    call(server, "POST", path + "/new-exit")
    assert last() is None


def test_a_check_that_finds_the_profiles_country_settles_a_moved_exit(api, monkeypatch):
    server, _, _ = api
    runner = server.agent.runner
    pid = call(server, "POST", "/api/v1/profiles", {"name": "a", "country": "us"})[1]["id"]
    answer = {"ok": True, "country": "pl", "warning": "elsewhere"}
    monkeypatch.setattr("stealthmaven_desktop.proxycheck.check", lambda *a: dict(answer))
    monkeypatch.setattr(
        runner, "status", lambda pid: {"state": "stopped", "reason": "moved", "error": "x"}
    )
    call(server, "POST", f"/api/v1/profiles/{pid}/check")
    assert not hasattr(runner, "forgotten")
    del answer["warning"]
    answer["country"] = "us"
    call(server, "POST", f"/api/v1/profiles/{pid}/check")
    assert runner.forgotten == pid


def test_a_check_that_ends_after_the_proxy_was_changed_is_dropped(api, monkeypatch):
    server, _, _ = api
    pid = call(server, "POST", "/api/v1/profiles", {"name": "a", "country": "us"})[1]["id"]
    path = f"/api/v1/profiles/{pid}"

    def check(*args):
        call(server, "PATCH", path, {"country": "de"})
        return {"ok": True, "country": "us"}

    monkeypatch.setattr("stealthmaven_desktop.proxycheck.check", check)
    call(server, "POST", path + "/check")
    assert call(server, "GET", path)[1]["check"] is None


def test_another_login_voids_what_the_old_one_found(api, monkeypatch):
    server, _, _ = api
    monkeypatch.setattr(
        "stealthmaven_desktop.proxycheck.check", lambda *a: {"ok": True, "country": "us"}
    )
    pid = call(server, "POST", "/api/v1/profiles", {"name": "a", "country": "us"})[1]["id"]
    call(server, "POST", f"/api/v1/profiles/{pid}/check")
    call(server, "POST", "/api/v1/settings/nodemaven", {"login": "u", "password": SECRET})
    assert call(server, "GET", f"/api/v1/profiles/{pid}")[1]["check"] is None


def test_a_start_replaces_an_older_check(api, monkeypatch):
    server, _, _ = api
    monkeypatch.setattr(
        "stealthmaven_desktop.proxycheck.check", lambda *a: {"ok": True, "country": "pl"}
    )
    running = {"state": "running", "exit_country": "us", "ip": "192.0.2.1"}
    monkeypatch.setattr(server.agent.runner, "start", lambda pid, cdp=False: running)
    pid = call(server, "POST", "/api/v1/profiles", {"name": "a"})[1]["id"]
    call(server, "POST", f"/api/v1/profiles/{pid}/check")
    call(server, "POST", f"/api/v1/profiles/{pid}/start")
    assert call(server, "GET", f"/api/v1/profiles/{pid}")[1]["check"]["country"] == "us"


def test_an_accepted_country_is_the_only_one_accepted(api):
    server, _, _ = api
    pid = call(server, "POST", "/api/v1/profiles", {"name": "a", "country": "us"})[1]["id"]
    path = f"/api/v1/profiles/{pid}/repin"
    assert call(server, "POST", path, {"country": "Poland"})[0] == 400
    assert call(server, "POST", path, {"country": "pl"})[1]["pinned_country"] == "pl"
    assert call(server, "POST", path)[1]["pinned_country"] == ""
