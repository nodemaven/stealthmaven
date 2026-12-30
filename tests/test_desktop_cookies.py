import json
import sys
from datetime import date
from types import SimpleNamespace

import pytest

from stealthmaven_desktop import cookies

EDITOR = """[
 {"domain": ".example.com", "expirationDate": 1893456000, "hostOnly": false, "httpOnly": true,
  "name": "sid", "path": "/", "sameSite": "no_restriction", "secure": false, "session": false,
  "value": "abc"},
 {"domain": "example.com", "name": "pref", "value": "1", "session": true, "sameSite": "lax"}
]"""

NETSCAPE = (
    "# Netscape HTTP Cookie File\n"
    ".example.com\tTRUE\t/\tTRUE\t1893456000\tsid\tabc\n"
    "#HttpOnly_example.com\tFALSE\t/app\tFALSE\t0\ttok\txyz\n"
)


def test_cookie_editor_json_maps_to_playwright_fields():
    sid, pref = cookies.parse(EDITOR)
    assert sid == {
        "name": "sid",
        "value": "abc",
        "domain": ".example.com",
        "path": "/",
        "expires": 1893456000.0,
        "httpOnly": True,
        "secure": True,  # SameSite=None needs Secure
        "sameSite": "None",
    }
    assert pref["expires"] == -1 and pref["sameSite"] == "Lax"


def test_netscape_lines_including_httponly_prefix():
    sid, tok = cookies.parse(NETSCAPE)
    assert sid["secure"] and sid["expires"] == 1893456000.0 and not sid["httpOnly"]
    assert tok["httpOnly"] and tok["path"] == "/app" and tok["expires"] == -1


@pytest.mark.parametrize(
    "text, message",
    [
        ('[{"name": "a", "value": "b"}]', "no domain"),
        ("[", "does not parse"),
        ("a\tb\tc\n", "7 tab-separated"),
        ("# only a comment\n", "no cookies"),
    ],
)
def test_bad_files_name_the_problem(text, message):
    with pytest.raises(ValueError, match=message):
        cookies.parse(text)


def test_queue_merges_by_name_domain_path_and_take_empties_it(tmp_path):
    first = cookies.parse(EDITOR)
    assert cookies.queue(tmp_path, first) == 2
    newer = [dict(first[0], value="new")]
    assert cookies.queue(tmp_path, newer) == 2
    taken = []
    context = SimpleNamespace(add_cookies=taken.extend)
    assert cookies.load_into(context, tmp_path) == (2, [])
    assert {c["value"] for c in taken} == {"new", "1"}
    assert cookies.load_into(context, tmp_path) == (0, [])


LONG = "0123456789abcdef"


def cookie(name="sid", value=LONG, domain=".shop.example", **more):
    base = {"name": name, "value": value, "domain": domain, "path": "/", "expires": -1}
    return {**base, "httpOnly": True, "secure": True, "sameSite": "Lax", **more}


def test_what_is_saved_reads_back_as_the_same_cookies():
    held = [
        cookie(expires=1893456000.5, sameSite="None"),
        cookie(partitionKey="https://a.example", _crHasCrossSiteAncestor=False),
        cookie(partitionKey="https://b.example", _crHasCrossSiteAncestor=True),
        cookie("host", "ü=\t1", "shop.example", httpOnly=False, secure=False, sameSite="Strict"),
    ]
    text = cookies.as_file(held)
    assert cookies.parse(text) == held
    first, *_, second = json.loads(text)
    assert (first["sameSite"], first["session"], first["hostOnly"]) == (
        "no_restriction", False, False,
    )  # fmt: skip
    assert second["session"] and second["hostOnly"] and "expirationDate" not in second


def test_one_cookie_inside_two_sites_stays_two(tmp_path):
    inside = [cookie(partitionKey=f"https://{s}.example") for s in "ab"]
    assert cookies.queue(tmp_path, [cookie(), *inside]) == 3
    assert "partitionKey" not in cookies.parse(cookies.as_file([cookie()]))[0]


def test_one_cookie_of_a_site_inside_itself_and_inside_another_stays_two(tmp_path):
    part = {"partitionKey": "https://a.example"}
    both = [cookie(**part, _crHasCrossSiteAncestor=inside) for inside in (True, False)]
    assert cookies.queue(tmp_path, both) == 2
    assert cookies.queue(tmp_path, [cookie(**part)]) == 2  # not said: as a file of ours says it


def test_a_cookie_the_browser_refused_is_not_the_profiles(tmp_path):
    def add(given):
        if any(c["name"] == "bad" for c in given):
            raise RuntimeError

    cookies.remember(tmp_path, [cookie("old")])
    cookies.queue(tmp_path, [cookie("good"), cookie("bad")])
    assert cookies.load_into(SimpleNamespace(add_cookies=add), tmp_path) == (1, ["bad"])
    assert cookies.known(tmp_path) == cookies.marks([cookie("old"), cookie("good")])


def test_a_name_taken_meanwhile_is_left_alone(tmp_path, monkeypatch):
    free = cookies.free_name

    def late(folder, name):
        target = free(folder, name)
        if not list(folder.iterdir()):
            target.write_text("another's")
        return target

    monkeypatch.setattr(cookies, "free_name", late)
    saved = cookies.save(tmp_path, "a", [cookie()])
    [other] = [f for f in tmp_path.iterdir() if f != saved]
    assert other.read_text() == "another's" and cookies.parse(saved.read_text(encoding="utf-8"))


def test_a_long_name_and_a_full_disk(tmp_path, monkeypatch):
    saved = cookies.save(tmp_path, "店" * 100, [cookie()])
    assert len(saved.name.encode()) < 255
    monkeypatch.setattr(cookies, "as_file", lambda c: "\ud800")  # fails once the file is there
    with pytest.raises(UnicodeEncodeError):
        cookies.save(tmp_path, "b", [cookie()])
    assert list(tmp_path.iterdir()) == [saved]


def test_a_file_of_cookies_gets_a_name_of_its_own(tmp_path):
    folder = tmp_path / "Downloads"
    names = [cookies.save(folder, r'a/b:c*"?<>|\d', [cookie()]).name for _ in range(2)]
    today = date.today().isoformat()
    assert names == [f"cookies of a_b_c_d {today}.json", f"cookies of a_b_c_d {today} (1).json"]
    assert len(list(folder.iterdir())) == 2
    if sys.platform != "win32":  # there the user's own folders see to it
        assert {f.stat().st_mode & 0o777 for f in folder.iterdir()} == {0o600}


@pytest.mark.parametrize(
    "one, other, same",
    [
        (cookie(), cookie(domain="shop.example", expires=5), True),  # as other tools write it
        (cookie(), cookie(value=LONG[::-1]), False),
        (cookie(), cookie(domain="else.example"), False),
        (cookie(), cookie(name="other"), False),
        (cookie(value=LONG[1:]), cookie(value=LONG[1:]), False),  # short: may be a setting
        *(
            (cookie(value=v), cookie(value=v), False)  # settings strangers have in common
            for v in ("f6=40000000&tz=America.New_York", "America%2FNew_York", "a" * 30)
        ),
        (cookie(), cookie(httpOnly=False), True),  # not every tool writes the flag
    ],
)
def test_cookies_that_tell_a_browser_are_known_by_fingerprints(one, other, same):
    assert bool(cookies.marks([one]).keys() & cookies.marks([other]).keys()) is same
    assert LONG[1:] not in json.dumps(cookies.marks([one]))


def test_a_profile_is_known_by_its_browser_and_by_what_waits_for_it(tmp_path):
    assert cookies.known(tmp_path) == {}
    cookies.remember(tmp_path, [cookie()])
    cookies.queue(tmp_path, [cookie(domain="next.example")])
    assert set(cookies.known(tmp_path).values()) == {"shop.example", "next.example"}
    assert LONG not in (tmp_path / cookies.MARKS).read_text()
    for damaged in ("", "[1]", '"text"', "7"):
        (tmp_path / cookies.MARKS).write_text(damaged)
        assert set(cookies.known(tmp_path).values()) == {"next.example"}
