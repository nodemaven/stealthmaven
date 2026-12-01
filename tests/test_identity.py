import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven import geo, identity
from stealthmaven.browser import check_args
from stealthmaven.relay import Relay

BERLIN = geo.Exit("192.0.2.7", "DE", "Europe/Berlin", 52.52, 13.40, "Berlin", "ipinfo.io")


def test_ipinfo_answer_is_read():
    found = geo.parse_ipinfo(
        {"ip": "192.0.2.7", "country": "de", "timezone": "Europe/Berlin", "loc": "52.52,13.40"}
    )
    assert found.country == "DE" and found.timezone == "Europe/Berlin"
    assert (found.latitude, found.longitude) == (52.52, 13.40)


@pytest.mark.parametrize(
    "data",
    [
        {"ip": "192.0.2.7", "country": "DE"},  # no timezone
        {"country": "DE", "timezone": "Europe/Berlin"},  # no address
        {"ip": "192.0.2.7", "country": "DE", "timezone": "Europe/Berlin", "loc": "x,y"},
    ],
)
def test_incomplete_ipinfo_answers(data):
    found = geo.parse_ipinfo(data)
    if "loc" in data:
        assert found.latitude is None  # a bad place is dropped, the rest kept
    else:
        assert found is None


def test_the_token_goes_into_the_url_and_never_into_an_error(monkeypatch):
    monkeypatch.setenv("IPINFO_TOKEN", "sekret/tok")
    ((url, _),) = geo.default_services()
    assert url.endswith("?token=sekret%2Ftok")
    with pytest.raises(geo.LookupFailed) as err:
        geo.lookup("http://127.0.0.1:9", timeout=2)
    assert "sekret" not in str(err.value) and "ipinfo.io" in str(err.value)
    monkeypatch.delenv("IPINFO_TOKEN")
    assert geo.default_services()[0][0] == geo.IPINFO


class _Geo(BaseHTTPRequestHandler):
    answers = {}

    def do_GET(self):
        body = json.dumps(self.answers.get(self.path, {})).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def geo_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Geo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_lookup_falls_back_to_the_second_service_through_the_relay(geo_server):
    _Geo.answers = {
        "/a": {"ip": "192.0.2.7"},  # unusable
        "/b": {"ip": "192.0.2.8", "country": "FR", "timezone": "Europe/Paris"},
    }  # fmt: skip
    services = ((geo_server + "/a", geo.parse_ipinfo), (geo_server + "/b", geo.parse_ipinfo))
    with Relay(None) as relay:
        proxy_url = f"http://127.0.0.1:{relay._server.getsockname()[1]}"
        found = geo.lookup(proxy_url, services=services)
        assert relay.total > 0  # the lookup went through the relay
    assert found.country == "FR"


def test_lookup_names_every_failed_service(geo_server):
    _Geo.answers = {}
    services = ((geo_server + "/a", geo.parse_ipinfo), ("http://127.0.0.1:9/b", geo.parse_ipinfo))
    with pytest.raises(geo.LookupFailed) as err:
        geo.lookup(None, services=services, timeout=2)
    assert "no country or timezone" in str(err.value) and "127.0.0.1:9" in str(err.value)


@pytest.mark.parametrize(
    "locale, expected",
    [
        ("de-DE", ["de-DE", "de", "en-US", "en"]),
        ("en-GB", ["en-GB", "en"]),
        ("en-US", ["en-US", "en"]),
        ("ja", ["ja", "en-US", "en"]),
    ],
)
def test_languages_follow_a_browser_installed_in_that_language(locale, expected):
    assert identity.languages_for(locale) == expected


def test_identity_takes_the_exit_and_overrides_win():
    ident = identity.build(BERLIN)
    assert ident.timezone == "Europe/Berlin" and ident.locale == "de-DE"
    assert ident.geolocation["latitude"] == 52.52
    args = ident.launch_args()
    assert "--lang=de-DE" in args and "--accept-lang=de-DE,de,en-US,en" in args
    assert not [a for a in args if "webrtc" in a]  # the switch is ignored; prefs do it
    assert ident.prefs()["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    override = identity.build(BERLIN, timezone="Asia/Tokyo", locale="ja-JP")
    assert override.timezone == "Asia/Tokyo" and override.languages[0] == "ja-JP"


def test_unknown_country_and_no_exit_fall_back_to_us_english():
    assert identity.locale_for("ZZ") == "en-US"
    ident = identity.build(None)
    assert ident.timezone is None and ident.geolocation is None
    assert ident.languages == ["en-US", "en"]


@pytest.mark.parametrize(
    "arg",
    ["--disable-features=X", "--enable-features=Y", "--lang=fr", "--accept-lang=fr",
     "--proxy-server=http://x:1", "--force-webrtc-ip-handling-policy=default"],
)  # fmt: skip
def test_switches_the_identity_owns_are_refused(arg):
    with pytest.raises(ValueError):
        check_args([arg])


def test_other_switches_pass():
    assert check_args(["--window-size=1280,900"]) == ["--window-size=1280,900"]


def test_prefs_are_merged_into_an_existing_profile(tmp_path):
    from stealthmaven.browser import seed_prefs

    prefs_file = tmp_path / "Default" / "Preferences"
    prefs_file.parent.mkdir()
    prefs_file.write_text(json.dumps({"webrtc": {"other": 1}, "kept": True}))
    seed_prefs(str(tmp_path), identity.WEBRTC_PREFS)
    merged = json.loads(prefs_file.read_text())
    assert merged["kept"] is True and merged["webrtc"]["other"] == 1
    assert merged["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
