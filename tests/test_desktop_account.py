"""The NodeMaven dashboard: the key, the traffic left, cities, static IPs. No network."""

import json
import socket
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from stealthmaven_desktop import account, api, proxycheck
from stealthmaven_desktop.api import Agent, ApiError
from stealthmaven_desktop.child import launch_options
from stealthmaven_desktop.keystore import (
    NODEMAVEN_APIKEY,
    NODEMAVEN_LOGIN,
    NODEMAVEN_PASSWORD,
    MemoryBackend,
    Secrets,
)
from stealthmaven_desktop.runner import Runner
from stealthmaven_desktop.store import Profile, Store

KEY = "key-of-the-tests"
SECRET = "-".join(["not", "to", "be", "seen"])
ORDER = "5b8f0c3e-0000-4000-8000-000000000001"


def city(name, region, many=False, **more):
    code = name.lower().replace(" ", "_")
    of = {"code": region.lower().replace(" ", "_"), "name": region}
    row = {"code": code, "name": name, "region": of, "availability": "high" if many else "medium"}
    return {**row, **more}


class Dashboard:
    """Answers as the dashboard does. `rules` replaces the answer for a path."""

    def __init__(self):
        self.asked, self.rules = [], {}
        self.me = {
            "data": 3_200_000_000,
            "is_traffic_frozen": "No",
            "proxy_username": "shop",
            "proxy_password": SECRET,
            "email": "someone@example.com",
        }
        self.cities = [city("Chicago", "Illinois", many=True), city("Springfield", "Ohio")]
        self.orders = []
        self.ips = {}

    def add_order(self, order=ORDER, protocol="http", status="active", ip="192.0.2.7"):
        row = {"order_id": order, "status": status, "protocol": protocol, "country": "DE"}
        row.update(city_name="Berlin", provider_expiry_at="2027-01-31T00:00:00+00:00")
        self.orders.append(row)
        row = {"ip": ip, "port": 8000, "username": "user", "password": f"{SECRET}/@:"}
        self.ips[order] = {"one": row}

    def answer(self, path, query):
        if path in self.rules:
            return self.rules[path]
        if path == "/users/me":
            return 200, self.me
        if path == "/locations/cities/":
            start, size = int(query["offset"]), int(query["limit"])
            return 200, {"results": self.cities[start : start + size]}
        if path == "/isp/":
            page, size = int(query["page"]), int(query["page_size"])
            rows = self.orders[(page - 1) * size : page * size]
            return 200, {"success": True, "payload": {"orders": rows, "total": len(self.orders)}}
        ips = self.ips.get(path.removeprefix("/isp/"))
        return (200, {"payload": {"ips": ips}}) if ips is not None else (404, {})


@pytest.fixture
def dashboard(monkeypatch):
    said = Dashboard()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            said.asked.append((parts.path, query, self.headers.get("Authorization")))
            status, body = said.answer(parts.path, query)
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            if status == 302:
                self.send_header("Location", body)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    here = f"http://127.0.0.1:{server.server_address[1]}/"
    monkeypatch.setattr(account, "API", here)
    monkeypatch.setattr(account, "ISP", here + "isp/")
    monkeypatch.delenv("NODEMAVEN_APIKEY", raising=False)
    yield said
    server.shutdown()
    server.server_close()


@pytest.fixture
def agent(tmp_path, dashboard):
    secrets = Secrets(MemoryBackend())
    store = Store(tmp_path)
    return Agent(store, Runner(store, secrets), secrets)


@pytest.fixture
def keyed(agent):
    agent.secrets.set(NODEMAVEN_APIKEY, KEY)
    return agent


@contextmanager
def refused(status):
    with pytest.raises(ApiError) as caught:
        yield caught
    assert caught.value.status == status
    assert SECRET not in str(caught.value)


# The traffic left


def test_the_traffic_left_and_nothing_else_of_the_account(keyed, dashboard):
    said = keyed.account()
    assert said["left"] == 3_200_000_000
    assert said["key"] and said["same"] and not said["frozen"] and not said["error"]
    assert SECRET not in json.dumps(said) and "example.com" not in json.dumps(said)
    assert dashboard.asked == [("/users/me", {}, f"x-api-key {KEY}")]


def test_without_a_key_nothing_is_asked(agent, dashboard):
    assert agent.account() == {"key": False, "error": ""}
    assert dashboard.asked == []


def test_an_answer_is_used_for_a_minute(keyed, dashboard, monkeypatch):
    keyed.account()
    keyed.account()
    assert len(dashboard.asked) == 1
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 61)
    keyed.account()
    assert len(dashboard.asked) == 2


def test_the_key_of_another_login_is_told(keyed):
    keyed.secrets.set(NODEMAVEN_LOGIN, "another")
    keyed.secrets.set(NODEMAVEN_PASSWORD, "p")
    assert keyed.account()["same"] is False
    keyed.secrets.set(NODEMAVEN_LOGIN, "shop")
    assert keyed.account()["same"] is True


@pytest.mark.parametrize("said", ["Yes", True])
def test_frozen_traffic(keyed, dashboard, said):
    dashboard.me["is_traffic_frozen"] = said
    assert keyed.account()["frozen"] is True


def test_the_last_answer_stands_while_the_dashboard_is_away(keyed, dashboard, monkeypatch):
    first = keyed.account()
    dashboard.rules["/users/me"] = (503, {"detail": SECRET})
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 61)
    said = keyed.account()
    assert said["left"] == first["left"] and said["at"] == first["at"]
    assert "503" in said["error"] and SECRET not in said["error"]


def test_a_refused_key_shows_no_old_traffic(keyed, dashboard, monkeypatch):
    keyed.account()
    dashboard.rules["/users/me"] = (401, {})
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 61)
    said = keyed.account()
    assert "left" not in said and "refused the key" in said["error"]


@pytest.mark.parametrize(
    "answer",
    [
        (200, "<html>"),
        (200, []),
        (200, {"data": None}),
        (200, {"data": True}),
        (200, {"data": SECRET}),
        (500, SECRET),
    ],
)
def test_an_answer_of_another_shape_is_no_traffic(keyed, dashboard, answer):
    dashboard.rules["/users/me"] = answer
    said = keyed.account()
    assert "left" not in said and said["error"] and SECRET not in said["error"]


def test_the_key_does_not_follow_a_redirect(keyed, dashboard):
    dashboard.rules["/users/me"] = (302, "/elsewhere")
    assert keyed.account()["error"]
    assert [path for path, *_ in dashboard.asked] == ["/users/me"]


def test_no_connection(keyed, monkeypatch):
    monkeypatch.setattr(account, "API", "http://127.0.0.1:9/")
    assert "does not answer" in keyed.account()["error"]


# The key


def test_a_key_is_saved_once_the_dashboard_takes_it(agent, dashboard):
    assert agent.save_key({"key": f"  {KEY}\n"})["left"] == 3_200_000_000
    assert agent.secrets.get(NODEMAVEN_APIKEY) == KEY
    assert len(dashboard.asked) == 1


@pytest.mark.parametrize("answer,status", [((401, {}), 400), ((403, {}), 400), ((500, {}), 502)])
def test_a_key_that_does_not_work_is_not_saved(keyed, dashboard, answer, status):
    dashboard.rules["/users/me"] = answer
    with refused(status):
        keyed.save_key({"key": "another-key"})
    assert keyed.secrets.get(NODEMAVEN_APIKEY) == KEY


NOT_KEYS = ["two words", "line\nbreak-and-more", "k\u00e9y-of-the-tests", "short"]


@pytest.mark.parametrize("key", NOT_KEYS)
def test_what_cannot_be_a_key_is_not_sent(agent, dashboard, key):
    with refused(400):
        agent.save_key({"key": key})
    assert dashboard.asked == []


@pytest.mark.parametrize("body", [{}, {"key": 5}, {"key": None}])
def test_a_key_is_needed(agent, body):
    with refused(400):
        agent.save_key(body)


def test_an_empty_key_forgets_the_saved_one(keyed):
    keyed.account()
    assert keyed.save_key({"key": ""}) == {"key": False, "error": ""}
    assert keyed.secrets.get(NODEMAVEN_APIKEY) is None


def test_another_key_drops_what_the_old_one_said(keyed, dashboard):
    keyed.cities({"country": "us"})
    keyed.save_key({"key": "another-key"})
    keyed.cities({"country": "us"})
    assert dashboard.asked[-1][2] == "x-api-key another-key"


def test_a_late_answer_replaces_no_newer_one(keyed, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(api.time, "time", lambda: now[0])

    def late(key):  # the next one is asked and answered while this one is on its way
        now[0] += 5
        keyed._ask("me", lambda key: "new", 0)
        now[0] += 5
        return "old"

    assert keyed._ask("me", late, 0) == "old"
    assert keyed._answers[KEY, "me", ""] == (1005.0, "new")


def test_a_late_answer_does_not_come_back_after_its_key_is_forgotten(keyed):
    def late(key):
        keyed.save_key({"key": ""})
        return "old"

    keyed._ask("me", late, 0)
    assert keyed._answers == {}


def test_the_browsers_process_does_not_get_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv("NODEMAVEN_APIKEY", KEY)
    store = Store(tmp_path)
    made = store.add(Profile(name="a", proxy_kind="none"))
    assert KEY not in Runner(store, None)._env(made.id).values()


# Cities


def test_cities_by_name_with_their_regions(keyed, dashboard):
    dashboard.cities = [city("springfield", "Ohio"), city("Akron", "Ohio", many=True)]
    dashboard.cities += [city("Springfield", "Illinois")]
    found = keyed.cities({"country": "us"})["cities"]
    assert [(c["name"], c["region_name"], c["many"]) for c in found] == [
        ("Akron", "Ohio", True),
        ("Springfield", "Illinois", False),
        ("springfield", "Ohio", False),
    ]
    assert found[0]["city"] == "akron" and found[0]["region"] == "ohio"
    assert dashboard.asked[0][1]["country__code"] == "us"


def test_all_pages_of_cities(keyed, dashboard, monkeypatch):
    monkeypatch.setattr(account, "CITIES_PAGE", 2)
    dashboard.cities = [city(f"Town {n}", "Ohio") for n in range(5)]
    assert len(keyed.cities({"country": "us"})["cities"]) == 5


def test_a_server_that_repeats_a_page_forever_is_left(keyed, dashboard, monkeypatch):
    monkeypatch.setattr(account, "MOST_CITIES", 10)
    dashboard.rules["/locations/cities/"] = (200, {"results": [city("Akron", "Ohio")]})
    assert len(keyed.cities({"country": "us"})["cities"]) == 1
    assert len(dashboard.asked) == 10


def test_a_city_that_cannot_be_asked_for_is_left_out(keyed, dashboard):
    dashboard.cities += [{**city("Lost", "Ohio"), "region": None}, {"name": "No code"}]
    assert len(keyed.cities({"country": "us"})["cities"]) == 2


@pytest.mark.parametrize("query", [{}, {"country": "US"}, {"country": "us&limit=1"}])
def test_cities_need_a_country(keyed, dashboard, query):
    with refused(400):
        keyed.cities(query)
    assert dashboard.asked == []


def test_cities_without_a_key_or_an_answer(agent, dashboard):
    with refused(409):
        agent.cities({"country": "us"})
    agent.secrets.set(NODEMAVEN_APIKEY, KEY)
    dashboard.rules["/locations/cities/"] = (200, "<html>")
    with refused(502):
        agent.cities({"country": "us"})
    del dashboard.rules["/locations/cities/"]
    assert agent.cities({"country": "us"})["cities"]  # a failure is not remembered


# A profile's city

NYC = {"country": "us", "region": "new_york", "city": "new_york_city"}


def test_the_proxy_is_asked_for_the_city(keyed):
    keyed.secrets.set(NODEMAVEN_LOGIN, "shop")
    keyed.secrets.set(NODEMAVEN_PASSWORD, "p")
    made = keyed.create({"name": "a", **NYC})
    profile = keyed.store.get(made["id"])
    asked = proxycheck.upstream(keyed.store, keyed.secrets, profile)["username"]
    assert "country-us" in asked and "region-new_york-" in asked and "city-new_york_city" in asked
    options = launch_options(profile)
    assert {k: options[k] for k in NYC} == NYC


def test_another_proxy_is_not_asked_for_a_city(keyed):
    made = keyed.create({"name": "a", "proxy_kind": "none", **NYC})
    assert not NYC.keys() & launch_options(keyed.store.get(made["id"])).keys()


def test_a_city_as_people_write_it(keyed):
    made = keyed.create(
        {"name": "a", "country": "us", "region": "New York", "city": " New York City "}
    )
    assert (made["region"], made["city"]) == ("new_york", "new_york_city")


@pytest.mark.parametrize(
    "place,about",
    [
        ({"country": "us", "city": "chicago"}, "city: "),
        ({"region": "ohio"}, "region: "),
        ({"country": "us", "region": "new-york"}, "region: "),
        ({"country": "us", "region": "ohio", "city": "a-sid-b"}, "city: "),
    ],
)
def test_a_place_the_proxy_would_refuse_or_misread(keyed, place, about):
    with refused(400) as caught:
        keyed.create({"name": "a", **place})
    assert str(caught.value).startswith(about)


def test_another_city_is_another_exit(keyed):
    made = keyed.create({"name": "a", **NYC})
    profile = keyed.store.get(made["id"])
    profile.pinned_country = "us"
    keyed.store.update(profile)
    keyed._checks[made["id"]] = {"ok": True, "ip": "192.0.2.1", "country": "us", "at": time.time()}
    now = keyed.update(made["id"], {"region": "illinois", "city": "chicago"})
    assert now["check"] is None and now["pinned_country"] == ""
    fields = [e["fields"] for e in keyed.store.history(made["id"]) if e["kind"] == "changed"]
    assert fields == [["city", "region"]]


def test_the_ip_of_the_old_city_is_not_known_any_more(keyed):
    made = keyed.create({"name": "a", **NYC})
    event, _ = keyed.store.open_from(keyed.store.get(made["id"]), "192.0.2.1", country="us")
    keyed.store.mark(event, up=True)
    assert keyed.get(made["id"])["exit"]["ip"] == "192.0.2.1"
    assert keyed.update(made["id"], {"region": "", "city": ""})["exit"] is None


def test_a_new_country_drops_the_city(keyed):
    made = keyed.create({"name": "a", **NYC})
    now = keyed.update(made["id"], {"country": "de"})
    assert (now["country"], now["region"], now["city"]) == ("de", "", "")
    now = keyed.update(made["id"], {"country": "us", "region": "ohio", "city": "akron"})
    assert now["city"] == "akron"
    assert keyed.update(made["id"], {"country": "us", "notes": "x"})["city"] == "akron"


# Static IPs


def test_static_ips_without_their_passwords(keyed, dashboard):
    dashboard.add_order()
    [ip] = keyed.static_ips()["ips"]
    assert ip == {
        "order": ORDER,
        "id": "one",
        "ip": "192.0.2.7",
        "port": 8000,
        "country": "de",
        "city": "Berlin",
        "protocol": "http",
        "expires": "2027-01-31T00:00:00+00:00",
        "profiles": [],
    }


def test_only_orders_that_work_now(keyed, dashboard):
    dashboard.add_order("a", status="expired")
    dashboard.add_order("b", status="processing")
    dashboard.add_order("c", ip="192.0.2.8")
    assert [i["ip"] for i in keyed.static_ips()["ips"]] == ["192.0.2.8"]


def test_all_pages_of_orders(keyed, dashboard, monkeypatch):
    monkeypatch.setattr(account, "ORDERS_PAGE", 2)
    for n in range(5):
        dashboard.add_order(f"o{n}", ip=f"192.0.2.{n + 1}")
    assert [i["ip"] for i in keyed.static_ips()["ips"]] == [f"192.0.2.{n}" for n in range(1, 6)]


def test_an_account_without_static_ips(keyed, dashboard):
    assert keyed.static_ips() == {"ips": [], "unread": 0}
    dashboard.rules["/isp/"] = (400, {"description": "ISP Proxy Access Denied"})
    keyed._answers.clear()
    assert keyed.static_ips() == {"ips": [], "unread": 0}


def test_an_ip_that_cannot_be_read_is_left_out(keyed, dashboard):
    dashboard.add_order()
    good = dashboard.ips[ORDER]["one"]
    dashboard.ips[ORDER] |= {
        "two": {**good, "ip": "evil.example"},
        "three": {**good, "port": "none"},
        "six": {**good, "port": 0},
        "seven": {**good, "port": 65536},
        "four": {"ip": "192.0.2.9"},
        "five": None,
    }
    assert [i["id"] for i in keyed.static_ips()["ips"]] == ["one"]


def test_a_profile_on_a_static_ip(keyed, dashboard):
    dashboard.add_order()
    made = keyed.create({"name": "a", "static_ip": f"{ORDER}/one", "country": ""})
    assert made["proxy_kind"] == "custom" and made["proxy_url"] == "http://user@192.0.2.7:8000"
    assert keyed.static_ips()["ips"][0]["profiles"] == [made["id"]]
    proxy = proxycheck.upstream(keyed.store, keyed.secrets, keyed.store.get(made["id"]))
    assert proxy["password"] == f"{SECRET}/@:" and proxy["server"] == "http://192.0.2.7:8000"
    assert SECRET not in keyed.store.db_path.read_bytes().decode("latin-1")


def test_no_static_ip_but_the_accounts_own(keyed, dashboard):
    dashboard.add_order(protocol="socks")
    with refused(400) as caught:
        keyed.create({"name": "a", "static_ip": f"{ORDER}/one"})
    assert "SOCKS5" in str(caught.value)
    for unknown in ("", None, "quic"):
        dashboard.orders[0]["protocol"] = unknown
        keyed._answers.clear()
        assert keyed.static_ips()["ips"][0]["protocol"] == ""
        with refused(400) as caught:
            keyed.create({"name": "a", "static_ip": f"{ORDER}/one"})
        assert "does not say" in str(caught.value)
    for asked in ("", "x/y", f"{ORDER}/two", 5, None):
        with refused(400):
            keyed.create({"name": "a", "static_ip": asked})
    assert keyed.store.list() == []


def test_a_static_ip_that_was_swapped_meanwhile(keyed, dashboard):
    dashboard.add_order()
    keyed.static_ips()
    dashboard.ips[ORDER] = {}
    with refused(400) as caught:
        keyed.create({"name": "a", "static_ip": f"{ORDER}/one"})
    assert "not in the order any more" in str(caught.value)


def test_a_static_ip_is_for_new_profiles(keyed, dashboard):
    dashboard.add_order()
    made = keyed.create({"name": "a"})
    with refused(400):
        keyed.update(made["id"], {"static_ip": f"{ORDER}/one"})


def test_an_ipv6_address_is_bracketed(dashboard):
    dashboard.add_order(ip="2001:db8::7")
    assert account.static_url(KEY, ORDER, "one").endswith("@[2001:db8::7]:8000")


# What the dashboard or a script gets wrong


def test_half_an_answer_is_no_answer(monkeypatch, keyed):
    def serve(answer):
        listener = socket.create_server(("127.0.0.1", 0))
        monkeypatch.setattr(account, "API", f"http://127.0.0.1:{listener.getsockname()[1]}/")

        def once():
            with listener, listener.accept()[0] as asked:
                asked.recv(4096)
                asked.sendall(answer)

        Thread(target=once, daemon=True).start()

    for answer in (b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\n{", b"nonsense\r\n\r\n"):
        serve(answer)
        assert "does not answer" in keyed.account()["error"]


def test_what_is_known_is_said_without_asking(keyed, dashboard):
    assert keyed.account(ask=False) == {"key": True, "error": ""}
    assert dashboard.asked == []
    keyed.account()
    assert keyed.account(ask=False)["left"] == 3_200_000_000


def test_traffic_below_nothing_is_nothing(keyed, dashboard):
    dashboard.me["data"] = -5
    assert keyed.account()["left"] == 0


def test_the_same_city_in_other_words_changes_nothing(keyed):
    made = keyed.create({"name": "a", **NYC})
    profile = keyed.store.get(made["id"])
    profile.pinned_country = "us"
    keyed.store.update(profile)
    now = keyed.update(made["id"], {"region": "New York", "city": "New York City"})
    assert now["pinned_country"] == "us" and now["city"] == "new_york_city"
    assert [e for e in keyed.store.history(made["id"]) if e["kind"] == "changed"] == []


def test_a_new_region_drops_the_city(keyed):
    made = keyed.create({"name": "a", **NYC})
    now = keyed.update(made["id"], {"region": "Ohio"})
    assert (now["country"], now["region"], now["city"]) == ("us", "ohio", "")


def test_an_order_that_cannot_be_read_does_not_hide_the_others(keyed, dashboard):
    dashboard.add_order("a")
    dashboard.add_order("b", ip="192.0.2.8")
    dashboard.rules["/isp/a"] = (500, SECRET)
    found = keyed.static_ips()
    assert [i["ip"] for i in found["ips"]] == ["192.0.2.8"] and found["unread"] == 1
    dashboard.rules["/isp/b"] = (500, SECRET)
    keyed._answers.clear()
    with refused(502):
        keyed.static_ips()


@pytest.mark.parametrize("status", [400, 404])
def test_an_order_that_is_gone(keyed, dashboard, status):
    dashboard.add_order()
    keyed.static_ips()
    dashboard.rules[f"/isp/{ORDER}"] = (status, {})
    with refused(400) as caught:
        keyed.create({"name": "a", "static_ip": f"{ORDER}/one"})
    assert "not in the order any more" in str(caught.value)
    keyed._answers.clear()
    assert keyed.static_ips() == {"ips": [], "unread": 0}
