"""Choosing an exit by the system it runs. Nothing here reaches a real proxy."""

import threading
import time

import pytest

from stealthmaven_desktop import exitos, proxycheck
from stealthmaven_desktop.api import Agent, ApiError
from stealthmaven_desktop.keystore import (
    NODEMAVEN_LOGIN,
    NODEMAVEN_PASSWORD,
    MemoryBackend,
    Secrets,
)
from stealthmaven_desktop.runner import Runner
from stealthmaven_desktop.store import Profile, Store

WINDOWS = ["mss", "nop", "wscale", "nop", "nop", "sackOK"]
LINUX = ["mss", "sackOK", "timestamp", "nop", "wscale"]
APPLE = ["mss", "nop", "wscale", "nop", "nop", "timestamp", "sackOK", "eol"]
RUNNING = {"state": "running", "exit_country": "us", "ip": "192.0.2.1"}


@pytest.mark.parametrize(
    ("ttl", "options", "system"),
    [
        (113, WINDOWS, "windows"),
        (128, WINDOWS, "windows"),
        (49, LINUX, "linux"),
        (64, LINUX, "linux"),
        (50, APPLE, "apple"),
        (50, WINDOWS, "other"),
        (113, LINUX, "other"),
        (113, [], "other"),
        (250, WINDOWS, "other"),
    ],
)
def test_the_system_is_read_from_the_ttl_and_the_order_of_options(ttl, options, system):
    assert exitos.guess(ttl, options) == system


@pytest.mark.parametrize("answer", [{}, {"tcpip": None}, {"tcpip": {"tcp_syn": {"ttl": "x"}}}, []])
def test_an_answer_in_another_form_is_no_answer(monkeypatch, answer):
    from stealthmaven import geo

    monkeypatch.setattr(geo, "_fetch", lambda *a: answer)
    assert exitos.read("http://127.0.0.1:1") is None


@pytest.fixture
def services(monkeypatch):
    """Both services: what each answers, None for no answer, and who was asked."""
    from stealthmaven import geo

    packet = {"ttl": 113, "options": WINDOWS}
    answers = {
        exitos.OWN_URL: {"ip": "192.0.2.1", **packet},
        exitos.PUBLIC_URL: {"tcpip": {"tcp_syn": {"src_ip": "192.0.2.2", **packet}}},
    }
    asked = []

    def fetch(url, proxy_url, timeout, tls=None):
        asked.append(url)
        assert (tls is not None) == (url == exitos.OWN_URL)
        return answers[url]

    monkeypatch.setattr(geo, "_fetch", fetch)
    monkeypatch.setitem(exitos._resting, "until", 0.0)
    return answers, asked


def test_the_own_service_is_asked_first_and_alone(services):
    assert exitos.read("http://h:1") == ("windows", "192.0.2.1")
    assert services[1] == [exitos.OWN_URL]


def test_the_public_service_stands_in_and_the_own_one_rests(services, monkeypatch):
    answers, asked = services
    answers[exitos.OWN_URL] = None
    assert exitos.read("http://h:1") == exitos.read("http://h:1") == ("windows", "192.0.2.2")
    assert asked == [exitos.OWN_URL, exitos.PUBLIC_URL, exitos.PUBLIC_URL]
    monkeypatch.setitem(exitos._resting, "until", 0.0)
    exitos.read("http://h:1")
    assert asked[3:] == [exitos.OWN_URL, exitos.PUBLIC_URL]


def test_an_exit_that_is_away_does_not_put_the_own_service_to_rest(services):
    answers, asked = services
    answers.update(dict.fromkeys(answers))
    assert exitos.read("http://h:1") is exitos.read("http://h:1") is None
    assert asked == [exitos.OWN_URL, exitos.PUBLIC_URL] * 2


def test_only_the_own_certificate_is_trusted():
    trusted = exitos._own_tls().get_ca_certs()
    assert [dict(x[0] for x in c["subject"])["commonName"] for c in trusted] == ["first-packet"]


class Exits:
    """Proxy sessions by name: the profile's own first, then whatever the search opens."""

    def __init__(self, own, others):
        self.own, self.others, self.asked = own, list(others), []
        self.lock = threading.Lock()

    def check(self, store, secrets, profile, other="", fits=False):
        if not other:
            return {"ok": True, "country": "us", "ip": "192.0.2.1", **self.own}
        with self.lock:
            self.asked.append(other)
            found = self.others.pop(0) if self.others else {"ok": False, "os": "linux"}
        return {"error": "", "country": "us", "ip": "192.0.2.2", **found}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    secrets = Secrets(MemoryBackend())
    secrets.set(NODEMAVEN_LOGIN, "u")
    secrets.set(NODEMAVEN_PASSWORD, "p")
    store = Store(tmp_path)
    agent = Agent(store, Runner(store, secrets), secrets)
    agent.started = []
    monkeypatch.setattr(
        agent.runner, "start", lambda pid, cdp=False: agent.started.append(pid) or RUNNING
    )
    monkeypatch.setattr(exitos, "MAX_TRIES", 12)
    return agent


def play(agent, monkeypatch, own, others=(), **profile):
    exits = Exits(own, others)
    monkeypatch.setattr(proxycheck, "check", exits.check)
    values = {"name": "a", "country": "us", "exit_os": "windows", **profile}
    p = agent.store.add(Profile(**values))
    session = lambda: proxycheck.session(agent.store, agent.store.get(p.id))[0]  # noqa: E731
    return p, exits, session


FITS = {"ok": True, "os": "windows"}
OTHER = {"ok": False, "os": "linux"}


def test_a_new_profile_takes_the_first_exit_that_fits(agent, monkeypatch):
    p, exits, session = play(agent, monkeypatch, {"os": "linux"}, [OTHER, OTHER, FITS])
    before = session()
    agent.start(p.id, {})
    assert session() != before
    assert [s for s in exits.asked if s.endswith(session())]
    assert agent.started == [p.id]


def test_an_exit_that_fits_already_is_kept(agent, monkeypatch):
    p, exits, session = play(agent, monkeypatch, {"os": "windows"})
    before = session()
    agent.start(p.id, {})
    assert exits.asked == [] and session() == before and agent.started == [p.id]


def test_an_account_does_not_change_its_ip_by_itself(agent, monkeypatch):
    p, exits, session = play(agent, monkeypatch, {"os": "linux"}, [FITS], last_used=1)
    before = session()
    with pytest.raises(ApiError, match="the exit runs Android or Linux"):
        agent.start(p.id, {})
    assert exits.asked == [] and session() == before and agent.started == []


def test_a_system_that_cannot_be_read_stops_nothing(agent, monkeypatch):
    p, exits, _ = play(agent, monkeypatch, {"os": None})
    agent.start(p.id, {})
    assert exits.asked == [] and agent.started == [p.id]


def test_a_new_profile_does_not_settle_on_an_exit_that_keeps_changing(agent, monkeypatch):
    unsteady = {"os": None, "steady": False}
    p, exits, session = play(agent, monkeypatch, unsteady, [FITS])
    before = session()
    agent.start(p.id, {})
    assert exits.asked and session() != before and agent.started == [p.id]


def test_a_profile_that_asks_for_no_system_starts_without_a_check(agent, monkeypatch):
    p, _, _ = play(agent, monkeypatch, {}, exit_os="")
    monkeypatch.setattr(proxycheck, "check", None)
    agent.start(p.id, {})
    assert agent.started == [p.id]


def test_a_search_that_finds_nothing_leaves_the_exit_as_it_was(agent, monkeypatch):
    p, exits, session = play(agent, monkeypatch, {"os": "linux"}, last_used=1, pinned_country="us")
    before = session()
    with pytest.raises(ApiError, match="among 12 tried: 12 Android or Linux"):
        agent.new_exit(p.id)
    assert session() == before and agent.store.get(p.id).pinned_country == "us"
    assert agent.get(p.id)["search"] is None


def test_a_refused_login_ends_the_search_at_once(agent, monkeypatch):
    refused = {"ok": False, "error": "the proxy answered: HTTP/1.1 407 Auth"}
    p, exits, _ = play(agent, monkeypatch, {"os": "linux"}, [refused] * 12)
    with pytest.raises(ApiError, match="407"):
        agent.new_exit(p.id)
    assert len(exits.asked) <= 2 * exitos.PARALLEL


def test_a_service_that_is_down_ends_the_search_early(agent, monkeypatch):
    p, exits, _ = play(agent, monkeypatch, {}, [{"ok": False, "os": None}] * 12)
    with pytest.raises(ApiError, match="could not read the system"):
        agent.new_exit(p.id)


def test_a_search_can_be_cancelled_and_is_not_started_twice(agent, monkeypatch):
    p, _, session = play(agent, monkeypatch, {"os": "linux"})
    own = proxycheck.check
    monkeypatch.setattr(
        proxycheck, "check", lambda *a, **kw: time.sleep(0.3 if len(a) > 3 else 0) or own(*a, **kw)
    )
    before, said = session(), []

    def start():
        try:
            agent.start(p.id, {})
        except ApiError as exc:
            said.append(str(exc))

    thread = threading.Thread(target=start)
    thread.start()
    deadline = time.monotonic() + 10
    while not (agent.get(p.id)["search"] or {}).get("tried"):
        assert time.monotonic() < deadline, said
        time.sleep(0.02)
    with pytest.raises(ApiError, match="already looking"):
        agent.new_exit(p.id)
    agent.stop(p.id)
    thread.join(5)
    assert said == ["the search was cancelled"]
    assert session() == before and agent.started == []


def test_a_profile_changed_during_the_search_keeps_the_change(agent, monkeypatch):
    p, _, session = play(agent, monkeypatch, {"os": "linux"}, [FITS])
    before, own = session(), proxycheck.check

    def check(*a, **kw):
        if len(a) > 3:
            agent.update(p.id, {"country": "de"})
        return own(*a, **kw)

    monkeypatch.setattr(proxycheck, "check", check)
    with pytest.raises(ApiError, match="changed meanwhile"):
        agent.new_exit(p.id)
    assert session() == before and agent.store.get(p.id).country == "de"


def test_a_start_keeps_the_system_only_for_the_same_address(agent, monkeypatch):
    p, _, _ = play(agent, monkeypatch, {"os": "windows"})
    agent.start(p.id, {})
    assert agent.get(p.id)["check"]["os"] == "windows"
    monkeypatch.setattr(
        agent.runner, "start", lambda pid, cdp=False: {**RUNNING, "ip": "192.0.2.99"}
    )
    agent.start(p.id, {})
    assert "os" not in agent.get(p.id)["check"]


def test_another_system_asked_for_voids_the_check_and_keeps_the_country(agent, monkeypatch):
    p, _, _ = play(agent, monkeypatch, {"os": "linux"}, pinned_country="us", exit_os="linux")
    agent.check(p.id)
    view = agent.update(p.id, {"exit_os": "windows"})
    assert view["check"] is None and view["pinned_country"] == "us"
    with pytest.raises(ApiError, match="exit system"):
        agent.update(p.id, {"exit_os": "beos"})


class Relay:
    def __init__(self, proxy):
        pass

    def start(self):
        return "http://127.0.0.1:1"

    def stop(self):
        pass


@pytest.mark.parametrize(
    ("system", "country", "ok", "os"),
    [
        (("windows", "192.0.2.1"), "US", True, "windows"),
        (("linux", "192.0.2.1"), "US", False, "linux"),
        (("windows", "192.0.2.9"), "US", False, None),  # another exit answered
        (("windows", "192.0.2.1"), "PL", False, "windows"),
        (None, "US", False, None),
    ],
)
def test_only_an_exit_with_all_that_was_asked_fits(tmp_path, monkeypatch, system, country, ok, os):
    from stealthmaven import geo, relay

    monkeypatch.setattr(relay, "Relay", Relay)
    monkeypatch.setattr(relay, "explain_failure", lambda r: None)
    monkeypatch.setattr(proxycheck, "upstream", lambda *a: {"server": "http://h:1"})
    monkeypatch.setattr(exitos, "read", lambda url: system)
    monkeypatch.setattr(
        geo, "lookup", lambda url, timeout: geo.Exit("192.0.2.1", country, "America/Chicago")
    )
    p = Profile(name="a", country="us", exit_os="windows")
    found = proxycheck.check(Store(tmp_path), None, p, "s", fits=True)
    assert (found["ok"], found["os"]) == (ok, os)


def test_a_start_waits_for_no_search_and_a_search_replaces_no_open_exit(agent, monkeypatch):
    p, _, session = play(
        agent, monkeypatch, {"os": "windows"}, [FITS], last_used=1, pinned_country="us"
    )
    agent.check(p.id)
    before, own = session(), proxycheck.check

    def check(*a, **kw):
        if len(a) > 3:
            with pytest.raises(ApiError, match="already looking"):
                agent.start(p.id, {})
            monkeypatch.setattr(agent.runner, "status", lambda pid: RUNNING)
        return own(*a, **kw)

    monkeypatch.setattr(proxycheck, "check", check)
    monkeypatch.setattr(exitos, "PARALLEL", 1)
    with pytest.raises(ApiError, match="started meanwhile"):
        agent.new_exit(p.id)
    assert session() == before and agent.store.get(p.id).pinned_country == "us"


def test_a_profile_changed_during_the_first_check_is_not_searched_for(agent, monkeypatch):
    p, exits, session = play(agent, monkeypatch, {"os": "linux"}, [FITS])
    before, own = session(), proxycheck.check

    def check(*a, **kw):
        agent.update(p.id, {"country": "de", "exit_os": ""})
        return own(*a, **kw)

    monkeypatch.setattr(proxycheck, "check", check)
    with pytest.raises(ApiError, match="changed meanwhile"):
        agent.start(p.id, {})
    assert exits.asked == [] and session() == before and agent.started == []


def test_a_deleted_profile_ends_its_search_and_leaves_nothing_behind(agent, monkeypatch):
    p, exits, _ = play(agent, monkeypatch, {"os": "linux"})
    own = proxycheck.check

    def check(*a, **kw):
        if len(exits.asked) == 0:
            agent.delete(p.id)
        return own(*a, **kw)

    monkeypatch.setattr(proxycheck, "check", check)
    monkeypatch.setattr(exitos, "PARALLEL", 1)
    with pytest.raises(ApiError, match="changed meanwhile"):
        agent.new_exit(p.id)
    assert len(exits.asked) <= 2
    assert not agent.store.profile_dir(p.id).exists()


def test_a_service_that_is_down_does_not_blame_the_proxy(tmp_path, monkeypatch):
    from stealthmaven import geo, relay

    monkeypatch.setattr(relay, "Relay", Relay)
    monkeypatch.setattr(relay, "explain_failure", lambda r: "the proxy answered: HTTP/1.1 502")
    monkeypatch.setattr(proxycheck, "upstream", lambda *a: {"server": "http://h:1"})
    monkeypatch.setattr(exitos, "read", lambda url: None)
    monkeypatch.setattr(
        geo, "lookup", lambda url, timeout: geo.Exit("192.0.2.1", "US", "America/Chicago")
    )
    p = Profile(name="a", country="us", exit_os="windows")
    found = proxycheck.check(Store(tmp_path), None, p)
    assert found["ok"] and found["os"] is None


def test_a_country_chosen_during_a_search_is_kept(agent, monkeypatch):
    p, _, session = play(agent, monkeypatch, {"os": "linux"}, [FITS])
    before, own = session(), proxycheck.check

    def check(*a, **kw):
        if len(a) > 3:
            agent.repin(p.id, {"country": "pl"})
        return own(*a, **kw)

    monkeypatch.setattr(proxycheck, "check", check)
    with pytest.raises(ApiError, match="changed meanwhile"):
        agent.new_exit(p.id)
    assert session() == before and agent.store.get(p.id).pinned_country == "pl"


def test_a_new_profile_leaves_a_wrong_country_whose_system_is_unread(agent, monkeypatch):
    elsewhere = {"os": None, "country": "pl", "warning": "the profile has to exit in us"}
    p, exits, session = play(agent, monkeypatch, elsewhere, [FITS])
    before = session()
    agent.start(p.id, {})
    assert exits.asked and session() != before and agent.started == [p.id]


def test_a_refused_start_says_why_until_an_exit_fits(agent, monkeypatch):
    p, exits, _ = play(agent, monkeypatch, {"os": "linux"}, last_used=1.0)
    with pytest.raises(ApiError, match="Android or Linux"):
        agent.start(p.id, {})
    status = agent.status(p.id)
    assert status["reason"] == "system" and "Android or Linux" in status["error"]
    agent.check(p.id)
    assert agent.status(p.id)["reason"] == "system"
    exits.own["os"] = "windows"
    agent.check(p.id)
    assert agent.status(p.id) == {"state": "stopped"}


def test_a_search_a_wrong_login_ended_is_the_proxys_failure(agent, monkeypatch):
    refused = {"ok": False, "os": None, "error": "the proxy answered: HTTP/1.1 407"}
    p, _, _ = play(agent, monkeypatch, {"os": "linux"}, [refused])
    with pytest.raises(ApiError, match="407"):
        agent.start(p.id, {})
    assert agent.status(p.id)["reason"] == "failed"
