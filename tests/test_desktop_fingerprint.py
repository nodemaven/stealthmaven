"""What a profile's browser says of itself: the judgement offline, and real browsers."""

import json
import os
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from stealthmaven_desktop import child, fingerprint
from stealthmaven_desktop.api import Agent
from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.runner import Runner
from stealthmaven_desktop.store import Profile, Store

WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/150.0.0.0"
HEADERS = {
    "User-Agent": WINDOWS,
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "Sec-CH-UA": '"Chromium";v="150", "Not A Brand";v="8"',
    "Sec-CH-UA-Platform": '"Windows"',
}
LOOK = {"at": 5.0, "clashes": [], "place": True, "webrtc": True, "engine": "patchright"}


def said(**changes):
    page = {
        "timezone": "Europe/Berlin",
        "languages": ["de-DE", "de", "en"],
        "ua": WINDOWS,
        "platform": "Win32",
        "cores": 8,
        "gpu": "a card",
    }
    seen = {"page": page, "worker": dict(page), "shared": dict(page), "candidates": []}
    return {**seen, "webdriver": False, "samePlace": True, **changes}


def about(seen, headers=HEADERS):
    return [c["what"] for c in fingerprint.judge(seen, headers, "Europe/Paris")]


def test_a_browser_that_agrees_with_itself_has_no_clash():
    assert about(said()) == []
    assert about(said(samePlace=None, candidates=None)) == []
    assert about(said(candidates=["candidate:1 1 udp 2 x-y.local 5 typ host"])) == []


def test_firefox_which_sends_no_hints_has_no_clash():
    agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:150.0) Gecko/20100101 Firefox/150.0"
    seen = said()
    for part in ("page", "worker", "shared"):
        seen[part]["ua"] = agent
    hints = {"Sec-CH-UA": None, "Sec-CH-UA-Platform": None}
    assert about(seen, {**HEADERS, "User-Agent": agent, **hints}) == []


@pytest.mark.parametrize("where", ["worker", "shared"])
@pytest.mark.parametrize(
    "field, value, what",
    [
        ("timezone", "Asia/Tokyo", "timezone"),
        ("languages", ["ru-RU"], "languages"),
        ("ua", "another", "browser"),
        ("platform", "Linux x86_64", "system"),
        ("cores", 4, "hardware"),
        ("gpu", "another card", "hardware"),
    ],
)
def test_a_worker_that_says_something_else_is_a_clash(where, field, value, what):
    seen = said()
    seen[where][field] = value
    assert about(seen) == [what]


@pytest.mark.parametrize(
    "changes, headers, what",
    [
        ({"samePlace": False}, {}, "timezone"),
        ({"webdriver": True}, {}, "automation"),
        ({"candidates": ["candidate:1 1 udp 2 192.168.0.5 5 typ host"]}, {}, "webrtc"),
        ({}, {"Accept-Language": "en-US"}, "languages"),
        ({}, {"User-Agent": "another"}, "browser"),
        ({}, {"Sec-CH-UA": '"Chromium";v="149"'}, "browser"),
        ({}, {"Sec-CH-UA": '"Chromium";v="150", "Google Chrome";v="149"'}, "browser"),
        ({}, {"Sec-CH-UA": '"HeadlessChrome";v="150", "Chromium";v="150"'}, "browser"),
        ({}, {"Sec-CH-UA-Platform": '"Linux"'}, "system"),
    ],
)
def test_what_contradicts_the_page_is_a_clash(changes, headers, what):
    assert about(said(**changes), {**HEADERS, **headers}) == [what]


def test_an_address_of_this_computer_is_not_repeated():
    seen = said(candidates=["candidate:1 1 udp 2 192.168.0.5 5 typ host"])
    assert "192.168" not in json.dumps(fingerprint.judge(seen, HEADERS))


def test_a_name_and_a_platform_of_two_systems_are_a_clash():
    seen = said()
    for part in ("page", "worker", "shared"):
        seen[part]["platform"] = "MacIntel"
    assert about(seen) == ["system"]


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def opened(store, profile, version="150.0.1.2", **look):
    event = store.note(profile.id, "opened")
    store.mark(event, up=True, browser=version, **({"look": {**LOOK, **look}} if look else {}))
    return event


def test_the_last_opening_counts_until_something_it_depends_on_changes(store):
    p = store.add(Profile(name="p"))
    agent = Agent(store, Runner(store), Secrets(MemoryBackend()))

    def shown():
        return agent.list({})["profiles"][0]["fingerprint"]

    assert shown() is None
    opened(store, p, at=7.0)
    assert shown() == {**LOOK, "at": 7.0}
    store.note(p.id, "changed", fields=["notes", "tags"])
    assert shown()["at"] == 7.0
    for kind, data in [
        ("new-ip", {}),
        ("ip", {"up": True}),
        *(("changed", {"fields": [f]}) for f in ("timezone", "locale", "engine", "proxy_url")),
    ]:
        store.note(p.id, kind, **data)
        assert shown() is None, (kind, data)
        opened(store, p, at=8.0)
        assert shown()["at"] == 8.0
    opened(store, p)  # this one could not be looked at: the older answer is not its
    assert shown() is None


class Looked:
    def __init__(self, monkeypatch, answer):
        self.asked, self.answer = [], answer
        monkeypatch.setattr(fingerprint, "check", self)

    def __call__(self, context, zone, chromium, webrtc):
        self.asked.append((zone, webrtc))
        return self.answer and {**self.answer, "webrtc": webrtc}


def look(store, profile, version="150.0.1.2", zone="Europe/Paris"):
    opening = child.Opening(store, store.get(profile.id))
    opening.up(version)
    opening.look(None, zone, version)
    return store.history(profile.id)[0].get("look")


def test_webrtc_is_read_once_for_each_version_of_the_browser(store, monkeypatch):
    p = store.add(Profile(name="p"))
    asked = Looked(monkeypatch, {"at": 1.0, "clashes": [], "place": True}).asked
    assert look(store, p)["webrtc"] and look(store, p)["webrtc"]
    look(store, p, "151.0.1.2")
    p.engine = "chrome"
    store.update(p)
    look(store, p, "151.0.1.2")
    look(store, p, None)
    assert [webrtc for _, webrtc in asked] == [True, False, True, True, True]


def test_webrtc_that_showed_an_address_is_read_again(store, monkeypatch):
    p = store.add(Profile(name="p"))
    found = [{"what": "webrtc", "text": "x"}]
    asked = Looked(monkeypatch, {"at": 1.0, "clashes": found, "place": True}).asked
    look(store, p)
    look(store, p)
    assert [webrtc for _, webrtc in asked] == [True, True]


def test_a_browser_that_did_not_answer_counts_as_not_checked(store, monkeypatch):
    p = store.add(Profile(name="p"))
    Looked(monkeypatch, None)
    assert look(store, p) is None
    assert store.looks([p.id]) == {}


def test_a_socks_proxy_is_not_asked_for_this_computers_page(store, monkeypatch):
    socks = {"proxy_kind": "custom", "proxy_url": "socks5://192.0.2.1:1080"}
    p = store.add(Profile(name="p", timezone="UTC", locale="en-US", **socks))
    asked = Looked(monkeypatch, {"at": 1.0, "clashes": [], "place": False}).asked
    assert look(store, p, zone=None) is None and asked == []
    p.proxy_kind = "none"  # the address of before is still there
    store.update(p)
    assert look(store, p, zone=None) and asked == [("", True)]


def test_a_history_that_cannot_be_written_leaves_the_browser_open(store, monkeypatch, capsys):
    p = store.add(Profile(name="p"))
    Looked(monkeypatch, {"at": 1.0, "clashes": [], "place": True})
    opening = child.Opening(store, p)
    opening.up("150")

    def locked(*_, **__):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "mark", locked)
    opening.look(None, "", "150")
    assert "fingerprint not written" in capsys.readouterr().err


def test_a_browser_without_a_tab_gets_one():
    made = SimpleNamespace(url="about:blank")
    context = SimpleNamespace(pages=[], new_page=lambda: made)
    assert fingerprint._blank(context, chromium=True) == (made, True)


def test_the_time_zone_of_the_ip_is_still_known_after_a_start(tmp_path, monkeypatch):
    store = Store(tmp_path)
    p = store.add(Profile(name="a", country="us", timezone="Asia/Tokyo"))
    agent = Agent(store, Runner(store), Secrets(MemoryBackend()))
    up = {"state": "running", "exit_country": "us", "exit_timezone": "America/Chicago"}
    monkeypatch.setattr(agent.runner, "start", lambda *a, **k: {**up, "ip": "192.0.2.7"})
    agent.start(p.id, {})
    assert agent.get(p.id)["check"]["timezone"] == "America/Chicago"


# In a process of its own: a driver started in this one stays with its thread.
REAL = """
import json, sqlite3, sys, warnings
from pathlib import Path
warnings.simplefilter("ignore")
from stealthmaven import launch
from stealthmaven_desktop import fingerprint
root, broken = Path(sys.argv[1]), sys.argv[2]
out = {}
with launch(profile="p", lookup=False, timezone="Europe/Berlin", locale="de-DE",
            headless=True) as b:
    if broken:
        b.context.add_init_script(broken)
        b.context.new_page()
        b.context.pages[0].close()
    out["near"] = fingerprint.check(b.context, "Europe/Paris")
    out["far"] = fingerprint.check(b.context, "America/New_York", webrtc=False)
    page = b.context.pages[0]
    out["left"] = [page.url, page.locator("iframe").count(), len(b.context.pages)]
    page.goto("data:text/html,theirs")
    out["busy"] = fingerprint.check(b.context, "", webrtc=False)
    out["theirs"] = [p.url for p in b.context.pages]
    out["late"] = fingerprint.check(b.context, "", timeout=0)
[found] = root.rglob("History")
with sqlite3.connect(found) as conn:
    out["history"] = [u for (u,) in conn.execute("SELECT url FROM urls") if "127.0.0.1" in u]
print(json.dumps(out))
"""


def really(tmp_path, broken=""):
    env = {**os.environ, "STEALTHMAVEN_HOME": str(tmp_path), "PYTHONUTF8": "1"}
    command = [sys.executable, "-c", REAL, str(tmp_path), broken]
    ran = subprocess.run(command, env=env, capture_output=True, text=True, timeout=120)
    if ran.returncode and "install" in ran.stderr.lower():
        pytest.skip(ran.stderr[-80:])
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout.splitlines()[-1])


def test_a_real_browser_agrees_and_keeps_no_trace_of_the_check(tmp_path):
    out = really(tmp_path)
    near = out["near"]
    assert near["clashes"] == [] and near["place"] and near["webrtc"], near
    assert [c["what"] for c in out["far"]["clashes"]] == ["timezone"]
    assert "Europe/Berlin" in out["far"]["clashes"][0]["text"]
    assert out["left"] == ["about:blank", 0, 1]
    assert out["busy"]["clashes"] == [] and not out["busy"]["place"]
    assert out["theirs"] == ["data:text/html,theirs"]
    assert out["late"] is None
    assert out["history"] == []


def test_a_real_page_that_lies_alone_is_found_out(tmp_path):
    lie = "Object.defineProperty(Navigator.prototype, 'hardwareConcurrency', {get: () => 3});"
    assert [c["what"] for c in really(tmp_path, lie)["near"]["clashes"]] == ["hardware"]


def test_a_worker_that_never_answers_is_not_called_fine(tmp_path):
    out = really(tmp_path, "window.Worker = function () {};")
    assert out["near"] is None
    assert [c["what"] for c in out["far"]["clashes"]] == ["timezone"]


def test_a_start_writes_what_it_saw_into_the_history(tmp_path, monkeypatch):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    store = Store(tmp_path)
    p = store.add(Profile(name="p", proxy_kind="none", timezone="Asia/Tokyo"))
    runner = Runner(store, lookup=False)
    try:
        state = runner.start(p.id)
        if state["state"] == "failed" and "install" in state.get("error", "").lower():
            pytest.skip(state["error"][:80])
        assert state["state"] == "running", state
        seen = store.looks([p.id])[p.id]
        assert seen["clashes"] == [] and seen["webrtc"] and not seen["place"], seen
        assert seen["engine"] == "patchright"
    finally:
        runner.stop(p.id)


def test_a_closed_window_is_no_error(capsys):
    def gone():
        raise RuntimeError("the browser was closed")

    page = SimpleNamespace(url="about:blank", evaluate=lambda *_: gone())
    assert fingerprint.check(SimpleNamespace(pages=[page])) is None
    assert "fingerprint not checked" in capsys.readouterr().err
