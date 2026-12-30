"""The history of a profile, and one site's profiles kept off one IP."""

import json
import threading
import time
from types import SimpleNamespace

import pytest

from stealthmaven.geo import Exit
from stealthmaven_desktop import child, copies, history
from stealthmaven_desktop.api import Agent, ApiError
from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.runner import Runner
from stealthmaven_desktop.store import Profile, Store

IP, OTHER_IP = "192.0.2.7", "192.0.2.8"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.fixture
def two(store):
    """Two accounts of one shop."""
    return [store.add(Profile(name=n, site="shop.example")) for n in ("one", "two")]


@pytest.mark.parametrize(
    "typed, site",
    [
        ("", ""),
        ("facebook.com", "facebook.com"),
        (" https://www.Facebook.com/login?next=1 ", "www.facebook.com"),
        ("seller.shop.example:8443/x", "seller.shop.example:8443"),
    ],
)
def test_a_site_is_kept_as_its_host(store, typed, site):
    assert store.add(Profile(name="p", site=typed)).site == site


@pytest.mark.parametrize(
    "typed", ["facebook", "my shop.com", "http://[::1", "http://[::1]/", "shop.example:port", "."]
)
def test_what_is_no_site_is_refused(store, typed):
    with pytest.raises(ValueError, match="^site: "):
        store.add(Profile(name="p", site=typed))


def test_the_second_account_of_a_site_is_told_and_the_first_keeps_the_ip(store, two):
    one, second = two
    assert store.open_from(one, IP)[1] is None
    assert store.open_from(second, IP)[1]["name"] == "one"
    assert store.open_from(second, OTHER_IP)[1] is None
    assert store.open_from(one, IP)[1] is None
    found = store.shared({one.id: IP, second.id: IP})
    assert set(found) == {second.id} and found[second.id]["kept"] is False
    kinds = [(e["kind"], e["ip"]) for e in store.history(second.id)]
    assert kinds == [("opened", OTHER_IP), ("shared", IP)]


def let_share(store, p, other):
    p.shares = [f"{other.id} {IP}"]
    store.update(p)


def test_when_both_were_opened_only_the_later_one_is_told(store, two):
    one, second = two
    store.open_from(one, IP)
    let_share(store, second, one)
    store.open_from(second, IP)
    second.shares = []
    store.update(second)
    assert set(store.shared({one.id: IP, second.id: IP})) == {second.id}


def test_an_ip_no_browser_was_opened_from_is_not_taken(store, two):
    for kind in ("moved", "shared", "kept"):
        store.note(two[0].id, kind, IP)
    assert not store.shared({two[1].id: IP})


@pytest.mark.parametrize(
    "site, told",
    [("www.shop.example:8443", 1), ("seller.shop.example", 1), ("myshop.example", 0), ("", 0)],
)
def test_only_accounts_of_one_site_count(store, two, site, told):
    store.open_from(two[0], IP)
    other = store.add(Profile(name="other", site=site))
    assert len(store.shared({other.id: IP})) == told


def test_addresses_of_one_ipv6_network_are_one_connection(store, two):
    store.open_from(two[0], "2001:db8:1:2::5")
    assert store.shared({two[1].id: "2001:db8:1:2:9::1"})
    assert not store.shared({two[1].id: "2001:db8:1:3::5"})


def test_an_old_opening_and_a_deleted_profile_do_not_count(store, two, monkeypatch):
    store.open_from(two[0], IP)
    later = history.time.time() + history.MEMORY + 1
    with monkeypatch.context() as m:
        m.setattr(history.time, "time", lambda: later)
        assert not store.shared({two[1].id: IP})
    assert store.shared({two[1].id: IP})
    store.delete(two[0].id)
    assert not store.shared({two[1].id: IP})
    assert two[0].id not in store.last_events()


def test_of_two_starts_at_once_one_is_told(store, two):
    ready, got = threading.Barrier(2), []

    def start(p):
        ready.wait()
        got.append(store.open_from(p, IP)[1])

    threads = [threading.Thread(target=start, args=(p,)) for p in two]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert sorted(g is None for g in got) == [False, True]


def exit_(ip=IP, country="US"):
    return Exit(ip, country, "America/Chicago", None, None, "Dallas", "test")


class Context:
    def __init__(self, *urls):
        self.pages = [
            SimpleNamespace(url=u, goto=lambda url, **kw: self.asked.append(url)) for u in urls
        ]
        self.asked = []

    def new_page(self):
        return SimpleNamespace(goto=lambda url, **kw: self.asked.append(url))


@pytest.mark.parametrize(
    "site, tabs, asked",
    [
        ("shop.example", ["about:blank"], ["https://shop.example/"]),
        ("shop.example", [], ["https://shop.example/"]),
        ("shop.example", ["about:blank", "https://shop.example/cart"], []),
        ("", ["about:blank"], []),
    ],
)
def test_the_site_opens_when_no_tabs_came_back(site, tabs, asked):
    context = Context(*tabs)
    child.open_site(context, site)
    assert context.asked == asked


@pytest.fixture
def launched(store, monkeypatch):
    """`child.run` with a browser that is closed at once, exiting at `exits`."""
    import stealthmaven

    exits, during = [exit_()], []

    class Browser:
        screen = cdp_endpoint = cdp_websocket = None
        local_ports = []
        context = Context("about:blank")

        def __init__(self, found):
            self.identity = SimpleNamespace(exit=found, timezone=found.timezone, locale="en-US")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def launch(accept_exit, profile, **_):
        found = exits.pop(0)
        accept_exit(found)
        during.append(store.history(profile)[0])
        if not exits:
            return Browser(found)
        raise RuntimeError("no browser")

    monkeypatch.setattr(stealthmaven, "launch", launch)
    monkeypatch.setattr(child, "hand_over", lambda *a, **kw: None)
    monkeypatch.setattr(child, "wait_until_closed", lambda *a, **kw: None)
    return exits, during


def test_a_start_and_its_end_are_one_line_of_the_history(store, two, launched):
    assert child.run(store.root, two[0].id) == 0
    [event] = store.history(two[0].id)
    assert (event["kind"], event["ip"], event["country"], event["city"], event["up"]) == (
        "opened", IP, "us", "Dallas", True,
    )  # fmt: skip
    assert event["until"] >= event["at"]
    assert "up" not in launched[1][0]  # written before the browser was there


def test_the_site_is_opened_for_a_person_and_not_for_a_script(store, two, launched, monkeypatch):
    asked = []
    monkeypatch.setattr(child, "open_site", lambda context, site: asked.append(site))
    child.run(store.root, two[0].id, cdp=True)
    assert asked == []
    launched[0].append(exit_())
    child.run(store.root, two[0].id)
    assert asked == ["shop.example"]


def test_a_start_on_the_other_accounts_ip_opens_no_browser(store, two, launched):
    store.open_from(two[0], IP)
    assert child.run(store.root, two[1].id) == child.EXIT_SHARED
    state = json.loads((store.profile_dir(two[1].id) / "status.json").read_text())
    assert state["state"] == "shared" and state["ip"] == IP and "one" in state["error"]
    assert launched[1] == [] and store.get(two[1].id).last_used == 0


def test_a_browser_that_did_not_come_up_was_no_opening(store, two, launched):
    launched[0].append(exit_())
    args = ["--root", str(store.root), "--profile", two[0].id]
    assert child.main(args) == child.EXIT_FAILED
    assert store.history(two[0].id) == []
    assert not store.shared({two[1].id: IP})


def test_an_exit_in_another_country_is_noted(store, launched):
    p = store.add(Profile(name="p", pinned_country="de"))
    assert child.run(store.root, p.id) == child.EXIT_MOVED
    [event] = store.history(p.id)
    assert (event["kind"], event["country"], event["ip"]) == ("moved", "us", IP)


@pytest.fixture
def agent(store):
    return Agent(store, Runner(store), Secrets(MemoryBackend()))


def view(agent, p):
    return next(v for v in agent.list({})["profiles"] if v["id"] == p.id)


def test_a_check_finds_a_shared_ip_and_sharing_can_be_allowed(agent, store, two):
    store.open_from(two[0], IP)
    agent._checks[two[1].id] = {"ok": True, "ip": IP, "country": "us", "at": 0}
    assert view(agent, two[1])["shared"]["name"] == "one"
    assert view(agent, two[0])["shared"] is None
    with pytest.raises(ApiError, match="ip and with are required"):
        agent.keep_ip(two[1].id, {"ip": "here", "with": two[0].id})
    elsewhere = store.add(Profile(name="x", site="other.example"))
    for other in (two[1], elsewhere):
        with pytest.raises(ApiError, match="with: expected another profile"):
            agent.keep_ip(two[1].id, {"ip": IP, "with": other.id})
    assert agent.keep_ip(two[1].id, {"ip": IP, "with": two[0].id})["shared"]["kept"] is True
    assert store.open_from(two[1], IP)[1] is None
    with pytest.raises(ApiError, match="unknown fields"):
        agent.update(two[1].id, {"shares": []})


def test_a_refused_start_names_the_other_until_it_is_settled(agent, store, two):
    store.open_from(two[0], IP)
    agent.runner._failures[two[1].id] = {"reason": "shared", "error": "e", "ip": IP}
    assert view(agent, two[1])["shared"]["id"] == two[0].id
    agent.new_exit(two[1].id)
    now = view(agent, two[1])
    assert now["shared"] is None and now["status"] == {"state": "stopped"}


def test_changes_are_noted_by_name_and_without_their_values(agent, store):
    pid = agent.create(
        {"name": "p", "proxy_kind": "custom", "proxy_url": "http://u:pw@h.example:1"}
    )["id"]
    agent.update(pid, {"name": "p", "notes": "x"})
    agent.update(pid, {"proxy_url": "http://u:other@h.example:1"})
    agent.update(pid, {"notes": "x"})
    agent.repin(pid, {"country": "pl"})
    agent.new_exit(pid)
    events = agent.history(pid, {})["events"]
    assert [(e["kind"], e.get("fields"), e.get("country")) for e in events] == [
        ("new-ip", None, None),
        ("country", None, "pl"),
        ("changed", ["proxy_url"], None),
        ("changed", ["notes"], None),
    ]
    assert b"other" not in store.db_path.read_bytes()
    assert view(agent, store.get(pid))["last_event"] >= events[0]["at"]


def test_a_search_does_not_take_an_ip_another_account_was_on(agent, store, two, monkeypatch):
    from stealthmaven_desktop import proxycheck

    ips = [IP, OTHER_IP]
    monkeypatch.setattr(
        proxycheck,
        "check",
        lambda *a, **kw: {
            "ok": True,
            "ip": ips.pop(0) if ips else IP,
            "country": "us",
            "os": "linux",
        },
    )
    store.open_from(two[0], IP)
    p = store.get(two[1].id)
    p.exit_os = "linux"
    store.update(p)
    assert agent.new_exit(p.id)["check"]["ip"] == OTHER_IP
    ips[:] = [IP]
    let_share(store, store.get(p.id), two[0])
    assert agent.new_exit(p.id)["check"]["ip"] == IP


def test_a_start_refused_for_its_ip_says_which_until_a_check_finds_another(
    agent, store, two, monkeypatch
):
    from stealthmaven_desktop import proxycheck

    store.open_from(two[0], IP)
    refused = {"state": "shared", "error": "e", "ip": IP}
    monkeypatch.setattr(Runner, "_start", lambda self, pid, *a: self._free(pid) or refused, False)
    monkeypatch.setattr(
        Runner, "_free", lambda self, pid: self._paths(pid)[0].unlink(), raising=False
    )
    with pytest.raises(ApiError):
        agent.start(two[1].id, {})
    now = view(agent, two[1])
    stopped = {"state": "stopped", "reason": "shared", "error": "e", "ip": IP}
    assert abs(now["status"].pop("at") - time.time()) < 30
    assert now["status"] == stopped
    assert now["shared"]["name"] == "one"
    found = {"ok": True, "ip": OTHER_IP, "country": "us"}
    monkeypatch.setattr(proxycheck, "check", lambda *a, **kw: dict(found))
    agent.check(two[1].id)
    now = view(agent, two[1])
    assert now["status"] == {"state": "stopped"} and now["shared"] is None


DAY = 86400


@pytest.fixture
def clock(monkeypatch):
    now = [history.time.time()]
    monkeypatch.setattr(history.time, "time", lambda: now[0])
    return now


def opened(store, p, ip=IP, **more):
    event, other = store.open_from(p, ip)
    if not other:
        store.mark(event, up=True, until=history.time.time() + 60, **more)
    return other


def test_the_first_one_on_an_ip_keeps_it_for_as_long_as_it_comes_back(store, two, clock):
    one, second = two
    let_share(store, second, one)
    for _ in range(45):
        assert opened(store, one) is None
        clock[0] += DAY / 2
        assert opened(store, second) is None
        clock[0] += DAY / 2
    assert set(store.shared({one.id: IP, second.id: IP})) == {second.id}


def test_who_comes_back_after_a_long_time_is_told_of_who_is_there_now(store, two, clock):
    one, second = two
    opened(store, one)
    clock[0] += 40 * DAY
    assert opened(store, second) is None
    clock[0] += DAY
    assert opened(store, one)["name"] == "two"
    let_share(store, one, second)
    assert opened(store, one) is None
    assert set(store.shared({one.id: IP, second.id: IP})) == {one.id}


def test_a_browser_that_stays_open_holds_its_ip(store, two, clock):
    event, _ = store.open_from(two[0], IP)
    clock[0] += 31 * DAY
    store.mark(event, up=True, until=clock[0])
    assert store.shared({two[1].id: IP})


def test_openings_before_a_profile_was_of_the_site_do_not_put_it_first(store, two, clock):
    late = store.add(Profile(name="late"))
    opened(store, late)
    clock[0] += DAY
    opened(store, two[0])
    late.site = "shop.example"
    store.update(late)
    assert set(store.shared({late.id: IP, two[0].id: IP})) == {late.id}


def test_sharing_was_allowed_with_one_profile_and_one_ip(store, two):
    one, second = two
    let_share(store, second, one)
    third = store.add(Profile(name="three", site="other.example"))
    for p in (one, third):
        opened(store, p)
        opened(store, p, OTHER_IP)
    assert store.shared({second.id: IP})[second.id]["kept"] is True
    assert store.shared({second.id: OTHER_IP})[second.id]["kept"] is False
    third.site = "shop.example"
    store.update(third)
    found = store.shared({second.id: IP})[second.id]
    assert found["name"] == "three" and found["kept"] is False


@pytest.mark.parametrize(
    "one, other, same",
    [
        ("ads.shop.example", "www.shop.example", True),
        ("shop.co.uk", "other.co.uk", False),
        ("a.shop.co.uk", "shop.co.uk", True),
        ("fb.co", "x.co", False),
        ("192.0.2.1", "10.0.2.1", False),
        ("192.0.2.1:8080", "192.0.2.1", True),
    ],
)
def test_hosts_of_one_domain_are_one_site(one, other, same):
    assert history.same_site(one, other) is same


def test_a_start_that_lost_its_process_leaves_the_ip_to_others(store, two, monkeypatch):
    class Gone:
        def __getattr__(self, name):
            if name == "pid":
                raise OSError("gone")
            return lambda *a: None

    def spawn(self, pid, cdp):
        store.open_from(two[0], IP)
        return Gone()

    monkeypatch.setattr(Runner, "_spawn", spawn)
    with pytest.raises(OSError):
        Runner(store).start(two[0].id)
    assert store.history(two[0].id) == [] and not store.shared({two[1].id: IP})


def test_the_end_of_a_start_leaves_the_next_one_alone(store, two, monkeypatch):
    def start(self, pid, *a):
        self._paths(pid)[0].unlink()  # the child is gone, and the person pressed Start again
        store.open_from(two[0], IP)
        return {"state": "failed", "error": "the start was cancelled"}

    monkeypatch.setattr(Runner, "_start", start)
    Runner(store).start(two[0].id)
    assert store.shared({two[1].id: IP})


def test_a_dead_start_is_cleared_before_the_next_can_begin(store, two, monkeypatch):
    lock = store.profile_dir(two[0].id) / "running.lock"
    lock.write_text(json.dumps({"pid": 0, "born": "long ago"}))
    held = []
    monkeypatch.setattr(history, "drop_unopened", lambda *_: held.append(lock.exists()))
    Runner(store).status(two[0].id)
    assert held == [True] and not lock.exists()


def test_every_line_of_a_start_without_a_browser_goes(store, two):
    for _ in range(12):
        store.open_from(two[0], IP)
    store.note(two[0].id, "changed", fields=["name"])
    store.drop_unopened(two[0].id)
    assert [e["kind"] for e in store.history(two[0].id)] == ["changed"]


def test_a_start_that_died_with_the_app_leaves_the_ip_to_others(store, two, clock):
    store.open_from(two[0], IP)
    assert store.shared({two[1].id: IP})  # it may still come up
    clock[0] += 2 * 3600
    assert not store.shared({two[1].id: IP})
    clock[0] -= 2 * 3600
    lock = store.profile_dir(two[0].id) / "running.lock"
    lock.write_text(json.dumps({"pid": 0, "born": "long ago"}))
    assert Runner(store).status(two[0].id)["state"] == "stopped"
    assert store.history(two[0].id) == []


def test_every_change_of_an_event_is_seen(store, two):
    seen = [store.last_events().get(two[0].id)]
    event, _ = store.open_from(two[0], IP)
    for said in ({}, {"up": True}, {"until": 1.0}):
        child.time.sleep(0.03)
        if said:
            store.mark(event, **said)
        seen.append(store.last_events()[two[0].id])
    assert len(set(seen)) == 4


def test_a_running_browser_says_now_and_then_that_it_is_there(store, two, monkeypatch):
    opening = child.Opening(store, two[0])
    opening.accept(exit_())
    opening.up()
    opening.beat()
    assert "until" not in store.history(two[0].id)[0]
    opening.told -= child.BEAT + 1
    opening.beat()
    assert store.history(two[0].id)[0]["until"]


def test_a_new_ip_of_a_running_browser_counts(agent, store, two, monkeypatch):
    from stealthmaven_desktop import proxycheck

    one, second = two
    opened(store, one, OTHER_IP)
    running = {"state": "running", "ip": IP, "started": 1.0}
    monkeypatch.setattr(agent.runner, "status", lambda pid: dict(running))
    found = {"ok": True, "ip": OTHER_IP, "country": "us", "city": "Austin"}
    monkeypatch.setattr(proxycheck, "check", lambda *a, **kw: dict(found))
    for _ in range(2):
        agent.check(second.id)
    [event] = store.history(second.id)
    assert (event["kind"], event["ip"]) == ("ip", OTHER_IP)
    assert view(agent, second)["shared"]["name"] == "one"
    third = store.add(Profile(name="three", site="shop.example"))
    store.delete(one.id)
    assert store.shared({third.id: OTHER_IP})[third.id]["name"] == "two"


def test_the_open_browser_holds_the_ip_it_is_on_and_no_longer_the_one_before(store, two, clock):
    one, second = two
    opening = child.Opening(store, one)
    opening.accept(exit_())
    opening.up()
    clock[0] += DAY
    store.moved_to(one, OTHER_IP)
    left = clock[0]
    clock[0] += 31 * DAY
    opening.closed()
    now, before = store.history(one.id)
    assert (now["ip"], now["until"]) == (OTHER_IP, clock[0])
    assert (before["ip"], before["until"]) == (IP, left)
    assert store.shared({second.id: OTHER_IP}) and not store.shared({second.id: IP})


def test_a_new_ip_counts_for_the_site_the_open_browser_is_on(store, two):
    one, second = two
    opened(store, one, IP)
    one.site = "other.example"
    store.update(one)
    store.moved_to(store.get(one.id), OTHER_IP)
    assert store.history(one.id)[0]["site"] == second.site
    assert store.shared({second.id: OTHER_IP})[second.id]["name"] == "one"


@pytest.mark.parametrize("site", ["other.example", ""])
def test_an_account_a_site_saw_counts_after_its_profile_went_to_another_site(
    store, two, clock, site
):
    one, second = two
    opened(store, one)
    one.site = site
    store.update(one)
    assert store.shared({second.id: IP})[second.id]["name"] == "one"
    clock[0] += 31 * DAY
    assert opened(store, one) is None  # not on that site any more
    assert not store.shared({second.id: IP})


def test_a_start_goes_to_the_site_it_was_checked_for(store, two, launched, monkeypatch):
    asked = []
    monkeypatch.setattr(child, "open_site", lambda context, site: asked.append(site))
    accept = child.Opening.accept

    def edited_meanwhile(self, found):
        p = store.get(two[0].id)
        p.site = "other.example"
        store.update(p)
        accept(self, found)

    monkeypatch.setattr(child.Opening, "accept", edited_meanwhile)
    child.run(store.root, two[0].id)
    assert asked == ["shop.example"] == [store.history(two[0].id)[0]["site"]]
    assert store.get(two[0].id).site == "other.example"


def test_a_start_is_checked_as_an_account_of_the_site_it_goes_to(store, two):
    store.open_from(two[0], IP)
    edited = store.get(two[1].id)
    edited.site = "other.example"
    store.update(edited)
    assert store.open_from(two[1], IP)[1]["name"] == "one"


def test_profiles_are_read_once_nobody_can_change_them(store, two, monkeypatch):
    read = store.list

    def locked():
        other = history.sqlite3.connect(store.db_path, timeout=0)
        with pytest.raises(history.sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN IMMEDIATE")
        other.close()
        return read()

    monkeypatch.setattr(store, "list", locked)
    assert store.open_from(two[0], IP)[1] is None


@pytest.mark.parametrize("fails", ["up", "hand_over"])
def test_a_browser_that_fails_later_is_closed_and_its_line_ended(
    store, two, launched, monkeypatch, fails
):
    closed = []
    import stealthmaven

    launch = stealthmaven.launch

    def watched(**options):
        browser = launch(**options)
        type(browser).__exit__ = lambda *_: closed.append(1) and None
        return browser

    def broken(*a, **kw):
        raise history.sqlite3.OperationalError("disk full")

    monkeypatch.setattr(stealthmaven, "launch", watched)
    monkeypatch.setattr(child.Opening if fails == "up" else child, fails, broken)
    with pytest.raises(history.sqlite3.OperationalError):
        child.main(["--root", str(store.root), "--profile", two[0].id])
    assert closed == [1]
    lines = store.history(two[0].id)
    assert lines == [] if fails == "up" else lines[0]["until"]


def test_older_events_come_page_by_page(agent, store, two, monkeypatch):
    monkeypatch.setattr(history, "PAGE", 3)
    monkeypatch.setattr(history.of, "__defaults__", (None, 3))
    ids = [store.note(two[0].id, "new-ip") for _ in range(5)][::-1]
    first = agent.history(two[0].id, {})
    assert [e["id"] for e in first["events"]] == ids[:3] and first["more"]
    rest = agent.history(two[0].id, {"before": str(ids[2])})
    assert [e["id"] for e in rest["events"]] == ids[3:] and not rest["more"]
    with pytest.raises(ApiError, match="before: expected"):
        agent.history(two[0].id, {"before": "x"})


def test_a_deleted_profile_leaves_no_name_behind(store, two):
    opened(store, two[0])
    assert opened(store, two[1])
    store.delete(two[0].id)
    assert store.history(two[1].id)[0]["other"] == ""


def test_a_step_of_the_schema_and_its_number_go_in_together(tmp_path, monkeypatch):
    from stealthmaven_desktop import store as module

    steps = list(module._SCHEMA)
    monkeypatch.setattr(module, "_SCHEMA", [steps[0]])
    p = Store(tmp_path).add(Profile(name="old"))
    monkeypatch.setattr(module, "_SCHEMA", [*steps[:2], "CREATE nonsense"])
    with pytest.raises(module.sqlite3.OperationalError):
        Store(tmp_path)
    conn = module.sqlite3.connect(tmp_path / "profiles.db")
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1 and "events" not in tables
    conn.close()
    monkeypatch.setattr(module, "_SCHEMA", steps)
    again = Store(tmp_path)
    assert again.get(p.id).name == "old" and again.history(p.id) == []


def test_a_close_leaves_a_copy_and_the_history_what_was_there(store, two, launched, monkeypatch):
    from stealthmaven import useragent

    folder = store.profile_dir(two[0].id)
    old = folder / "user-data"
    (old / "Cookies").write_text("x")
    old.rename(folder / "user-data.old")  # going back was cut short here
    monkeypatch.setattr(copies, "SPARE", 0)
    monkeypatch.setattr(useragent, "running_version", lambda context: "159.0.1.2")
    monkeypatch.setattr(child, "load_into", lambda *a: (3, []))
    states = []
    monkeypatch.setattr(child, "_write", lambda path, data: states.append(data["state"]))
    assert child.run(store.root, two[0].id) == 0
    assert (old / "Cookies").read_text() == "x"
    assert len(copies.listed(folder)) == 1 and states == ["running", "saving"]
    cookies, opened = store.history(two[0].id)
    assert (cookies["kind"], cookies["count"]) == ("cookies", 3)
    assert opened["browser"] == "159.0.1.2"
    store.set_copies("never")
    launched[0].append(exit_())
    child.run(store.root, two[0].id)
    assert len(copies.listed(folder)) == 1


def test_an_error_of_going_back_names_no_path(agent, two, monkeypatch):
    folder = agent.store.profile_dir(two[0].id)
    (folder / "user-data" / "Cookies").write_text("x")
    monkeypatch.setattr(copies, "SPARE", 0)
    name = copies.make(folder)

    def held(*_, **__):
        raise PermissionError(13, "Permission denied", str(folder))

    monkeypatch.setattr(copies, "go_back", held)
    with pytest.raises(ApiError) as said:
        agent.copies(two[0].id, {"copy": name})
    assert str(said.value) == "could not go back, nothing was changed: Permission denied"


def test_a_crash_leaves_no_copy_and_the_history_says_so(store, two, launched):
    preferences = store.profile_dir(two[0].id) / "user-data" / "Default" / "Preferences"
    preferences.parent.mkdir()
    preferences.write_text('{"profile": {"exit_type": "Crashed"}}')
    child.run(store.root, two[0].id)
    said = store.history(two[0].id)[0]
    assert (said["kind"], said["why"]) == ("no-copy", "the browser did not close in order")
    assert copies.listed(store.profile_dir(two[0].id)) == []


def test_an_ip_change_in_an_open_browser_keeps_its_version(store, two):
    store.open_from(two[0], IP, browser="158.0.1.2")
    [event] = store.history(two[0].id)
    store.mark(event["id"], up=True)
    store.moved_to(two[0], OTHER_IP)
    now = store.history(two[0].id)[0]
    assert (now["kind"], now["ip"], now["browser"]) == ("ip", OTHER_IP, "158.0.1.2")
