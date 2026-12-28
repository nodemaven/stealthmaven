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
