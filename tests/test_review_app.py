"""Ways the app could leak a password, lose data or act against the person using it."""

import http.client
import io
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from stealthmaven_desktop import __main__ as entry
from stealthmaven_desktop import child, cookies, mcp, runner
from stealthmaven_desktop.api import Agent, ApiServer
from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.store import Profile, Store, split_password

PW = "-".join(["very", "secret"])
HOST, ADDRESS = "proxy.example", "10.0.0.1"


class Stopped:
    answer = {"state": "running"}
    asked = None

    def status(self, pid):
        return {"state": "stopped"}

    def start(self, pid, cdp=False):
        self.asked = cdp
        return self.answer

    def forget(self, pid):
        pass


@pytest.fixture
def app(tmp_path):
    store, secrets = Store(tmp_path), Secrets(MemoryBackend())
    server = ApiServer(Agent(store, Stopped(), secrets), tmp_path).start()
    server.store, server.secrets = store, secrets
    yield server
    server.close()


def call(server, method, path, body=None, headers=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=20)
    data = raw if raw is not None else json.dumps(body or {}).encode()
    if method == "GET":
        data = None
    conn.request(method, path, data, {"Authorization": f"Bearer {server.token}", **(headers or {})})
    resp = conn.getresponse()
    text = resp.read().decode()
    conn.close()
    return resp.status, text


def on_disk(root):
    return b"".join(f.read_bytes() for f in root.rglob("*") if f.is_file() and f.name != "app.lock")


@pytest.mark.parametrize("kind", ["custom", "nodemaven", "none"])
@pytest.mark.parametrize(
    "url",
    [
        f"http://{ADDRESS}:8080@login:{PW}",
        f"http://{HOST}:8080@login:{PW}",
        f"http://login:80#{PW}@proxy.example:8080",
        f"http://login:{PW}#x@proxy.example:8080",
        f"http://login:80/{PW}@proxy.example:8080",
        f"http://login:80?{PW}@proxy.example:8080",
        f"login:{PW}@proxy.example:8080",
        f"http://proxy.example:99999/{PW}",
        f"http://:{PW}@proxy.example:8080",
    ],
)
def test_a_mistyped_proxy_url_is_refused_and_leaves_no_password(app, tmp_path, url, kind):
    body = {"name": "p", "proxy_kind": kind, "proxy_url": url}
    status, text = call(app, "POST", "/api/v1/profiles", body)
    assert status == 400 and PW not in text
    assert PW.encode() not in on_disk(tmp_path)


def test_proxy_urls_people_have_are_taken():
    assert split_password(f"http://u:{PW}@h.example:80") == ("http://u@h.example:80", PW)
    assert split_password(f"h.example:80:u:{PW}") == ("http://u@h.example:80", PW)
    assert split_password("http://h.example:80/") == ("http://h.example:80", "")
    assert split_password("socks5://10.0.0.1:1080") == ("socks5://10.0.0.1:1080", "")
    assert split_password(f"http://a.b:{PW}@gate.example:80") == ("http://a.b@gate.example:80", PW)


def make(app, **fields):
    status, text = call(app, "POST", "/api/v1/profiles", {"name": "p", **fields})
    assert status == 200, text
    return json.loads(text)["id"]


@pytest.mark.parametrize(
    "url, kept",
    [
        ("http://u@h.example:80", True),
        ("http://u@other.example:80", False),
        ("http://other@h.example:80", False),
        ("http://h.example:80", False),
    ],
)
def test_a_saved_password_goes_to_its_own_proxy_only(app, url, kept):
    pid = make(app, proxy_kind="custom", proxy_url=f"http://u:{PW}@h.example:80")
    assert call(app, "PATCH", f"/api/v1/profiles/{pid}", {"proxy_url": url})[0] == 200
    assert (app.secrets.get(Secrets.proxy_key(pid)) == PW) is kept


@pytest.mark.parametrize("change, kept", [({"country": "de"}, False), ({"notes": "x"}, True)])
def test_another_proxy_forgets_the_pinned_exit(app, change, kept):
    pid = make(app, country="us")
    profile = app.store.get(pid)
    profile.pinned_country = "us"
    app.store.update(profile)
    call(app, "PATCH", f"/api/v1/profiles/{pid}", change)
    assert bool(app.store.get(pid).pinned_country) is kept


def test_a_new_exit_is_another_session_with_nothing_pinned(app):
    pid = make(app, country="us")
    profile = app.store.get(pid)
    profile.pinned_country = "us"
    app.store.update(profile)
    record = app.store.profile_dir(pid) / "profile.json"
    record.write_text(json.dumps({"session_id": "old", "engine": "patchright"}))
    assert call(app, "POST", f"/api/v1/profiles/{pid}/new-exit")[0] == 200
    meta = json.loads(record.read_text())
    assert meta["session_id"] not in ("", "old") and meta["engine"] == "patchright"
    assert app.store.get(pid).pinned_country == ""


@pytest.mark.parametrize("body", [{"tags": "shop"}, {"tags": [5]}, {"name": 5}, {"region": "x"}])
def test_fields_of_a_wrong_type_or_without_effect_are_refused(app, body):
    assert call(app, "POST", "/api/v1/profiles", {"name": "p", **body})[0] == 400
    assert json.loads(call(app, "GET", "/api/v1/profiles?tag=x")[1]) == {"profiles": []}


@pytest.mark.parametrize("site, status", [("cross-site", 403), ("same-origin", 200), (None, 200)])
def test_another_site_cannot_load_the_apps_files(app, site, status):
    headers = {"Sec-Fetch-Site": site} if site else {}
    assert call(app, "GET", "/app.js", headers=headers)[0] == status


@pytest.mark.parametrize("path", ["/..%5Capi.json", "/\\\\host\\share\\x", "//host/share", "/C:/x"])
def test_only_the_apps_own_files_are_served(app, path):
    assert call(app, "GET", path)[0] == 404


def test_an_oversized_body_gets_an_answer_and_a_big_cookie_file_is_read(app):
    pid = make(app)
    row = "a.example\tFALSE\t/\tFALSE\t0\tn%d\t" + "v" * 200 + "\n"
    text = "".join(row % n for n in range(12000))
    path = f"/api/v1/profiles/{pid}/cookies"
    assert json.loads(call(app, "POST", path, {"text": text})[1])["queued"] == 12000
    assert call(app, "POST", path, raw=b" " * 21_000_000)[0] == 413


def test_an_unknown_profile_has_no_status(app):
    assert call(app, "GET", f"/api/v1/profiles/{'0' * 32}/status")[0] == 404


def test_a_failed_start_is_an_error_with_its_reason(app, monkeypatch):
    pid = make(app)
    monkeypatch.setattr(Stopped, "answer", {"state": "failed", "error": "HTTP/1.1 407"})
    status, text = call(app, "POST", f"/api/v1/profiles/{pid}/start")
    assert status == 502 and json.loads(text)["error"] == "HTTP/1.1 407"


def test_devtools_is_open_only_when_asked_for(app, monkeypatch):
    asked = []
    monkeypatch.setattr(
        Stopped, "start", lambda self, pid, cdp=False: asked.append(cdp) or self.answer
    )
    pid = make(app)
    for body in ({}, {"cdp": True}, {"cdp": "no"}):
        call(app, "POST", f"/api/v1/profiles/{pid}/start", body)
    assert asked == [False, True, False]
    assert "cdp_port" not in child.launch_options(Profile(name="a"))
    assert child.launch_options(Profile(name="a"), cdp=True)["cdp_port"] == 0


def test_a_profile_whose_files_are_held_is_not_reported_deleted(tmp_path):
    store = Store(tmp_path)
    p = store.add(Profile(name="p", proxy_kind="none"))
    held = store.user_data(p.id) / "Cookies"
    held.write_bytes(b"x")
    if sys.platform != "win32":
        pytest.skip("an open file does not stop a delete there")
    with open(held, "rb"), pytest.raises(RuntimeError, match="nothing was deleted"):
        store.delete(p.id)
    assert store.get(p.id) and held.exists()
    store.delete(p.id)
    assert not list((tmp_path / "profiles").iterdir())


def test_a_refused_change_of_engine_leaves_the_record_alone(tmp_path):
    store = Store(tmp_path)
    store.add(Profile(name="taken"))
    p = store.add(Profile(name="p"))
    record = store.profile_dir(p.id) / "profile.json"
    record.write_text(json.dumps({"engine": "patchright"}))
    p.engine, p.name = "camoufox", "taken"
    with pytest.raises(ValueError, match="already exists"):
        store.update(p)
    assert json.loads(record.read_text())["engine"] == "patchright"


# cookies


def test_a_cookie_with_an_empty_value_and_a_file_with_a_bom_are_read():
    line = "a.example\tFALSE\t/\tFALSE\t0\tn\t"
    assert cookies.parse(line + "\n")[0]["value"] == ""
    item = '[{"name": "n", "value": "v", "domain": "a.example"}]'
    assert len(cookies.parse("\ufeff" + item)) == 1


def test_an_expiry_that_is_no_number_is_named():
    with pytest.raises(ValueError, match="expiry"):
        cookies.parse('[{"name": "n", "value": "v", "domain": "a.b", "expires": [1]}]')


def test_one_bad_cookie_does_not_cost_the_rest(tmp_path):
    class Context:
        kept = []

        def add_cookies(self, batch):
            if any(c["name"] == "bad" for c in batch):
                raise ValueError("Invalid cookie fields")
            self.kept += [c["name"] for c in batch]

    queue = [{"name": n, "value": "v", "domain": "a.b", "path": "/"} for n in ("a", "bad", "b")]
    cookies.queue(tmp_path, queue)
    assert cookies.load_into(Context(), tmp_path) == (2, ["bad"])
    assert Context.kept == ["a", "b"] and not (tmp_path / cookies.PENDING).exists()


# start


def _child(tmp_path, monkeypatch, code):
    """A runner whose child process is `code`, run with the profile's folder."""
    store = Store(tmp_path)
    p = store.add(Profile(name="p", proxy_kind="none"))
    real = subprocess.Popen

    def popen(cmd, **kw):
        if "stealthmaven_desktop.child" not in cmd:
            return real(cmd, **kw)
        folder = str(store.profile_dir(p.id))
        return real([sys.executable, "-c", code, folder], **kw)

    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    return runner.Runner(store), p.id


WRITE = (
    "import json, pathlib, sys, time\n"
    "f = pathlib.Path(sys.argv[1])\n"
    "say = lambda **s: (f / 'status.json').write_text(json.dumps(s))\n"
)


def test_a_browser_download_does_not_count_as_a_slow_start(tmp_path, monkeypatch):
    code = WRITE + (
        "say(state='installing'); time.sleep(9)\n"
        "say(state='starting'); time.sleep(.5); say(state='running'); time.sleep(30)"
    )
    run, pid = _child(tmp_path, monkeypatch, code)
    assert run.start(pid, timeout=6)["state"] == "running"
    run._procs[pid].kill()


def test_the_reason_of_a_failed_start_stays_until_the_next_one(tmp_path, monkeypatch):
    code = WRITE + "say(state='failed', error='HTTP/1.1 407'); (f / 'running.lock').unlink()"
    run, pid = _child(tmp_path, monkeypatch, code)
    assert run.start(pid, timeout=10)["state"] == "failed"
    status = run.status(pid)
    assert abs(status.pop("at") - time.time()) < 30
    assert status == {"state": "stopped", "error": "HTTP/1.1 407", "reason": "failed"}


def test_a_start_that_met_another_country_says_which_until_it_is_settled(tmp_path, monkeypatch):
    code = WRITE + (
        "say(state='moved', error='elsewhere', country='pl'); (f / 'running.lock').unlink()"
    )
    run, pid = _child(tmp_path, monkeypatch, code)
    assert run.start(pid, timeout=10)["state"] == "moved"
    stopped = {"state": "stopped", "error": "elsewhere", "reason": "moved", "country": "pl"}
    status = run.status(pid)
    assert abs(status.pop("at") - time.time()) < 30
    assert status == stopped
    run.forget(pid)
    assert run.status(pid) == {"state": "stopped"}


def test_a_start_the_person_cancelled_is_not_a_failure(tmp_path, monkeypatch):
    run, pid = _child(tmp_path, monkeypatch, WRITE + "time.sleep(30)")
    threading.Timer(2, lambda: run.stop(pid, timeout=0)).start()
    assert run.start(pid, timeout=20)["error"] == runner.CANCELLED
    assert run.status(pid) == {"state": "stopped"}


def test_a_child_does_not_import_from_the_folder_the_app_was_opened_in(tmp_path, monkeypatch):
    planted = tmp_path / "downloads"
    planted.mkdir()
    (planted / "stealthmaven_desktop.py").write_text("raise SystemExit('planted')")
    monkeypatch.chdir(planted)
    store = Store(tmp_path / "home")
    p = store.add(Profile(name="p", proxy_kind="custom", proxy_url="http://127.0.0.1:9"))
    monkeypatch.setattr(runner, "START_TIMEOUT", 30)
    runner.Runner(store).start(p.id, timeout=30)
    assert "planted" not in (store.profile_dir(p.id) / "child.log").read_text()


def test_pages_are_not_told_about_the_apps_own_ports(tmp_path):
    (tmp_path / "profiles" / "a").mkdir(parents=True)
    (tmp_path / "api.json").write_text('{"port": 1, "token": "t"}')
    (tmp_path / "profiles" / "a" / "status.json").write_text('{"ports": [2, 3]}')
    assert child.app_ports(tmp_path) == {1, 2, 3}


def test_the_wrong_country_is_noticed_before_the_browser_starts(tmp_path, monkeypatch):
    import stealthmaven

    store = Store(tmp_path)
    p = store.add(Profile(name="p", country="us"))
    p.pinned_country = "us"
    store.update(p)
    opened = []

    def launch(accept_exit, **options):
        accept_exit(SimpleNamespace(country="DE", ip="192.0.2.7"))
        opened.append(1)

    monkeypatch.setattr(stealthmaven, "launch", launch)
    assert child.run(tmp_path, p.id) == child.EXIT_MOVED and not opened
    said = json.loads((store.profile_dir(p.id) / "status.json").read_text())
    assert said["state"] == "moved" and said["country"] == "de" and "de" in said["error"]


# MCP, the keyring and the second copy


def ask(client, tool, args):
    params = {"name": tool, "arguments": args}
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    return mcp.respond(message, client_factory=lambda: client)["result"]


def test_mcp_finds_any_tag_and_name_and_ignores_a_system_proxy(app, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    client = mcp.AppClient({"port": app.port, "token": app.token})
    make(app, name="M\u00fcller Shop", tags=["fb ads \u00e9&x"])
    rows = json.loads(
        ask(client, "list_profiles", {"tag": "fb ads \u00e9&x"})["content"][0]["text"]
    )
    assert [r["name"] for r in rows] == ["M\u00fcller Shop"]
    assert "isError" not in ask(client, "start_profile", {"profile": "M\u00fcller Shop"})


def test_a_crash_in_one_mcp_call_is_an_answer():
    class Broken:
        def call(self, *args):
            raise ConnectionResetError

    assert ask(Broken(), "list_profiles", {})["isError"]


def test_mcp_reads_utf8_whatever_the_console_uses(monkeypatch):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    message["params"] = {"name": "stop_profile", "arguments": {"profile": "M\u00fcller"}}
    line = json.dumps(message, ensure_ascii=False).encode() + b"\n"
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(line), encoding="cp1252"))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out, encoding="cp1252"))
    seen = []
    monkeypatch.setattr(mcp, "handle", lambda factory, tool, args: seen.append(args) or "ok")
    mcp.serve()
    assert seen == [{"profile": "M\u00fcller"}]


def test_a_server_without_a_keyring_uses_the_environment(monkeypatch):
    class NoKeyring:
        def get_password(self, *args):
            raise OSError("no keyring")

        set_password = get_password

    from stealthmaven_desktop.keystore import nodemaven_login

    secrets = Secrets(NoKeyring())
    monkeypatch.setenv("NODEMAVEN_LOGIN", "u")
    monkeypatch.setenv("NODEMAVEN_PASSWORD", "x")
    assert nodemaven_login(secrets) == ("u", "x")
    with pytest.raises(RuntimeError, match="did not save"):
        secrets.set("k", PW)


def test_a_second_copy_does_not_touch_the_first(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STEALTHMAVEN_DESKTOP_HOME", str(tmp_path))
    first = entry.one_copy(tmp_path)
    (tmp_path / "api.json").write_text("{}")
    assert entry._run_app(window=False) == 1
    assert "already open" in capsys.readouterr().err and (tmp_path / "api.json").exists()
    first.close()
    again = entry.one_copy(tmp_path)
    assert again
    again.close()


def test_without_the_app_extra_the_command_says_what_to_install(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert entry._run_app(window=False) == 2
    assert "stealthmaven[app]" in capsys.readouterr().err
