"""The app's window: a real browser on the real API, with a runner that opens nothing."""

import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta

import pytest

from stealthmaven_desktop import proxycheck
from stealthmaven_desktop.api import Agent, ApiError, ApiServer
from stealthmaven_desktop.keystore import (
    NODEMAVEN_LOGIN,
    NODEMAVEN_PASSWORD,
    MemoryBackend,
    Secrets,
)
from stealthmaven_desktop.store import Profile, Store

SECRET = "-".join(["not", "for", "the", "screen"])


# patchright reports no page errors by itself, and runs scripts where they do not show.
ERRORS = """() => { window.errors = [];
  addEventListener("error", (e) => window.errors.push(e.message));
  addEventListener("unhandledrejection", (e) => window.errors.push(String(e.reason))); }"""


class Runner:
    def __init__(self):
        self.states, self.answers, self.calls = {}, {}, []
        self.wait = 0

    def status(self, pid):
        return self.states.get(pid, {"state": "stopped"})

    def start(self, pid, cdp=False):
        self.calls.append(("start", pid))
        time.sleep(self.wait)
        state = self.answers.get(pid, {"state": "running", "exit_country": "us"})
        why = {} if state["state"] == "running" else {"state": "stopped", "reason": state["state"]}
        self.states[pid] = {**state, **why}
        return state

    def stop(self, pid):
        self.calls.append(("stop", pid))
        self.states.pop(pid, None)

    def fail(self, pid, reason, error):
        self.states[pid] = {"state": "stopped", "reason": reason, "error": error}

    def forget(self, pid):
        if self.status(pid)["state"] == "stopped":
            self.states.pop(pid, None)

    def export_cookies(self, pid):
        self.calls.append(("export", pid))
        return {"file": "/saved/cookies of a.json", "count": 1}

    @contextmanager
    def held(self, pid):
        yield


class App:
    def __init__(self, root):
        self.store, self.runner = Store(root), Runner()
        self.secrets = Secrets(MemoryBackend())
        self.agent = Agent(self.store, self.runner, self.secrets)
        self.server = ApiServer(self.agent, root).start()

    def login(self):
        self.secrets.set(NODEMAVEN_LOGIN, "u")
        self.secrets.set(NODEMAVEN_PASSWORD, "p")

    def add(self, name, **values):
        return self.store.add(Profile(name=name, **values))


@pytest.fixture(scope="module")
def browser():
    from patchright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        yield browser
        browser.close()


@pytest.fixture
def app(tmp_path):
    app = App(tmp_path)
    yield app
    app.server.close()


@pytest.fixture
def window(app, browser):
    opened = []

    def show(width=1280, height=800, **options):
        page = browser.new_page(viewport={"width": width, "height": height}, **options)
        page.set_default_timeout(20000)  # a busy computer: writing takes seconds there
        opened.append(page)
        page.goto(f"{app.server.url}/#token={app.server.token}")
        page.evaluate(ERRORS, isolated_context=False)
        page.wait_for_selector("h1")
        return page

    yield show
    for page in opened:
        errors = page.evaluate("window.errors", isolated_context=False)
        page.close()
        assert errors == []


@pytest.fixture
def answers(monkeypatch):
    """What the proxy check says, by profile name; a working proxy in the US otherwise."""
    said = {}
    good = {"ok": True, "ip": "192.0.2.7", "country": "us", "city": "Dallas", "ms": 400}
    monkeypatch.setattr(proxycheck, "check", lambda s, k, p, *a, **kw: dict(said.get(p.name, good)))
    return said


def row(page, name):
    return page.locator("tbody tr", has=page.get_by_role("button", name=name, exact=True))


def test_the_first_run_leads_from_the_login_to_an_open_profile(app, window):
    page = window()
    assert page.locator("h1").inner_text() == "Open your first profile"
    page.get_by_role("button", name="Save and create a profile").click()
    page.get_by_text("Enter both the username and the password").wait_for()
    page.get_by_label("Proxy Username").fill("u")
    page.get_by_label("Proxy Password").fill(SECRET)
    page.get_by_role("button", name="Save and create a profile").click()
    page.get_by_role("button", name="Create and open").click()
    page.get_by_text("Give it a name").wait_for()
    page.keyboard.type("Shop")  # the field with the error has the focus
    page.get_by_label("Country").select_option(label="Germany")
    page.get_by_role("button", name="Create and open").click()
    row(page, "Shop").get_by_text("Running").wait_for()
    assert app.secrets.get(NODEMAVEN_PASSWORD) == SECRET
    [made] = app.store.list()
    assert (made.name, made.country, app.runner.calls) == ("Shop", "de", [("start", made.id)])


def test_ready_is_said_only_after_a_check(app, window, answers):
    app.login()
    app.add("a", country="us")
    page = window()
    row(page, "a").get_by_text("Not checked yet").wait_for()
    assert page.locator(".chain .good").count() == 0
    page.get_by_role("button", name="Check 1").click()
    row(page, "a").get_by_text("Ready").wait_for()
    assert row(page, "a").locator(".chain .good").count() == 2
    assert "Dallas" in row(page, "a").inner_text()


def test_an_old_check_is_not_counted(app, window):
    app.login()
    p = app.add("a", country="us")
    app.server.agent._checks[p.id] = {"ok": True, "country": "us", "at": time.time() - 4000}
    page = window()
    row(page, "a").get_by_text("Not checked yet").wait_for()


def test_a_moved_profile_goes_back_or_stays_and_only_after_a_question(app, window, answers):
    app.login()
    p = app.add("a", country="us", pinned_country="us", last_used=1)
    answers["a"] = {"ok": True, "country": "pl", "ip": "192.0.2.9", "warning": "x"}
    page = window()
    page.get_by_role("button", name="Check 1").click()
    needs = page.get_by_label("Needs you")
    needs.get_by_text("Location moved from United States to Poland").wait_for()
    needs.get_by_role("button", name="Get an IP in United States").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Cancel").click()
    assert app.store.get(p.id).pinned_country == "us"
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.get_by_role("button", name="Keep Poland").click()
    dialog.get_by_role("button", name="Keep Poland").click()
    row(page, "a").get_by_text("Ready").wait_for()
    assert app.store.get(p.id).pinned_country == "pl"


def test_a_new_ip_closes_the_browser_first_and_is_checked(app, window, answers):
    app.login()
    p = app.add("a", country="us")
    app.runner.states[p.id] = {"state": "running", "exit_country": "us"}
    page = window()
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("button", name="Change IP").click()
    page.get_by_text("It will be closed first").wait_for()
    page.get_by_role("button", name="Close it and change").click()
    page.get_by_text("new IP in Dallas, United States").wait_for()
    assert app.runner.calls == [("stop", p.id)]


@pytest.mark.parametrize(
    "error, text, offer",
    [
        ("the proxy answered: HTTP/1.1 407 Auth", "The proxy refused the login", "Add the login"),
        ("the proxy answered: HTTP/1.1 402 Pay", "No traffic left on the proxy", "Check again"),
        ("timed out", "Proxy does not answer", "Check again"),
    ],
)
def test_the_offered_fix_is_one_that_can_help(app, window, answers, error, text, offer):
    app.login()
    app.add("a", country="us")
    answers["a"] = {"ok": False, "error": error}
    page = window()
    page.get_by_role("button", name="Check 1").click()
    row(page, "a").get_by_text(text).wait_for()
    row(page, "a").get_by_role("button", name=offer).wait_for()


def test_a_failed_start_says_why_and_can_be_repeated(app, window):
    app.login()
    p = app.add("a", country="us")
    app.runner.answers[p.id] = {"state": "failed", "error": "the browser file is gone"}
    page = window()
    row(page, "a").get_by_role("button", name="Start").click()
    row(page, "a").get_by_role("button", name="See why").click()
    page.get_by_text("the browser file is gone").first.wait_for()
    del app.runner.answers[p.id]
    page.get_by_role("button", name="Start again").click()
    row(page, "a").get_by_text("Running").wait_for()


def test_without_a_login_the_window_says_so_once(app, window):
    for n in range(5):
        app.add(f"p{n}", country="us")
    page = window()
    page.get_by_text("5 profiles cannot open").wait_for()
    assert page.locator(".needs li").count() == 1


def test_markup_in_names_and_errors_stays_text(app, window):
    app.login()
    name = "<img src=x onerror=document.title=1>"
    p = app.add(name, country="us", notes=name, tags=[name], folder=name)
    app.runner.states[p.id] = {"state": "stopped", "reason": "failed", "error": name}
    page = window()
    row(page, name).get_by_role("button", name=name, exact=True).click()
    page.get_by_text("The browser did not start").wait_for()
    assert page.locator("img").count() == 0 and page.title() == "NodeMaven browser"


def test_a_redraw_keeps_what_the_person_is_typing(app, window):
    app.login()
    a = app.add("alpha", country="us")
    app.add("beta", country="us")
    page = window()
    search = page.get_by_label("Search profiles")
    search.press_sequentially("alp")
    assert page.locator("tbody tr").count() == 1
    search.press("ArrowLeft")
    app.runner.states[a.id] = {"state": "running", "exit_country": "us"}
    row(page, "alpha").get_by_text("Running").wait_for()
    page.keyboard.type("x")
    assert search.input_value() == "alxp"
    page.get_by_role("button", name="Clear search").click()
    page.get_by_role("button", name="New profile").click()
    page.keyboard.type("half a na")
    app.runner.states.clear()
    page.wait_for_timeout(3500)  # longer than one round of polling
    page.keyboard.type("me")
    assert page.get_by_label("Name", exact=True).input_value() == "half a name"


def test_editing_shows_the_saved_values_and_puts_an_error_at_its_field(app, window):
    app.login()
    app.add("taken", country="us")
    p = app.add("b", country="de", tags=["x", "y"], notes="n", timezone="Europe/Berlin")
    page = window()
    row(page, "b").get_by_role("button", name="b", exact=True).click()
    page.get_by_role("button", name="Edit").click()
    assert page.get_by_label("Country").input_value() == "de"
    assert page.get_by_label("Tags").input_value() == "x, y"
    assert page.get_by_label("Time zone").input_value() == "Europe/Berlin"
    page.get_by_label("Name", exact=True).fill("taken")
    page.get_by_role("button", name="Save").click()
    page.locator("small.error", has_text="Another profile has this name").wait_for()
    page.get_by_label("Name", exact=True).fill("c")
    page.get_by_role("button", name="Save").click()
    row(page, "c").wait_for()
    assert app.store.get(p.id).tags == ["x", "y"]


def test_unreadable_cookies_leave_no_profile_behind(app, window):
    app.login()
    app.add("old", country="us")
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.get_by_label("Name", exact=True).fill("new")
    page.get_by_text("All settings").click()
    page.get_by_label("Cookies").fill("what is this")
    page.get_by_role("button", name="Only create").click()
    page.locator("#f-cookies[aria-invalid=true]").wait_for()
    assert [p.name for p in app.store.list()] == ["old"]
    page.get_by_label("Cookies").fill('[{"name": "a", "value": "b", "domain": "x.example"}]')
    page.get_by_role("button", name="Only create").click()
    row(page, "new").wait_for()
    assert app.runner.calls == []


def test_an_import_is_shown_first_without_passwords(app, window):
    app.login()
    app.add("old", country="us")
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.get_by_role("button", name="From a file").click()
    lines = [
        "name;country;proxy;folder",
        "one;de;;Shops",
        "old;us;;",
        f"two;;host.example:80:login:{SECRET};",
        f"three;;http://login:{SECRET}@host.example:80;",
        f"four;;host.example:80:login:{SECRET};",
        f"five;;host.example:80@login:{SECRET};",
    ]
    file = {"name": "p.csv", "mimeType": "text/csv", "buffer": "\n".join(lines).encode()}
    page.locator("#f-file").set_input_files(file)
    page.get_by_text("Same proxy as two").wait_for()
    text = page.locator("main").inner_text()
    assert SECRET not in text and "This name is taken" in text and len(app.store.list()) == 1
    page.get_by_role("button", name="Create 5 profiles").click()
    page.get_by_text("Created 4 of 5").wait_for()
    assert SECRET not in page.locator("body").inner_text()
    assert [p.name for p in app.store.list()] == ["four", "old", "one", "three", "two"]


def test_many_starts_leave_room_for_the_rest_of_the_window(app, window, answers):
    app.login()
    app.runner.wait = 2
    for n in range(9):
        app.add(f"p{n}", country="us")
    page = window()
    page.get_by_label("Select all").check()
    page.get_by_role("button", name="Start", exact=True).first.click()
    page.wait_for_timeout(500)
    began = time.monotonic()
    page.evaluate("fetch('/app.css').then((r) => r.text())")
    assert time.monotonic() - began < 1
    page.get_by_role("button", name="Running 9").wait_for(timeout=15000)


def test_five_hundred_profiles_are_shown_in_pages(app, window):
    app.login()
    for n in range(120):
        app.add(f"p{n:03}", country="us", folder="A" if n % 2 else "B")
    page = window()
    assert page.locator("tbody tr").count() == 50
    page.get_by_role("button", name="Next").click()
    page.get_by_text("51 to 100 of 120").wait_for()
    page.get_by_role("button", name="A 60").click()
    page.get_by_text("1 to 50 of 60").wait_for()
    page.get_by_label("Select this page").check()
    page.get_by_role("button", name="Start", exact=True).first.click()
    page.get_by_text("Select up to 10").wait_for()
    assert app.runner.calls == []


def test_deleting_and_moving_several(app, window):
    app.login()
    kept, gone = app.add("kept", country="us"), app.add("gone", country="us")
    page = window()
    page.get_by_label("Select kept").check()
    page.get_by_role("button", name="Move to group").click()
    page.get_by_label("Group", exact=True).fill("Shops")
    page.get_by_role("button", name="Move", exact=True).click()
    page.get_by_text("Moved 1").wait_for()
    page.get_by_label("Select gone").check()
    page.get_by_role("button", name="Delete").click()
    page.get_by_text("This cannot be undone").wait_for()
    assert len(app.store.list()) == 2
    page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    page.get_by_text("Deleted gone").wait_for()
    assert [p.id for p in app.store.list()] == [kept.id] and gone.id != kept.id
    assert app.store.get(kept.id).folder == "Shops"


# Relative luminance and contrast as WCAG 2 defines them.
CONTRAST = """() => {
  const rgb = (c) => { const x = document.createElement('canvas').getContext('2d');
    x.fillStyle = c; x.fillRect(0, 0, 1, 1); return [...x.getImageData(0, 0, 1, 1).data]; };
  const lum = (c) => { const [r, g, b] = c.map((v) => { v /= 255;
    return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; });
    return .2126 * r + .7152 * g + .0722 * b; };
  const low = [];
  for (const e of document.querySelectorAll('body *')) {
    const text = [...e.childNodes].some((n) => n.nodeType === 3 && n.data.trim());
    if (!text || !e.getClientRects().length || e.disabled || e.closest('svg')) continue;
    let b = e; while (b && rgb(getComputedStyle(b).backgroundColor)[3] < 255) b = b.parentElement;
    const [x, y] = [getComputedStyle(e).color, getComputedStyle(b || document.body).backgroundColor]
      .map((c) => lum(rgb(c).slice(0, 3)));
    const ratio = (Math.max(x, y) + .05) / (Math.min(x, y) + .05);
    if (ratio < 4.5) low.push([e.textContent.trim().slice(0, 30), +ratio.toFixed(2)]);
  }
  return low;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 900])
def test_every_screen_is_readable_and_fits(app, window, scheme, width):
    app.login()
    bad = app.add("a shop with quite a long name that has to wrap", country="us", tags=["x"])
    app.runner.states[bad.id] = {"state": "stopped", "reason": "failed", "error": "e" * 90}
    run = app.add("running", proxy_kind="none")
    app.runner.states[run.id] = {"state": "running"}
    app.add("waiting", country="gb")
    page = window(width=width, color_scheme=scheme)

    def fine(screen):
        assert page.evaluate(CONTRAST) == [], screen
        size = page.evaluate("[document.body.scrollWidth, innerWidth]")
        assert size[0] <= size[1], screen

    fine("list")
    row(page, "running").get_by_role("button", name="running", exact=True).click()
    fine("a running profile")
    page.keyboard.press("Escape")
    row(page, bad.name).get_by_role("button", name=bad.name, exact=True).click()
    page.get_by_role("button", name="More", exact=True).click()
    fine("a failed profile")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="New profile").click()
    page.get_by_text("All settings").click()
    page.get_by_role("button", name="Only create").click()
    fine("form")
    page.get_by_role("button", name="Settings", exact=True).click()
    fine("settings")


def test_a_new_profile_whose_ip_is_in_another_country_is_not_ready(app, window, answers):
    app.login()
    app.add("a", country="us")
    answers["a"] = {"ok": True, "country": "pl", "ip": "192.0.2.9"}
    page = window()
    page.get_by_role("button", name="Check 1").click()
    row(page, "a").get_by_text("The IP is in Poland, not in United States").wait_for()
    page.get_by_role("button", name="Ready 0").wait_for()


def test_a_refused_login_is_over_once_the_right_one_is_saved(app, window, answers):
    app.login()
    p = app.add("a", country="us")
    error = "the proxy answered: HTTP/1.1 407 Auth"
    app.runner.answers[p.id] = {"state": "failed", "error": error}
    page = window()
    row(page, "a").get_by_role("button", name="Start").click()
    row(page, "a").get_by_role("button", name="Add the login").click()
    page.get_by_label("Proxy Username").fill("u")
    page.get_by_label("Proxy Password").fill(SECRET)
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_role("button", name="All profiles 1").click()
    row(page, "a").get_by_role("button", name="Start").wait_for()


def test_a_start_that_waits_its_turn_can_be_cancelled(app, window):
    app.login()
    app.runner.wait = 3
    for n in range(6):
        app.add(f"p{n}", country="us")
    page = window()
    page.get_by_label("Select all").check()
    page.get_by_role("button", name="Start", exact=True).first.click()
    row(page, "p5").get_by_text("Waiting").wait_for()
    row(page, "p5").get_by_role("button", name="Cancel").click()
    row(page, "p5").get_by_role("button", name="Start").wait_for()
    page.get_by_role("button", name="Running 5").wait_for(timeout=15000)
    assert len(app.runner.calls) == 5


def test_an_import_that_ends_later_leaves_the_next_form_alone(app, window, monkeypatch):
    app.login()
    app.add("old", country="us")
    add = app.store.add
    monkeypatch.setattr(app.store, "add", lambda p: time.sleep(1) or add(p))
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.get_by_role("button", name="From a file").click()
    file = {"name": "p.csv", "mimeType": "text/csv", "buffer": b"name\none\ntwo"}
    page.locator("#f-file").set_input_files(file)
    page.get_by_role("button", name="Create 2 profiles").click()
    page.get_by_role("button", name="Back to profiles").first.click()
    page.get_by_role("button", name="New profile").click()
    page.keyboard.type("mine")
    page.get_by_text("Created 2 of 2").wait_for()
    assert page.get_by_label("Name", exact=True).input_value() == "mine"


def test_the_keyboard_is_not_lost_on_the_way(app, window):
    app.login()
    app.add("a", country="us")
    page = window()

    def focused(what):
        page.wait_for_function(
            "(w) => [document.activeElement.innerText, document.activeElement.id].includes(w)",
            arg=what,
        )

    row(page, "a").get_by_role("button", name="a", exact=True).press("Enter")
    page.get_by_role("button", name="More").press("Enter")
    page.get_by_role("button", name="Delete").press("Enter")
    focused("Cancel")
    page.keyboard.press("Enter")
    focused("More")
    assert len(app.store.list()) == 1
    page.get_by_role("button", name="Edit").press("Enter")
    focused("f-name")
    page.get_by_role("button", name="Cancel").press("Enter")
    focused("All profiles")


def test_a_new_profile_finds_an_exit_of_the_system_it_asks_for(app, window, monkeypatch):
    app.login()
    ask = threading.Event()

    def check(store, secrets, p, session="", fits=False):
        if session:
            ask.wait(10)
        system = "windows" if session else "linux"
        return {"ok": True, "country": "us", "city": "Dallas", "ip": "192.0.2.7", "os": system}

    monkeypatch.setattr(proxycheck, "check", check)
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.keyboard.type("a")
    page.get_by_label("Country").select_option("us")
    page.get_by_label("System at the exit").select_option("windows")
    page.get_by_role("button", name="Create and open").click()
    row(page, "a").get_by_text("Looking for a Windows IP").wait_for()
    row(page, "a").get_by_role("button", name="Cancel").wait_for()
    ask.set()
    row(page, "a").get_by_text("Running").wait_for()


def test_an_account_whose_exit_runs_another_system_waits_for_the_person(app, window, answers):
    app.login()
    p = app.add("a", country="us", pinned_country="us", last_used=1, exit_os="windows")
    answers["a"] = {"ok": True, "country": "us", "ip": "192.0.2.7", "os": "linux"}
    page = window()
    row(page, "a").get_by_role("button", name="Start").click()
    row(page, "a").get_by_text("The exit runs Android or Linux, not Windows").wait_for()
    assert app.runner.calls == []
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.get_by_label("Selected profile").get_by_role("button", name="Allow any system").click()
    page.get_by_role("dialog").get_by_role("button", name="Allow any system").click()
    row(page, "a").get_by_role("button", name="Start").wait_for()
    assert app.store.get(p.id).exit_os == "" and app.store.get(p.id).pinned_country == "us"


def test_an_unread_system_is_not_ready(app, window, answers):
    app.login()
    app.add("a", country="us", exit_os="windows")
    answers["a"] = {"ok": True, "country": "us", "ip": "192.0.2.7", "os": None}
    page = window()
    page.get_by_role("button", name="Check 1").click()
    row(page, "a").get_by_text("system could not be read").wait_for()
    page.get_by_role("button", name="Ready 0").wait_for()


def test_an_exit_that_moved_at_a_start_is_not_ready_by_an_older_check(app, window, answers):
    app.login()
    p = app.add("a", country="us", pinned_country="us", last_used=1)
    app.runner.answers[p.id] = {"state": "moved", "country": "pl", "error": "moved"}
    page = window()
    page.get_by_role("button", name="Check 1").click()
    page.get_by_role("button", name="Ready 1").wait_for()
    row(page, "a").get_by_role("button", name="Start").click()
    row(page, "a").get_by_text("Location moved from United States to Poland").wait_for()
    page.get_by_role("button", name="Ready 0").wait_for()


def test_many_searches_leave_the_window_working(app, window, monkeypatch):
    app.login()
    end = threading.Event()

    def check(store, secrets, p, other="", fits=False):
        if other:
            end.wait(20)
        return {"ok": not other, "country": "us", "ip": "192.0.2.7", "os": "linux", "error": ""}

    monkeypatch.setattr(proxycheck, "check", check)
    for n in range(6):
        app.add(f"p{n}", country="us", exit_os="windows")
    page = window()
    page.get_by_label("Select all").check()
    page.get_by_role("button", name="Start", exact=True).first.click()
    row(page, "p0").get_by_text("Looking for a Windows IP").wait_for()
    row(page, "p5").get_by_text("Waiting").wait_for()
    row(page, "p0").get_by_role("button", name="Cancel").click()
    row(page, "p4").get_by_text("Looking for a Windows IP").wait_for()
    row(page, "p5").get_by_text("Waiting").wait_for()
    end.set()
    page.get_by_role("button", name="Need you 6").wait_for()


def test_cookies_refused_and_a_profile_left_behind_are_both_told(app, window, monkeypatch):
    app.login()
    monkeypatch.setattr(Agent, "delete", lambda *a: (_ for _ in ()).throw(ApiError(409, "busy")))
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.get_by_label("Name").fill("shop")
    page.get_by_text("All settings").click()
    page.locator("textarea[id*=cookies]").fill("not cookies")
    page.get_by_role("button", name="Only create").click()
    page.get_by_text("shop was created without them").wait_for()
    assert [p.name for p in app.store.list()] == ["shop"]


def test_a_question_has_a_name(app, window):
    app.login()
    app.add("a", country="us", pinned_country="us", last_used=1)
    page = window()
    page.get_by_label("Select all").check()
    page.get_by_role("button", name="Delete").first.click()
    page.get_by_role("dialog", name="Delete a?").wait_for()


def test_two_accounts_of_a_site_on_one_ip_are_told_apart(app, window, answers):
    app.login()
    first = app.add("Shop A", site="shop.example", country="us")
    second = app.add("Shop B", site="shop.example", country="us")
    app.store.open_from(first, "192.0.2.7")
    page = window()
    page.get_by_role("button", name="Check 2").click()
    row(page, "Shop B").get_by_text("Same IP as Shop A").wait_for()
    row(page, "Shop A").get_by_text("Ready").wait_for()
    page.get_by_role("button", name="Need you 1").wait_for()

    answers["Shop B"] = {"ok": True, "ip": "192.0.2.8", "country": "us", "city": "Austin"}
    row(page, "Shop B").get_by_role("button", name="Give it its own IP").click()
    page.get_by_role("button", name="Change the IP", exact=True).click()
    row(page, "Shop B").get_by_text("Ready").wait_for()
    row(page, "Shop B").get_by_role("button", name="Shop B", exact=True).click()
    page.locator("#side").get_by_text("No other shop.example profile was opened").wait_for()
    page.locator(".past").get_by_text("Asked for a new IP").wait_for()
    assert [e["kind"] for e in app.store.history(second.id)] == ["new-ip"]


def test_a_shared_ip_can_be_allowed_and_a_proxy_with_one_ip_can_be_replaced(app, window, answers):
    url = "http://proxy.example:8080"
    first = app.add("A", site="shop.example", proxy_kind="custom", proxy_url=url)
    second = app.add("B", site="shop.example", proxy_kind="custom", proxy_url=url)
    app.store.open_from(first, "192.0.2.7")
    app.runner.states[second.id] = {
        "state": "stopped", "reason": "shared", "ip": "192.0.2.7", "error": "e",
    }  # fmt: skip
    page = window()
    row(page, "B").get_by_role("button", name="Give it another proxy").wait_for()
    row(page, "B").get_by_role("button", name="B", exact=True).click()
    page.locator("#side").get_by_role("button", name="Share this IP").click()
    page.get_by_text("a ban of one can reach the other").wait_for()
    page.locator("#dialog").get_by_role("button", name="Share this IP").click()
    page.locator(".past").get_by_text("Allowed to share an IP").wait_for()
    row(page, "B").get_by_role("button", name="Start").wait_for()
    assert app.store.get(second.id).shares == [f"{first.id} 192.0.2.7"]


def test_the_history_tells_what_happened_and_what_moved(app, window):
    p = app.add("P", country="us")
    for ip in ("192.0.2.7", "192.0.2.8"):
        event, _ = app.store.open_from(p, ip, country="us", city="Dallas")
        app.store.mark(event, up=True, until=time.time() + 180)
    for _ in range(4):
        app.store.note(p.id, "changed", fields=["country", "timezone"])
    app.store.open_from(p, "192.0.2.9")
    page = window()
    row(page, "P").get_by_role("button", name="P", exact=True).click()
    lines = page.locator(".past li")
    lines.first.get_by_text("Did not open").wait_for()
    assert "country, time zone" in lines.nth(1).inner_text() and lines.count() == 5
    page.get_by_role("button", name="Show 2 more").click()
    assert "192.0.2.8, another IP than before, 3 min" in lines.nth(5).inner_text()
    assert "Opened from Dallas, United States" in lines.nth(6).inner_text()
    assert "another" not in lines.nth(6).inner_text()


def test_a_site_is_saved_as_its_host_and_a_wrong_one_is_told_at_its_field(app, window):
    app.login()
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.get_by_label("Name").fill("shop")
    page.get_by_label("Site").fill("my shop")
    page.get_by_role("button", name="Only create").click()
    page.get_by_text("Write it as in the address bar").wait_for()
    page.get_by_label("Site").fill("https://www.shop.example/login")
    page.get_by_role("button", name="Only create").click()
    row(page, "shop").get_by_text("www.shop.example").wait_for()
    assert app.store.list()[0].site == "www.shop.example"


def test_the_history_follows_a_start_as_it_goes(app, window):
    p = app.add("P", country="us")
    page = window()
    row(page, "P").get_by_role("button", name="P", exact=True).click()
    page.get_by_text("Nothing yet. Every opening").wait_for()
    app.runner.states[p.id] = {"state": "starting"}
    event, _ = app.store.open_from(p, "192.0.2.7", country="us")
    line = page.locator(".past li")
    line.get_by_text("Opening").wait_for()
    app.store.mark(event, up=True)
    app.runner.states[p.id] = {
        "state": "running",
        "ip": "192.0.2.7",
        "exit_country": "us",
        "started": time.time(),
    }
    line.get_by_text("open now").wait_for()
    app.store.mark(event, until=time.time() + 300)
    app.runner.states[p.id] = {"state": "stopped"}
    line.get_by_text("5 min").wait_for()


def test_sharing_nobody_allowed_is_never_called_allowed(app, window):
    first = app.add("A", site="shop.example", country="us")
    second = app.add("B", site="shop.example", country="us")
    event, _ = app.store.open_from(first, "192.0.2.7")
    app.store.mark(event, up=True)
    app.agent._checks[second.id] = {
        "ok": True, "ip": "192.0.2.7", "country": "us", "at": time.time() - 7200,
    }  # fmt: skip
    page = window()
    row(page, "B").get_by_role("button", name="B", exact=True).click()
    side = page.locator("#side")
    side.get_by_text("At the last check it had the same IP as A").wait_for()
    app.runner.states[second.id] = {
        "state": "running", "ip": "192.0.2.7", "exit_country": "us", "started": time.time(),
    }  # fmt: skip
    side.get_by_text("Same IP as A. shop.example could connect the two").wait_for()
    assert "as you allowed" not in side.inner_text()


def test_older_history_is_fetched_when_asked_for(app, window):
    p = app.add("P", country="us")
    for _ in range(203):
        app.store.note(p.id, "new-ip")
    page = window()
    row(page, "P").get_by_role("button", name="P", exact=True).click()
    page.get_by_role("button", name="Show 195 more").click()
    page.get_by_role("button", name="Show older").click()
    page.wait_for_function("document.querySelectorAll('.past li').length === 203")
    assert page.get_by_role("button", name="Show older").count() == 0
    app.store.note(p.id, "new-ip")
    page.wait_for_function("document.querySelectorAll('.past li').length === 204")


def test_a_history_that_could_not_be_read_is_not_called_empty(app, window, monkeypatch):
    p = app.add("P", country="us")
    app.store.note(p.id, "new-ip")
    read = app.agent.history

    def broken(*a):
        raise ApiError(500, "disk trouble")

    monkeypatch.setattr(app.agent, "history", broken)
    page = window()
    row(page, "P").get_by_role("button", name="P", exact=True).click()
    page.get_by_text("The history could not be read: disk trouble").wait_for()
    assert page.get_by_text("Nothing yet").count() == 0
    monkeypatch.setattr(app.agent, "history", read)
    page.get_by_role("button", name="Try again").click()
    page.locator(".past").get_by_text("Asked for a new IP").wait_for()


def more(page, what):
    page.get_by_role("button", name="More", exact=True).click()
    page.locator(".menu").get_by_role("button", name=what, exact=True).click()


def several(page):
    page.get_by_role("button", name="New profile").click()
    page.get_by_role("button", name="Several").click()


def test_several_profiles_are_numbered_past_the_names_in_use(app, window):
    app.login()
    app.add("Shop 2")
    page = window()
    several(page)
    page.get_by_label("Name").press_sequentially("Shop")
    page.get_by_label("How many").press_sequentially("12")
    page.get_by_text("Numbers are added: Shop 1, Shop 3.").wait_for()
    page.get_by_label("Site").fill("shop.example")
    page.get_by_label("Country").select_option(label="Germany")
    page.get_by_role("button", name="Create 12 profiles").click()
    page.get_by_text("Created 12 of 12").wait_for()
    row(page, "Shop 13").wait_for()
    made = [p for p in app.store.list() if p.name != "Shop 2"]
    assert {p.name for p in made} == {f"Shop {n}" for n in (1, *range(3, 14))}
    assert {(p.site, p.country, p.proxy_kind) for p in made} == {
        ("shop.example", "de", "nodemaven")
    }
    assert app.runner.calls == []


@pytest.mark.parametrize("typed", ["", "0", "501", "2.5", "many"])
def test_several_needs_a_number(app, window, typed):
    app.login()
    page = window()
    several(page)
    page.get_by_label("Name").fill("Shop")
    page.get_by_label("How many").fill(typed)
    page.get_by_role("button", name="Create profiles").click()
    page.get_by_text("A number from 1 to 500").wait_for()
    assert app.store.list() == []


def test_several_with_their_own_proxies_stop_at_a_bad_one_and_go_on(app, window):
    app.login()
    page = window()
    several(page)
    page.get_by_label("Name").fill("Shop")
    page.get_by_label("How many").fill("3")
    assert page.get_by_label("Proxy", exact=True).locator("option").all_inner_texts() == [
        "NodeMaven",
        "My own proxy",
    ]
    page.get_by_label("Proxy", exact=True).select_option(label="My own proxy")
    box = page.get_by_label("Proxy addresses")
    create = page.get_by_role("button", name="Create 3 profiles")
    first, bad, last = f"a.example:1:u:{SECRET}", "nonsense", "c.example:3:u:p"
    box.fill(f"{first}\n{bad}")
    create.click()
    page.get_by_text("2 addresses for 3 profiles").wait_for()
    box.fill(f"{first}\n{last}\n{first}")
    create.click()
    page.get_by_text("Line 3 repeats line 1").wait_for()
    box.fill(f"{first}\n{bad}\n{last}")
    create.click()
    page.get_by_text("1 of 3 created. Shop 2: Write it as").wait_for()
    assert box.input_value() == f"{bad}\n{last}"
    box.fill(f"b.example:2:u:p\n{last}")
    page.get_by_role("button", name="Create 2 profiles").click()
    page.get_by_text("Created 2 of 2").wait_for()
    made = {p.name: p.proxy_url for p in app.store.list()}
    assert made == {
        "Shop 1": "http://u@a.example:1",
        "Shop 2": "http://u@b.example:2",
        "Shop 3": "http://u@c.example:3",
    }


def test_a_duplicate_takes_the_settings_and_not_the_account(app, window):
    app.login()
    proxy = {"proxy_kind": "custom", "proxy_url": "http://u@a.example:1"}
    app.add("a", site="shop.example", notes="its login", timezone="Europe/Berlin", **proxy)
    page = window()
    page.get_by_role("button", name="a", exact=True).click()
    more(page, "Duplicate")
    assert page.locator("h1").inner_text() == "New profile"
    assert page.get_by_label("Name").input_value() == "a, copy"
    assert page.get_by_label("Site").input_value() == "shop.example"
    assert page.get_by_label("Time zone").input_value() == "Europe/Berlin"
    assert page.get_by_label("Notes").input_value() == ""
    assert page.get_by_label("Proxy address").input_value() == ""


def test_a_ban_shows_what_changed_before_it(app, window):
    app.login()
    p = app.add("a", country="us", site="shop.example")
    app.add("b", country="us")
    store = app.store
    place = {"country": "us", "city": "Dallas", "up": True}
    at = time.time()
    events = [
        (9, store.note(p.id, "opened", "192.0.2.1", browser="158.0.1.2", **place)),
        (3, store.note(p.id, "opened", "192.0.2.1", browser="158.0.3.4", **place)),
        (2.5, store.note(p.id, "changed", fields=["notes", "timezone"])),
        (2, store.note(p.id, "opened", "192.0.2.2", **{**place, "up": False})),
        (1, store.note(p.id, "opened", "192.0.2.3", browser="159.0.1.2", up=True, country="de")),
    ]
    with store._db() as conn:
        for days, event in events:
            conn.execute("UPDATE events SET at = ? WHERE id = ?", (at - days * 86400, event))
    page = window()
    page.get_by_role("button", name="a", exact=True).click()
    more(page, "Mark as banned")
    assert page.get_by_label("Day of the ban").input_value() == date.today().isoformat()
    page.locator("#dialog").get_by_role("button", name="Mark as banned").click()
    row(page, "a").get_by_text("Banned, ").wait_for()
    part = page.locator("#side h3:has-text('before the ban') + ul li > span:first-child")
    part.first.wait_for()
    assert part.all_inner_texts() == [
        "Browser changed from version 158 to 159",
        "Location moved from United States to Germany",
        "Settings changed, time zone",
    ]
    assert store.get(p.id).banned == date.today().isoformat()
    assert row(page, "a").get_by_role("button", name="What changed").count() == 1
    page.get_by_role("button", name="Banned 1").click()
    assert page.locator("tbody tr").count() == 1
    more(page, "Remove the ban mark")
    page.get_by_text("Ban mark removed").wait_for()
    assert store.get(p.id).banned == ""


@pytest.mark.parametrize(
    "case, said",
    [
        ("left open", ["The app noticed no change."]),
        (
            "no ip",
            [
                "The app noticed no change.",
                "Not known for every opening: IP and place, browser version.",
            ],
        ),
        ("edited later", ["The profile was not opened then."]),
    ],
)
def test_the_ban_comparison_claims_only_what_is_known(app, window, case, said):
    app.login()
    p, store, at = app.add("a", country="us"), app.store, time.time()
    known = {} if case == "no ip" else {"country": "us", "city": "Dallas", "browser": "158.0.1.2"}
    ip = "" if case == "no ip" else "192.0.2.1"
    before = store.note(p.id, "opened", ip, up=True, **known)
    event = store.note(p.id, "opened", ip, up=True, until=at if case == "left open" else 0, **known)
    days = 2 if case == "no ip" else 12
    with store._db() as conn:
        conn.execute("UPDATE events SET at = ? WHERE id = ?", (at - days * 86400, event))
        conn.execute("UPDATE events SET at = ? WHERE id = ?", (at - 20 * 86400, before))
    page = window()
    page.get_by_role("button", name="a", exact=True).click()
    more(page, "Mark as banned")
    page.locator("#dialog").get_by_role("button", name="Mark as banned").click()
    row(page, "a").get_by_text("Banned, ").wait_for()
    if case == "edited later":
        store.note(p.id, "changed", fields=["proxy_url"])
        page = window()
        page.get_by_role("button", name="a", exact=True).click()
    page.get_by_text(said[0]).wait_for()
    for text in said:
        assert page.get_by_text(text).count() == 1
    assert page.get_by_text("Not known for every").count() == len(said) - 1
    assert page.locator("#side h3:has-text('before the ban') + ul").count() == 0


def test_a_banned_profile_is_not_started_with_the_others(app, window, answers):
    app.login()
    day = (date.today() - timedelta(3)).isoformat()
    app.add("a", country="us", banned=day)
    app.add("b", country="us")
    page = window()
    page.get_by_role("button", name="Check 1").click()
    page.get_by_role("button", name="Start 1 ready").wait_for()
    page.get_by_label("Select all").click()
    page.get_by_role("button", name="Start", exact=True).first.click()
    page.get_by_text("Starting 1 of 2").wait_for()
    row(page, "b").get_by_text("Running").wait_for()
    assert [name for _, name in app.runner.calls] == [app.store.list()[1].id]
    page.get_by_role("button", name="What changed").click()
    page.get_by_text("The profile was not opened then").wait_for()


def test_going_back_to_a_copy_from_the_window(app, window, monkeypatch):
    from stealthmaven_desktop import copies

    monkeypatch.setattr(copies, "SPARE", 0)
    app.login()
    p = app.add("a", country="us")
    page = window()
    page.get_by_role("button", name="a", exact=True).click()
    more(page, "Go back to a copy")
    page.get_by_text("a has no copies yet").wait_for()
    cookies = app.store.user_data(p.id) / "Cookies"
    cookies.write_text("old")
    copies.make(app.store.profile_dir(p.id))
    cookies.write_text("damaged")
    more(page, "Go back to a copy")
    page.get_by_label("Copies of a").locator("option").first.wait_for(state="attached")
    page.get_by_role("button", name="Go back", exact=True).click()
    page.get_by_text("a is back at that copy").wait_for()
    assert cookies.read_text() == "old"
    page.get_by_text("Went back to a copy").wait_for()


def test_when_copies_are_made_is_set_in_settings(app, window):
    app.login()
    app.add("a")
    page = window()
    page.get_by_role("button", name="Settings").click()
    when = page.get_by_label("Make a copy")
    when.wait_for()
    assert when.input_value() == "close"
    when.select_option(label="Never")
    page.get_by_text("Saved", exact=True).wait_for()
    assert app.store.settings()["copies"] == "never"


def test_of_two_quick_choices_the_last_one_stays(app, window):
    app.login()
    app.add("a")
    page = window()
    held = []

    def hold(route):  # the first choice is late on its way
        first = route.request.method == "POST" and not held
        held.append(route) if first else route.continue_()

    page.route("**/settings/copies", hold)
    page.get_by_role("button", name="Settings").click()
    when = page.get_by_label("Make a copy")
    when.select_option(label="Never")
    when.select_option(label="Once a day")
    deadline = time.monotonic() + 8
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    page.wait_for_timeout(300)  # a second request, if one was sent, gets there first
    held[0].continue_()
    page.get_by_text("Saved", exact=True).wait_for()
    page.wait_for_timeout(500)
    assert app.store.settings()["copies"] == when.input_value() == "day"


def test_a_profile_being_copied_has_nothing_to_press(app, window):
    app.login()
    p = app.add("a", country="us")
    app.runner.states[p.id] = {"state": "saving"}
    page = window()
    row(page, "a").get_by_text("Making a copy").wait_for()
    assert row(page, "a").get_by_role("button", name="Wait").is_disabled()


def connect(app, name, ip, **values):
    """A profile that was open on `ip`, whatever else was."""
    p = app.add(name, country="us", **values)
    event = app.store.note(p.id, "opened")
    with app.store._db() as conn:
        conn.execute("UPDATE events SET net = ? WHERE id = ?", (ip, event))
    app.store.mark(event, up=True, ip=ip, country="us", city="Dallas", site=p.site)
    return p


def lane(page, ip):
    return page.locator(".lane", has_text=ip)


def test_connections_show_who_goes_out_through_which_ip(app, window):
    app.login()
    connect(app, "alone", "192.0.2.1", site="shop.example")
    first = connect(app, "first", "192.0.2.2", site="shop.example")
    second = connect(app, "second", "192.0.2.2", site="ads.shop.example")
    for name, site in (("mail", "mail.example"), ("news", "news.example")):
        connect(app, name, "192.0.2.3", site=site)
    connect(app, "blank", "192.0.2.4")
    connect(app, "other", "192.0.2.4", site="shop.example")
    app.add("never", country="us")
    page = window()
    page.get_by_role("button", name="Connections").click()
    page.get_by_role("heading", name="Connections").wait_for()
    assert page.locator(".lane b").count() == 5
    assert "192.0.2.2" in page.locator(".lane").first.inner_text()  # what is wrong comes first
    bad = page.locator(".lane.bad")
    assert bad.count() == 1
    bad.get_by_text("2 accounts of shop.example on one IP. The site could connect").wait_for()
    assert "2 accounts, each of another site" in lane(page, "192.0.2.3").inner_text()
    assert "Add their sites" in lane(page, "192.0.2.4").inner_text()
    alone = lane(page, "192.0.2.1").inner_text()
    assert "Dallas" in alone and "United States" in alone and "accounts" not in alone
    page.locator(".lane", has_text="IP not known").get_by_role("button", name="never").wait_for()

    page.get_by_role("button", name="Problems 1").click()
    assert page.locator(".lane").count() == 1
    app.agent.keep_ip(second.id, {"ip": "192.0.2.2", "with": first.id})
    page.get_by_text("No problems found.").wait_for()
    page.get_by_role("button", name="All", exact=True).click()
    lane(page, "192.0.2.2").get_by_text("Accounts of shop.example, as you allowed").wait_for()
    assert page.locator(".lane.bad").count() == 0


def test_connections_keep_up_and_lead_to_the_profile(app, window, answers):
    app.login()
    app.add("a", country="us", folder="shops", site="shop.example")
    b = app.add("b", country="us", folder="mail")
    answers["a"] = {"ok": False, "error": "timed out"}
    page = window()
    page.get_by_role("button", name="shops").click()
    page.get_by_label("Search profiles").fill("a")
    page.get_by_role("button", name="Connections").click()
    page.get_by_role("button", name="Problems 0").wait_for()
    app.agent.check(app.store.list()[0].id)
    page.get_by_role("button", name="Problems 1").click()
    lost = page.locator(".lane.bad", has_text="IP not known")
    lost.get_by_text("Proxy does not answer").wait_for()
    page.get_by_role("button", name="All", exact=True).click()
    app.agent.check(b.id)
    up = {"state": "running", "exit_country": "us", "ip": "192.0.2.7", "started": time.time()}
    app.runner.answers[b.id] = up
    lane(page, "192.0.2.7").get_by_role("button", name="Start").click()
    lane(page, "192.0.2.7").get_by_role("button", name="Stop").wait_for()
    page.locator(".lane").get_by_role("button", name="b", exact=True).click()
    page.locator("#side h2", has_text="b").wait_for()
    row(page, "a").wait_for()
    row(page, "b").wait_for()  # neither the group nor the search hides it


def test_a_green_connection_was_checked_and_is_for_one_account_of_its_site(app, window):
    app.login()
    sites = {"seen": "shop.example", "old": "shop.example", "bare": "", "gone": "x.example"}
    for i, (name, site) in enumerate(sites.items()):
        banned = "2026-01-31" if name == "gone" else ""
        p = connect(app, name, f"192.0.2.{i}", site=site, banned=banned)
        if name != "old":
            found = {"ok": True, "ip": f"192.0.2.{i}", "country": "us", "city": "Dallas"}
            app.agent._checks[p.id] = {**found, "at": time.time()}
    app.add("never", country="us", site="shop.example")
    page = window()
    page.get_by_role("button", name="Connections").click()
    page.locator(".lane.good", has_text="seen").wait_for()
    assert page.locator(".lane.good").count() == 1
    assert page.locator(".lane.bad").count() == 0
    assert page.locator(".lane").count() == 5


def checked(app, name, ip, **values):
    """A profile that was checked a moment ago and never opened."""
    p = app.add(name, country="us", **values)
    found = {"ok": True, "ip": ip, "country": "us", "city": "Dallas", "at": time.time()}
    app.agent._checks[p.id] = found
    return p


def test_accounts_of_one_site_are_met_before_either_was_opened(app, window):
    app.login()
    for name, day in (("a", ""), ("b", ""), ("c", ""), ("d", "2026-01-31")):
        ip = "192.0.2.1" if name in "ab" else "192.0.2.2"
        checked(app, name, ip, site="shop.example", banned=day)
    two = [checked(app, name, "192.0.2.4", site="shop.example") for name in "gh"]
    two[1].shares = [f"{two[0].id} 192.0.2.4"]
    app.store.update(two[1])
    for name in "ef":
        checked(app, name, "192.0.2.3", site="shop.example", banned="2026-01-31")
    page = window()
    page.get_by_role("button", name="Connections").click()
    lane(page, "192.0.2.1").get_by_text("2 accounts of shop.example on one IP").wait_for()
    lane(page, "192.0.2.2").get_by_text("2 accounts of shop.example on one IP").wait_for()
    lane(page, "192.0.2.3").get_by_text("all marked as banned").wait_for()
    lane(page, "192.0.2.4").get_by_text("as you allowed").wait_for()
    assert page.locator(".lane.bad").count() == 2
    assert page.locator(".lane.good").count() == 0


def test_an_open_browser_is_green_only_as_its_last_check_says(app, window):
    app.login()
    p = app.add("a", country="us", site="shop.example")
    now = time.time()
    up = {"state": "running", "exit_country": "us", "ip": "192.0.2.7", "started": now - 60}
    app.runner.states[p.id] = up
    page = window()
    page.get_by_role("button", name="Connections").click()
    page.locator(".lane.good").wait_for()
    for check in (
        {"ok": False, "error": "timed out", "at": now},
        {"ok": True, "ip": "192.0.2.8", "country": "de", "warning": "x", "at": now},
    ):
        app.agent._checks[p.id] = check
        page.locator(".lane:not(.good)").wait_for()
        app.agent._checks.clear()
        page.locator(".lane.good").wait_for()
    app.runner.states[p.id] = {**up, "started": now - 3 * 3600}
    page.locator(".lane:not(.good)").wait_for()


def test_an_account_that_was_there_before_is_named(app, window):
    app.login()
    first = connect(app, "earlier", "192.0.2.1", site="shop.example")
    now = {"ok": True, "ip": "192.0.2.9", "country": "us", "city": "", "at": time.time()}
    app.agent._checks[first.id] = now  # it is elsewhere by now
    p = app.add("later", country="us", site="shop.example")
    up = {"state": "running", "exit_country": "us", "ip": "192.0.2.1", "started": time.time()}
    app.runner.states[p.id] = up  # its own state says nothing of it
    page = window()
    page.get_by_role("button", name="Connections").click()
    bad = page.locator(".lane.bad")
    bad.get_by_text("earlier, of the same site as later, was on this IP").wait_for()
    assert bad.count() == 1 and p.name in bad.inner_text()


def test_every_profile_without_a_known_ip_can_be_reached(app, window):
    app.login()
    for i in range(60):
        app.add(f"p{i:02}", country="us")
    app.agent._checks[app.store.list()[-1].id] = {"ok": False, "error": "x", "at": time.time()}
    page = window()
    page.get_by_role("button", name="Connections").click()
    page.locator(".lane.bad").get_by_role("button", name="p59").wait_for()  # the problem first
    page.get_by_role("button", name="All", exact=True).click()
    page.get_by_text("50 of 59 are shown").wait_for()
    assert page.locator(".lane.bad li").count() == 1
    page.get_by_role("button", name="Show 9 more").click()
    assert page.locator(".lane li").count() == 60


def test_a_profile_left_without_its_cookies_is_told_and_not_asked_about(app, window, monkeypatch):
    app.login()
    app.agent.cookies(app.add("one", country="us").id, {"text": TELLING})
    monkeypatch.setattr(Agent, "delete", lambda *a: (_ for _ in ()).throw(ApiError(409, "busy")))
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.get_by_label("Name", exact=True).fill("new")
    page.get_by_text("All settings").click()
    page.get_by_label("Cookies").fill(TELLING)
    page.get_by_role("button", name="Only create").click()
    page.locator("small.error", has_text="new was created without them").wait_for()
    assert page.get_by_role("dialog").count() == 0


def test_connections_of_many_profiles_open_on_the_problems(app, window):
    app.login()
    for i in range(120):
        connect(app, f"p{i}", f"192.0.2.{i % 119}", site="shop.example")
    page = window()
    page.get_by_role("button", name="Connections").click()
    page.locator(".lane.bad", has_text="192.0.2.0").wait_for()
    assert page.locator(".lane").count() == 1
    page.get_by_role("button", name="All", exact=True).click()
    assert page.locator(".lane").count() == 50
    page.get_by_role("button", name="Show 50 more").click()
    page.get_by_role("button", name="Show 19 more").click()
    assert page.locator(".lane").count() == 119


TELLING = "#HttpOnly_.shop.example\tTRUE\t/\tTRUE\t0\tsid\t0123456789abcdef\n"


def test_the_same_cookies_are_taken_only_after_a_yes(app, window, tmp_path):
    app.login()
    one, two = (app.add(n, country="us") for n in ("one", "two"))
    app.agent.cookies(one.id, {"text": TELLING})
    file = tmp_path / "c.txt"
    file.write_text(TELLING)
    page = window()
    row(page, "two").get_by_role("button", name="two", exact=True).click()

    def choose():
        page.get_by_role("button", name="More").click()
        with page.expect_file_chooser() as chooser:
            page.get_by_role("button", name="Import cookies").click()
        chooser.value.set_files(file)
        page.get_by_role("dialog", name="Import the same cookies?").wait_for()

    choose()
    page.get_by_text("one has the same cookies of shop.example").wait_for()
    page.get_by_role("button", name="Cancel").click()
    waiting = app.store.profile_dir(two.id) / "pending-cookies.json"
    assert not waiting.exists()
    choose()
    page.get_by_role("button", name="Import anyway").click()
    page.get_by_text("two: 1 cookies, in use at the next start").wait_for()
    assert waiting.exists()
    page.get_by_text("Given the same cookies as one").wait_for()


def test_a_new_profile_with_the_cookies_of_another_is_made_after_a_yes(app, window):
    app.login()
    app.agent.cookies(app.add("one", country="us", banned="2026-01-31").id, {"text": TELLING})
    page = window()
    page.get_by_role("button", name="New profile").click()
    page.get_by_label("Name", exact=True).fill("new")
    page.get_by_text("All settings").click()
    page.get_by_label("Cookies").fill(TELLING)
    page.get_by_role("button", name="Only create").click()
    page.get_by_text("one is marked as banned").wait_for()
    page.get_by_role("button", name="Cancel").last.click()
    page.locator("small.error", has_text="one has the same cookies of shop.example").wait_for()
    assert [p.name for p in app.store.list()] == ["one"]
    page.get_by_role("button", name="Only create").click()
    page.get_by_role("button", name="Import anyway").click()
    row(page, "new").wait_for()
    assert [p.name for p in app.store.list()] == ["new", "one"]
    assert app.runner.calls == []


def test_cookies_are_exported_from_an_open_browser_only(app, window):
    app.login()
    p = app.add("a", country="us")
    page = window()
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.get_by_role("button", name="More").click()
    assert page.get_by_role("button", name="Export cookies").is_disabled()
    app.runner.states[p.id] = {"state": "running", "exit_country": "us", "started": 1}
    page.locator("button:enabled", has_text="Export cookies").click()
    page.get_by_text("1 cookie saved: /saved/cookies of a.json.").wait_for()
    assert app.runner.calls == [("export", p.id)]


def fingerprint_row(page):
    return page.locator(".route li").filter(has_text="Fingerprint")


def looked(app, p, *clashes, place=True):
    found = [{"what": "hardware", "text": text} for text in clashes]
    event = app.store.note(p.id, "opened")
    app.store.mark(event, up=True, look={"at": time.time(), "clashes": found, "place": place})


def test_a_fingerprint_is_called_fine_only_after_it_was_looked_at(app, window):
    app.login()
    p = app.add("a", country="us")
    page = window()
    page.get_by_role("button", name="a", exact=True).click()
    fingerprint_row(page).get_by_text("Checked each time the browser opens").wait_for()
    assert fingerprint_row(page).get_attribute("class") == "unknown"
    looked(app, p)
    fingerprint_row(page).get_by_text("its time fits the IP").wait_for()
    assert fingerprint_row(page).get_attribute("class") == "good"
    assert "this computer's own" in fingerprint_row(page).inner_text()
    assert row(page, "a").locator(".chain .good").count() == 1
    looked(app, p, place=False)
    fingerprint_row(page).get_by_text("could not be compared").wait_for()
    looked(app, p, "The hardware is <b>not</b> the same")
    fingerprint_row(page).get_by_text("The hardware is <b>not</b> the same").wait_for()
    assert fingerprint_row(page).get_attribute("class") == "bad"
    row(page, "a").get_by_text("What its browser says does not agree").wait_for()
    assert page.get_by_role("button", name="Ready 0").count() == 1
    assert row(page, "a").locator(".chain .bad").count() == 1


def test_a_profile_without_a_proxy_shows_its_fingerprint_too(app, window):
    p = app.add("a", proxy_kind="none")
    looked(app, p, "The hardware is not the same")
    page = window()
    page.get_by_role("button", name="a", exact=True).click()
    fingerprint_row(page).get_by_text("The hardware is not the same").wait_for()
    row(page, "a").get_by_text("What its browser says does not agree").wait_for()


@pytest.mark.parametrize(
    "zone, fits",
    [("Asia/Tokyo", False), ("America/Chicago", True), ("America/Winnipeg", True)],
)
def test_a_time_zone_set_by_hand_is_compared_before_a_start(app, window, zone, fits):
    app.login()
    p = app.add("a", country="us", timezone=zone)
    found = {"ok": True, "country": "us", "timezone": "America/Chicago", "ip": "192.0.2.7"}
    app.server.agent._checks[p.id] = {**found, "at": time.time()}
    page = window()
    if fits:
        row(page, "a").get_by_text("Ready").wait_for()
        return
    row(page, "a").get_by_text("The time zone does not fit the IP").wait_for()
    assert page.get_by_role("button", name="Start 1 ready").count() == 0
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    assert "Asia/Tokyo, but the IP is in America/Chicago" in fingerprint_row(page).inner_text()
    page.locator("aside").get_by_role("button", name="Start", exact=True).click()
    row(page, "a").get_by_text("Running").wait_for()  # the person decides


def test_new_profiles_start_with_what_settings_say(app, window):
    app.login()
    app.add("a", country="de")
    page = window()
    page.get_by_role("button", name="Settings").click()
    panel = page.locator(".panel", has=page.get_by_role("heading", name="New profiles"))
    panel.get_by_label("Country").select_option("us")
    panel.get_by_label("Browser").select_option("chrome")
    panel.get_by_label("Settings shown").select_option(label="All settings")
    expect = {"country": "us", "engine": "chrome", "all": True}
    deadline = time.monotonic() + 8
    while app.store.settings()["new_profiles"] != expect and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert app.store.settings()["new_profiles"] == expect
    page = window()  # as after the app was closed
    page.get_by_role("button", name="New profile", exact=True).click()
    assert page.get_by_label("Country").input_value() == "us"
    assert page.get_by_label("Browser").is_visible()
    assert page.get_by_label("Browser").input_value() == "chrome"
    page.get_by_label("Name", exact=True).fill("b")
    page.get_by_role("button", name="Only create").click()
    row(page, "b").wait_for()
    made = next(p for p in app.store.list() if p.name == "b")
    assert (made.country, made.engine) == ("us", "chrome")
    # A copy of a profile and an old profile keep their own.
    row(page, "a").get_by_role("button", name="a", exact=True).click()
    page.locator("aside").get_by_role("button", name="Edit", exact=True).click()
    assert page.get_by_label("Country").input_value() == "de"
    page.get_by_role("button", name="Cancel").click()
    more(page, "Duplicate")
    assert page.get_by_label("Country").input_value() == "de"
    assert page.get_by_label("Browser").input_value() == "patchright"


def test_a_browser_that_is_not_here_is_not_what_a_new_profile_gets(app, window, monkeypatch):
    app.login()
    app.add("a")
    app.store.set_new_profiles({"engine": "camoufox", "all": True})
    here = {"patchright": True, "chrome": True, "camoufox": False}
    monkeypatch.setattr(app.server.agent, "engines", lambda: here)
    page = window()
    page.get_by_role("button", name="New profile", exact=True).click()
    assert page.get_by_label("Browser").input_value() == "patchright"


def test_a_default_that_is_not_saved_goes_back(app, window):
    app.login()
    app.add("a")
    page = window()
    page.route(
        "**/settings/new-profiles",
        lambda r: r.fulfill(status=500, json={"error": "the disk is full"}),
    )
    page.get_by_role("button", name="Settings").click()
    panel = page.locator(".panel", has=page.get_by_role("heading", name="New profiles"))
    panel.get_by_label("Country").select_option("us")
    panel.get_by_text("the disk is full").wait_for()
    assert panel.get_by_label("Country").input_value() == ""
