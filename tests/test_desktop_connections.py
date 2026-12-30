"""Where every profile goes out, and the same cookies in two of them."""

import json
import os
import sys
import threading
import time

import pytest

from stealthmaven_desktop import child, cookies, history
from stealthmaven_desktop.api import Agent, ApiError
from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.runner import Runner, _answer
from stealthmaven_desktop.store import Profile, Store

IP, OTHER = "192.0.2.1", "192.0.2.2"
FILE = ".shop.example\tTRUE\t/\tTRUE\t0\tsid\t0123456789abcdef\n"
TELLING = f"#HttpOnly_{FILE}"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.fixture
def two(store):
    return [store.add(Profile(name=n, site="shop.example")) for n in ("one", "two")]


@pytest.fixture
def agent(store):
    return Agent(store, Runner(store), Secrets(MemoryBackend()))


def opened(store, p, ip=IP, up=True):
    event, _ = store.open_from(p, ip, country="us", city="Dallas")
    if up:
        store.mark(event, up=True)
    return event


def exit_of(agent, p):
    return next(v for v in agent.list({})["profiles"] if v["id"] == p.id)["exit"]


def test_the_last_opening_says_where_a_closed_profile_goes_out(agent, store, two):
    assert exit_of(agent, two[0]) is None
    event = opened(store, two[0], up=False)
    assert exit_of(agent, two[0]) is None  # no browser came up
    store.mark(event, up=True, until=time.time() + 60)
    found = exit_of(agent, two[0])
    assert (found["ip"], found["country"], found["city"]) == (IP, "us", "Dallas")
    assert found["at"] > time.time() + 30  # seen there until the browser closed
    opened(store, two[0], OTHER)
    opened(store, two[0], "192.0.2.3", up=False)
    assert exit_of(agent, two[0])["ip"] == OTHER
    assert exit_of(agent, two[1]) is None


@pytest.mark.parametrize(
    "change, stays",
    [
        ({"proxy_kind": "none"}, False),
        ({"country": "de"}, False),
        ({"proxy_kind": "custom", "proxy_url": "http://h.example:1"}, False),
        ({"notes": "proxy_url country"}, True),
        ({"exit_os": "linux"}, True),
    ],
)
def test_another_proxy_makes_the_last_exit_unknown(agent, store, two, change, stays):
    opened(store, two[0])
    agent.update(two[0].id, change)
    assert (exit_of(agent, two[0]) is not None) is stays


def test_a_new_ip_makes_the_last_exit_unknown_until_it_is_seen(agent, store, two):
    opened(store, two[0])
    agent.new_exit(two[0].id)
    assert exit_of(agent, two[0]) is None
    agent._checks[two[0].id] = {"ok": True, "ip": OTHER, "country": "de", "city": "", "at": 5}
    assert exit_of(agent, two[0]) == {
        "ip": OTHER, "country": "de", "city": "", "at": 5, "net": OTHER, "site": "shop.example",
    }  # fmt: skip


def test_an_open_browser_says_more_than_the_history(agent, store, two, monkeypatch):
    opened(store, two[0])
    now = {"state": "running", "ip": OTHER, "exit_country": "pl", "exit_city": "Lodz", "started": 9}
    monkeypatch.setattr(agent.runner, "status", lambda pid: now)
    found = exit_of(agent, two[0])
    assert (found["ip"], found["city"], found["at"]) == (OTHER, "Lodz", 9)
    agent._checks[two[0].id] = {"ok": True, "ip": IP, "country": "us", "city": "x", "at": 10}
    assert exit_of(agent, two[0])["ip"] == IP
    agent._checks[two[0].id]["at"] = 8
    assert exit_of(agent, two[0])["ip"] == OTHER


def test_accounts_of_one_site_on_one_ip_are_told_though_none_was_checked(agent, store, two):
    two[1].site = "else.example"
    store.update(two[1])
    for p in two:
        opened(store, p, "2001:db8::1" if p is two[0] else "2001:db8::2")
    assert exit_of(agent, two[0])["net"] == exit_of(agent, two[1])["net"] == "2001:db8::/64"
    assert exit_of(agent, two[1])["site"] == "else.example"
    two[1].site = "ads.shop.example:81"
    store.update(two[1])
    view = agent.get(two[1].id)
    assert view["exit"]["site"] == exit_of(agent, two[0])["site"] == "shop.example"
    assert view["shared"] is None  # nothing says that its next start goes out there


def test_a_start_that_was_refused_says_where_it_would_have_gone(agent, store, two, monkeypatch):
    refused = {"state": "shared", "error": "x", "ip": IP, "country": "us", "city": "Dallas"}

    def start(profile_id, *_):
        agent.runner._paths(profile_id)[0].unlink()  # as a start that ends without a browser
        return refused

    monkeypatch.setattr(agent.runner, "_start", start)
    agent.runner.start(two[1].id)
    found = exit_of(agent, two[1])
    assert (found["ip"], found["country"], found["city"]) == (IP, "us", "Dallas")
    assert abs(found["at"] - time.time()) < 30


@pytest.mark.parametrize("net", [IP, None])  # None: a SOCKS5 proxy, whose IP is not known
def test_the_last_exits_of_a_long_history_are_quick(store, two, net):
    row = json.dumps({"ip": net, "up": True, "site": "shop.example"})
    rows = [(two[0].id, time.time(), "opened", net, row, time.time())] * 50000
    with store._db() as conn:
        sql = "INSERT INTO events (profile, at, kind, net, data, written) VALUES (?,?,?,?,?,?)"
        conn.executemany(sql, rows)
        steps = []
        conn.set_progress_handler(lambda: steps.append(1), 1000)
        found = history.last_exits(conn, [two[0].id])
    assert (found[two[0].id]["ip"] == IP) if net else found == {}
    assert len(steps) < 5  # thousands of the database's steps: it did not read them all


def test_cookies_another_profile_has_are_not_taken_unasked(agent, store, two):
    one, other = two
    agent.cookies(one.id, {"text": TELLING})
    agent.cookies(one.id, {"text": TELLING})  # its own
    with pytest.raises(ApiError, match="one has the same cookies of shop.example") as refused:
        agent.cookies(other.id, {"text": TELLING, "anyway": "yes"})
    assert refused.value.status == 409
    assert refused.value.more["same"]["id"] == one.id
    folder = store.profile_dir(other.id)
    assert not (folder / cookies.PENDING).exists()
    agent.cookies(other.id, {"text": FILE.replace("0123456789abcdef", "en-US")})
    assert agent.cookies(other.id, {"text": TELLING, "anyway": True})["queued"] == 1
    [event] = store.history(other.id)
    assert (event["kind"], event["other"], event["domain"]) == (
        "same-cookies", "one", "shop.example",
    )  # fmt: skip
    agent.delete(one.id)
    assert store.history(other.id)[0]["other"] == ""


def test_two_imports_at_once_do_not_both_go_in(agent, store, two, monkeypatch):
    compare = agent._same_cookies
    monkeypatch.setattr(agent, "_same_cookies", lambda *a: (compare(*a), time.sleep(0.3))[0])
    refused = []

    def give(p):
        try:
            agent.cookies(p.id, {"text": TELLING})
        except ApiError as exc:
            refused.append(exc.status)

    threads = [threading.Thread(target=give, args=(p,)) for p in two]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert refused == [409]


@pytest.mark.parametrize("name", ["a", "z"])  # before the other in the list, and after it
def test_the_profile_with_most_of_the_cookies_is_named(agent, store, two, name):
    third = store.add(Profile(name=name, banned="2026-01-31"))
    more = TELLING.replace("sid", "dev").replace("shop", "www.shop")
    agent.cookies(two[0].id, {"text": TELLING})
    agent.cookies(third.id, {"text": TELLING + more, "anyway": True})
    with pytest.raises(ApiError) as refused:
        agent.cookies(two[1].id, {"text": TELLING + more})
    same = refused.value.more["same"]
    assert (same["name"], same["banned"]) == (name, "2026-01-31")
    assert same["domain"] == "shop.example"  # whose the two hosts are


class Context:
    def __init__(self, held):
        self.held = held

    def cookies(self):
        if isinstance(self.held, Exception):
            raise self.held
        return self.held


HELD = [
    {"name": "sid", "value": "0123456789abcdef", "domain": ".shop.example", "path": "/"}
    | {"expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"}
]


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    folder = tmp_path / "Downloads"
    monkeypatch.setattr(child, "downloads_folder", lambda: folder)
    return folder


def test_a_running_browser_keeps_its_fingerprints_up_to_date(store, two, monkeypatch, capsys):
    folder = store.profile_dir(two[0].id)
    context = Context([])
    jar = child.Cookies(context, store, two[0])
    jar.beat()
    assert cookies.known(folder) == {}
    context.held = HELD
    jar.beat()
    assert cookies.known(folder) == {}  # not at every step
    monkeypatch.setattr(child, "MARKING", -1.0)
    jar.remember()
    assert len(cookies.known(folder)) == 1
    context.held = RuntimeError("closed")
    jar.beat()
    assert len(cookies.known(folder)) == 1  # what was known stays
    assert "cookies not marked: RuntimeError" in capsys.readouterr().err


def test_a_stopped_browser_is_asked_once_more(store, two):
    folder = store.profile_dir(two[0].id)
    jar = child.Cookies(Context(HELD), store, two[0])
    jar.last(folder / "stop")
    assert cookies.known(folder) == {}
    (folder / "stop").write_text("1")
    jar.last(folder / "stop")
    assert len(cookies.known(folder)) == 1


@pytest.fixture
def running(store, two, monkeypatch, downloads):
    """A runner whose profile runs, with the browser's side of an export in a thread."""
    runner = Runner(store)
    state = {"state": "running"}
    monkeypatch.setattr(runner, "status", lambda pid: dict(state))
    context, over = Context(HELD), threading.Event()
    jar = child.Cookies(context, store, two[0])

    def browser():
        while not over.wait(0.02):
            jar.beat()

    thread = threading.Thread(target=browser, daemon=True)
    thread.start()
    yield runner, context, state
    over.set()
    thread.join(5)


def test_an_open_profile_saves_its_cookies_to_downloads(store, two, running, downloads):
    runner, context, state = running
    agent = Agent(store, runner, Secrets(MemoryBackend()))
    said = agent.export_cookies(two[0].id)
    assert said == {"file": str(next(downloads.iterdir())), "count": 1}
    assert cookies.parse((downloads / said["file"]).read_text(encoding="utf-8")) == HELD
    assert store.history(two[0].id)[0]["kind"] == "cookies-saved"
    left = [f.name for f in store.profile_dir(two[0].id).iterdir() if "export" in f.name]
    assert left == []
    with pytest.raises(ApiError, match="one has the same cookies"):
        agent.cookies(two[1].id, {"text": (downloads / said["file"]).read_text(encoding="utf-8")})
    context.held = [{**HELD[0], "value": "fedcba9876543210"}]  # since the browser was marked
    runner.export_cookies(two[0].id)
    assert cookies.known(store.profile_dir(two[0].id)).keys() == cookies.marks(context.held).keys()
    context.held = RuntimeError("0123456789abcdef")
    with pytest.raises(ApiError, match="not saved: RuntimeError$"):
        agent.export_cookies(two[0].id)
    state["state"] = "stopped"
    with pytest.raises(ApiError, match="not open"):
        agent.export_cookies(two[0].id)


def test_two_who_ask_at_once_get_a_file_each(two, running, downloads):
    runner, _, _ = running
    got = []
    threads = [
        threading.Thread(target=lambda: got.append(runner.export_cookies(two[0].id)["file"]))
        for _ in range(3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert sorted(got) == sorted(map(str, downloads.iterdir())) and len(set(got)) == 3


def test_a_browser_that_does_not_answer_is_not_asked_later(store, two, monkeypatch):
    runner = Runner(store)
    folder = store.profile_dir(two[0].id)

    def status(pid):  # one that answers to an earlier request by now
        (folder / child.EXPORTED).write_text(json.dumps({"id": "older", "file": "x", "count": 1}))
        return {"state": "running"}

    monkeypatch.setattr(runner, "status", status)
    with pytest.raises(RuntimeError, match="Look in Downloads"):
        runner.export_cookies(two[0].id, timeout=0.3)
    assert not (folder / child.EXPORT).exists()


def test_a_file_that_cannot_be_written_leaves_nothing_and_the_browser_open(
    store, two, downloads, monkeypatch, capsys
):
    folder = store.profile_dir(two[0].id)
    jar = child.Cookies(Context(HELD), store, two[0])
    jar.remember()

    def full(path, text, **_):
        path.write_text(text[:20])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cookies, "private_write", full)
    (folder / child.EXPORT).write_text(json.dumps({"id": "1"}))
    jar.beat()
    assert json.loads((folder / child.EXPORTED).read_text())["error"] == "No space left on device"
    assert list(downloads.iterdir()) == []
    assert store.history(two[0].id) == []

    monkeypatch.setattr(child, "_write", lambda *a: full(folder / "exported.tmp", "{}"))
    monkeypatch.setattr(child.copies.time, "sleep", lambda s: None)
    (folder / child.EXPORT).write_text(json.dumps({"id": "2"}))
    jar.beat()  # nothing is raised: that would close the browser
    assert "export not told: OSError" in capsys.readouterr().err


def test_a_browser_that_answers_and_closes_has_answered(store, two, monkeypatch, downloads):
    runner = Runner(store)
    folder = store.profile_dir(two[0].id)
    jar = child.Cookies(Context(HELD), store, two[0])

    def status(pid):
        if not (folder / child.EXPORT).exists():
            return {"state": "running"}
        jar.beat()
        return {"state": "stopped"}

    monkeypatch.setattr(runner, "status", status)
    assert runner.export_cookies(two[0].id)["count"] == 1
    assert not (folder / child.EXPORTED).exists()


def test_the_file_is_told_of_once_its_cookies_are_known(store, two, monkeypatch, downloads):
    folder = store.profile_dir(two[0].id)
    known = []
    write = child._write

    def tell(path, said):
        known.append(cookies.known(folder).keys())
        write(path, said)

    monkeypatch.setattr(child, "_write", tell)
    jar = child.Cookies(Context(HELD), store, two[0])
    jar.due = time.monotonic() + 99  # not marked by the way
    (folder / child.EXPORT).write_text(json.dumps({"id": "1"}))
    jar.beat()
    assert known == [cookies.marks(HELD).keys()] and known[0]


@pytest.mark.parametrize("text", ["[1]", "7", "null", '"x"', "{", "{}"])
def test_an_answer_that_is_none(tmp_path, text):
    (tmp_path / "a").write_text(text)
    assert _answer(tmp_path / "a", "1") is None


def test_what_was_asked_of_an_earlier_browser_is_forgotten(store, two):
    folder = store.profile_dir(two[0].id)
    left = [folder / n for n in ("stop", child.EXPORT, child.EXPORTED)]
    for path in left:
        path.write_text("{}")
    child._tidy(folder)
    assert not any(path.exists() for path in left)


def test_downloads_are_where_the_person_has_them(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    if sys.platform == "win32":
        import winreg

        moved = tmp_path / "moved"
        monkeypatch.setenv("SMD_TEST", str(moved))
        monkeypatch.setattr(winreg, "QueryValueEx", lambda *a: (r"%SMD_TEST%", 2))
        assert child.downloads_folder() == moved
        monkeypatch.setattr(winreg, "QueryValueEx", lambda *a: ("%GONE%", 2))
    else:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        (tmp_path / ".config").mkdir()
        named = tmp_path / ".config" / "user-dirs.dirs"
        named.write_text('# XDG_DOWNLOAD_DIR="$HOME/no"\nXDG_DOWNLOAD_DIR="$HOME/Descargas"\n')
        assert child.downloads_folder() == tmp_path / "Descargas"
        named.write_text("")
    assert child.downloads_folder() == tmp_path / "Downloads"


def test_cookies_are_known_from_the_moment_they_go_in(store, two):
    folder = store.profile_dir(two[0].id)
    cookies.remember(folder, [{**HELD[0], "name": "old"}])
    cookies.queue(folder, HELD)

    class Browser:
        def add_cookies(self, given):
            assert (folder / cookies.PENDING).exists()

    assert cookies.load_into(Browser(), folder) == (1, [])
    assert not (folder / cookies.PENDING).exists()
    assert len(cookies.known(folder)) == 2
    if os.name == "posix":
        assert (folder / cookies.MARKS).stat().st_mode & 0o777 == 0o600
