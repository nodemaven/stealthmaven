"""The window's NodeMaven account: traffic, cities, static IPs, the key."""

import time
from datetime import datetime, timedelta, timezone

import pytest
from test_desktop_window import CONTRAST, SECRET, app, browser, row, window  # noqa: F401

from stealthmaven_desktop import account
from stealthmaven_desktop.keystore import NODEMAVEN_APIKEY

KEY = "key-of-the-tests"


def place(city, region, many=False):
    code = {k: v.lower().replace(" ", "_") for k, v in (("city", city), ("region", region))}
    return {**code, "name": city, "region_name": region, "many": many}


def static(number, days=30, **more):
    until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    ip = {"order": "order", "id": f"id{number}", "ip": f"192.0.2.{number}", "port": 8000}
    ip |= {"country": "de", "city": "Berlin", "protocol": "http", "expires": until}
    return {**ip, **more}


@pytest.fixture
def said(monkeypatch):
    """What the dashboard says."""
    said = {
        "me": {"left": 3_200_000_000, "frozen": False, "login": "u"},
        "us": [place("Chicago", "Illinois", many=True), place("New York City", "New York")],
        "de": [place("Berlin", "Land Berlin")],
        "static": [],
        "unread": 0,
        "wait": 0,
    }

    def answer(what):
        time.sleep(said["wait"])
        if isinstance(said[what], Exception):
            raise said[what]
        return said[what]

    monkeypatch.delenv("NODEMAVEN_APIKEY", raising=False)
    monkeypatch.setattr(account, "me", lambda key: answer("me"))
    monkeypatch.setattr(account, "cities", lambda key, country: answer(country))
    ips = lambda key: {"ips": answer("static"), "unread": said["unread"]}  # noqa: E731
    monkeypatch.setattr(account, "static_ips", ips)
    url = f"http://user:{SECRET}@192.0.2.7:8000"
    monkeypatch.setattr(account, "static_url", lambda key, order, proxy_id: url)
    return said


@pytest.fixture
def keyed(app, said):  # noqa: F811
    app.login()
    app.secrets.set(NODEMAVEN_APIKEY, KEY)
    return app


def offered(page, city):
    """Wait until a city is there to choose. Asked again and again: the browser driver's own
    wait for an option may miss it when the machine is busy."""
    option = page.locator("option", has_text=city)
    deadline = time.monotonic() + 15
    while not option.count() and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert option.count() == 1


def new_profile(page, name="Shop"):
    page.get_by_role("button", name="New profile").first.click()
    page.get_by_label("Name", exact=True).fill(name)


def test_the_traffic_left_is_under_the_sections(keyed, window):  # noqa: F811
    keyed.add("a")
    page = window()
    page.locator("nav .traffic", has_text="3.2 GB left").wait_for()
    assert page.locator("nav .traffic .bad").count() == 0


@pytest.mark.parametrize(
    "me,text",
    [
        ({"left": 0}, "No traffic left"),
        ({"left": 90_000_000}, "90 MB left"),
        ({"login": "other"}, "of another login"),
        ({"frozen": True}, "frozen"),
    ],
)
def test_what_is_wrong_with_the_traffic(keyed, said, window, me, text):  # noqa: F811
    said["me"] |= me
    keyed.add("a")
    window().locator("nav .traffic", has_text=text).wait_for()


def test_nothing_of_the_account_without_a_key(app, said, window):  # noqa: F811
    app.login()
    app.add("a", country="us")
    page = window()
    row(page, "a").wait_for()
    assert page.locator(".traffic").count() == 0
    page.get_by_role("button", name="Proxies").click()
    page.get_by_role("button", name="Add the key").click()
    page.keyboard.type(KEY)
    page.get_by_role("button", name="Save the key").click()
    page.get_by_text("The key works and is saved").wait_for()
    page.locator("nav .traffic", has_text="3.2 GB left").wait_for()
    assert app.secrets.get(NODEMAVEN_APIKEY) == KEY
    assert page.get_by_label("Dashboard key").input_value() == ""
    page.get_by_role("button", name="Forget the key").click()
    page.get_by_text("The key is forgotten").wait_for()
    assert page.locator(".traffic").count() == 0
    assert app.secrets.get(NODEMAVEN_APIKEY) is None


def test_a_refused_key_is_told_and_stays_typed(app, said, window):  # noqa: F811
    app.login()
    app.add("a")
    said["me"] = account.KeyRefused("the NodeMaven dashboard refused the key")
    page = window()
    page.get_by_role("button", name="Settings").click()
    page.get_by_role("button", name="Save the key").click()
    page.get_by_text("Paste the key first").wait_for()
    page.get_by_label("Dashboard key").fill(KEY)
    page.get_by_role("button", name="Save the key").click()
    page.get_by_role("alert").get_by_text("refused the key").wait_for()
    assert page.get_by_label("Dashboard key").input_value() == KEY
    assert app.secrets.get(NODEMAVEN_APIKEY) is None


def test_a_profile_in_a_city(keyed, window):  # noqa: F811
    keyed.add("a")
    page = window()
    new_profile(page)
    assert page.get_by_label("City").count() == 0
    page.get_by_label("Country").select_option(label="United States")
    page.get_by_label("City").select_option(label="New York City, New York")
    page.get_by_role("button", name="Only create").click()
    row(page, "Shop").wait_for()
    made = next(p for p in keyed.store.list() if p.name == "Shop")
    assert made.place == {"country": "us", "region": "new_york", "city": "new_york_city"}
    page.locator("#side").get_by_text("New York City, New York").wait_for()


def test_another_country_forgets_the_city(keyed, window):  # noqa: F811
    p = keyed.add("a", country="us", region="new_york", city="new_york_city")
    page = window()
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.get_by_role("button", name="Edit").first.click()
    assert page.get_by_label("City").input_value() == "new_york/new_york_city"
    page.get_by_label("Country").select_option(label="Germany")
    offered(page, "Berlin, Land Berlin")
    assert page.get_by_label("City").input_value() == ""
    page.get_by_role("button", name="Save").first.click()
    row(page, "a").wait_for()
    assert keyed.store.get(p.id).place == {"country": "de"}


def test_the_form_can_be_filled_in_while_the_cities_load(keyed, said, window):  # noqa: F811
    said["wait"] = 1
    keyed.add("a")
    page = window()
    new_profile(page, "")
    page.get_by_label("Country").select_option(label="United States")
    page.get_by_text("Loading the cities").wait_for()
    page.get_by_label("Name", exact=True).focus()
    page.keyboard.type("Sh")
    offered(page, "Chicago, Illinois")
    page.keyboard.type("op")  # the focus is still in the name
    assert page.get_by_label("Name", exact=True).input_value() == "Shop"


def test_a_saved_city_stays_when_the_list_does_not_have_it(keyed, said, window):  # noqa: F811
    said["us"] = account.Unreachable(503)
    p = keyed.add("a", country="us", region="ohio", city="old_town")
    page = window()
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.get_by_role("button", name="Edit").first.click()
    page.get_by_text("answered with an error (503)").wait_for()
    page.get_by_text("All settings").click()
    page.get_by_label("Notes").fill("x")
    page.get_by_role("button", name="Save").first.click()
    row(page, "a").wait_for()
    assert keyed.store.get(p.id).city == "old_town" and keyed.store.get(p.id).notes == "x"


def test_no_ip_in_the_city_leads_to_the_form(keyed, window):  # noqa: F811
    p = keyed.add("a", country="us", region="new_york", city="new_york_city")
    error = "could not reach the proxy: the proxy answered: HTTP/1.1 406 Not Acceptable"
    keyed.agent._checks[p.id] = {"ok": False, "error": error, "at": time.time()}
    page = window()
    row(page, "a").get_by_text("No IP in New York City now").wait_for()
    row(page, "a").get_by_role("button", name="Edit profile").click()
    assert page.get_by_label("City").input_value() == "new_york/new_york_city"


def test_an_ip_in_another_city_is_told_and_not_a_problem(keyed, window):  # noqa: F811
    p = keyed.add("a", country="us", region="new_york", city="new_york_city", pinned_country="us")
    good = {"ok": True, "ip": "192.0.2.1", "country": "us", "city": "Yonkers"}
    keyed.agent._checks[p.id] = {**good, "at": time.time()}
    page = window()
    row(page, "a").get_by_text("Ready").wait_for()
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.get_by_text("You asked for New York City").wait_for()


def test_one_city_written_in_two_ways_is_one(keyed, window):  # noqa: F811
    p = keyed.add("a", country="br", region="sao_paulo", city="sao_paulo", pinned_country="br")
    good = {"ok": True, "ip": "192.0.2.1", "country": "br", "city": "S\u00e3o Paulo"}
    keyed.agent._checks[p.id] = {**good, "at": time.time()}
    page = window()
    row(page, "a").get_by_text("Ready").wait_for()
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.locator("#side").get_by_text("S\u00e3o Paulo, Brazil").first.wait_for()
    assert page.get_by_text("You asked for").count() == 0


@pytest.mark.parametrize("ip, port", [("2001:db8::7", 8000), ("192.0.2.7", 80)])
def test_a_profile_on_a_static_ip_is_in_one_list_only(keyed, said, window, ip, port):  # noqa: F811
    said["static"] = [{**static(7), "ip": ip, "port": port}, static(8, protocol="")]
    host = f"[{ip}]" if ":" in ip else ip
    keyed.add("a", proxy_kind="custom", proxy_url=f"http://user@{host}:{port}")
    page = window()
    page.get_by_role("button", name="Proxies").click()
    page.locator("tr", has_text=ip).get_by_role("button", name="a", exact=True).wait_for()
    page.get_by_text("None. To use one").wait_for()
    other = page.locator("tr", has_text="192.0.2.8")
    assert other.get_by_role("button").count() == 0
    assert other.get_by_text("Not known to be an HTTP proxy").count() == 1


def test_static_ips_and_a_profile_on_one(keyed, said, window):  # noqa: F811
    said["static"] = [static(7), static(8, days=1), static(9, protocol="socks5")]
    page = window()
    page.get_by_role("button", name="Proxies").click()
    of = lambda ip: page.locator("tr", has_text=ip)  # noqa: E731
    of("192.0.2.7").get_by_text("Berlin, Germany").wait_for()
    assert of("192.0.2.7").locator(".bad").count() == 0
    assert of("192.0.2.8").locator(".bad").count() == 1
    assert of("192.0.2.9").get_by_role("button").count() == 0
    page.get_by_role("button", name="New profile on 192.0.2.7").click()
    page.keyboard.type("Fixed")
    page.get_by_role("button", name="Only create").click()
    row(page, "Fixed").wait_for()
    [made] = keyed.store.list()
    assert made.proxy_url == "http://user@192.0.2.7:8000"
    assert keyed.secrets.get(keyed.secrets.proxy_key(made.id)) == SECRET
    page.get_by_role("button", name="Proxies").click()
    of("192.0.2.7").get_by_role("button", name="Fixed", exact=True).wait_for()
    page.get_by_text("None. To use one").wait_for()  # it is not among the own ones too


def test_own_proxies_with_their_profiles(keyed, window):  # noqa: F811
    for name in "ab":
        keyed.add(name, proxy_kind="custom", proxy_url="http://user@proxy.example:8000")
    page = window()
    page.get_by_role("button", name="Proxies").click()
    own = page.locator("tr", has_text="proxy.example:8000")
    own.get_by_text("Not checked yet").wait_for()
    assert own.get_by_role("button").all_inner_texts() == ["a", "b"]
    own.get_by_role("button", name="a", exact=True).click()
    page.locator("#side h2", has_text="a").wait_for()


def test_static_ips_that_cannot_be_read(keyed, said, window):  # noqa: F811
    said["static"] = account.Unreachable()
    keyed.add("a")
    page = window()
    page.get_by_role("button", name="Proxies").click()
    page.get_by_text("the NodeMaven dashboard does not answer").wait_for()


@pytest.mark.parametrize("width,scheme", [(1280, "light"), (900, "dark")])
def test_the_new_screens_are_readable_and_fit(keyed, said, window, width, scheme):  # noqa: F811
    said["static"] = [static(7, city="A town with a long name")]
    keyed.add("a" * 90, proxy_kind="custom", proxy_url=f"http://user@{'long.' * 20}example:8000")
    said["me"]["left"] = 1
    page = window(width, color_scheme=scheme)
    for view in ("Proxies", "Settings"):
        page.get_by_role("button", name=view).click()
        page.locator("h1", has_text=view).wait_for()
        if view == "Proxies":
            page.get_by_text("A town with a long name").wait_for()
        assert page.evaluate("document.body.scrollWidth <= innerWidth"), view
        assert page.evaluate(CONTRAST) == [], view


def test_an_empty_field_does_not_forget_the_key(keyed, window):  # noqa: F811
    keyed.add("a")
    page = window()
    page.locator("nav .traffic", has_text="3.2 GB left").wait_for()
    page.get_by_role("button", name="Settings").click()
    page.get_by_role("button", name="Save the key").click()
    page.get_by_text("Paste the key first").wait_for()
    assert keyed.secrets.get(NODEMAVEN_APIKEY) == KEY


def test_forgetting_the_key_with_another_in_the_environment(keyed, monkeypatch, window):  # noqa: F811
    monkeypatch.setenv("NODEMAVEN_APIKEY", "key-from-outside")
    keyed.add("a")
    page = window()
    page.get_by_role("button", name="Settings").click()
    page.get_by_role("button", name="Forget the key").click()
    page.get_by_text("NODEMAVEN_APIKEY on this computer still has a key").wait_for()


def test_a_late_answer_does_not_bring_a_forgotten_key_back(keyed, said, window):  # noqa: F811
    keyed.add("a")
    page = window()
    page.locator("nav .traffic", has_text="3.2 GB left").wait_for()
    keyed.agent._answers.clear()
    said["wait"] = 2
    with page.expect_response(lambda r: r.url.endswith("/api/v1/account")):
        page.get_by_role("button", name="Proxies").click()
        page.get_by_role("button", name="Settings").click()
        page.get_by_role("button", name="Forget the key").click()
        page.get_by_text("The key is forgotten").wait_for()
    page.wait_for_timeout(300)
    assert page.locator(".traffic").count() == 0
    assert page.get_by_role("button", name="Forget the key").count() == 0


def test_a_saved_key_is_known_before_the_dashboard_answers(keyed, said, window):  # noqa: F811
    said["wait"] = 3
    keyed.add("a")
    page = window()
    page.get_by_role("button", name="Proxies").click()
    page.locator("nav .traffic", has_text="Asking NodeMaven").wait_for()
    assert page.get_by_role("button", name="Add the key").count() == 0
    page.get_by_role("button", name="Settings").click()
    page.get_by_text("A key is saved").wait_for()


def test_going_through_the_countries_does_not_hold_the_window_up(keyed, said, window):  # noqa: F811
    keyed.add("a")
    page = window()
    page.locator("nav .traffic", has_text="3.2 GB left").wait_for()
    asked = []
    page.on("request", lambda r: "/cities" in r.url and asked.append(r.url))
    said["wait"] = 2
    new_profile(page)
    page.get_by_label("Country").focus()
    for _ in range(12):
        page.keyboard.press("ArrowDown")
    page.wait_for_timeout(400)
    assert len(asked) <= 1
    page.get_by_role("button", name="Only create").click()
    row(page, "Shop").wait_for(timeout=1500)


def test_a_region_alone_is_seen_and_can_be_taken_off(keyed, window):  # noqa: F811
    p = keyed.add("a", country="us", region="new_york")
    page = window()
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.locator("#side").get_by_text("Any city in New York").wait_for()
    page.get_by_role("button", name="Edit").first.click()
    offered(page, "Chicago, Illinois")
    assert page.get_by_label("City").input_value() == "new_york/"
    page.get_by_label("City").select_option(label="Any city")
    page.get_by_role("button", name="Save").first.click()
    row(page, "a").wait_for()
    assert keyed.store.get(p.id).place == {"country": "us"}


def test_orders_that_could_not_be_read_are_told(keyed, said, window):  # noqa: F811
    said["unread"] = 1
    said["static"] = [static(7)]
    keyed.add("a")
    page = window()
    page.get_by_role("button", name="Proxies").click()
    page.get_by_text("1 order could not be read").wait_for()
    page.locator("tr", has_text="192.0.2.7").wait_for()


def test_places_in_a_file_of_profiles(keyed, window):  # noqa: F811
    page = window()
    rows = [
        "name,country,region,city,proxy",
        "a,us,Ohio,,",
        "b,us,New York,New York City,",
        "c,,Ohio,,",
        "d,us,,Akron,",
        "e,,Ohio,,http://proxy.example:1",
    ]
    read = page.evaluate(
        """async (text) => (await import("./lib.js")).readProfiles(text, [])""", "\n".join(rows)
    )
    assert [r["skip"] for r in read] == [False, False, True, True, False]
    assert read[0]["body"]["region"] == "Ohio" and read[1]["body"]["city"] == "New York City"
    assert "needs its country" in read[2]["notes"][0] and "region" in read[3]["notes"][0]
    assert "left out" in read[4]["notes"][0] and "region" not in read[4]["body"]
    page.get_by_role("button", name="New profile").first.click()
    page.get_by_role("button", name="From a file").click()
    data = "\n".join(rows).encode()
    page.locator("#f-file").set_input_files(
        {"name": "a.csv", "mimeType": "text/csv", "buffer": data}
    )
    page.get_by_text("Ohio, United States", exact=True).wait_for()
    page.get_by_text("New York City, New York, United States", exact=True).wait_for()
