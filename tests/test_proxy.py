import sys
import types

import pytest

from stealthmaven.proxy import NodeMavenSource, ProxyTemplate, new_session_id, pick_source


def test_session_placeholder_is_filled_per_identity():
    template = ProxyTemplate("http://user-session-{session}:p%40ss@gate.example.com:7000")
    assert template.sticky
    assert template.for_session("abc123") == {
        "server": "http://gate.example.com:7000",
        "username": "user-session-abc123",
        "password": "p@ss",
    }


def test_describe_shows_neither_the_password_nor_the_username():
    described = ProxyTemplate("http://user-{session}:secret@gate.example.com:7000").describe()
    assert "secret" not in described and "user" not in described
    assert described == "http://gate.example.com:7000 (sticky)"
    # some providers put an API key in the username
    assert "APIKEY" not in ProxyTemplate("http://APIKEY123:x@api.example.com:8001").describe()


def test_an_ipv6_proxy_host_keeps_its_brackets():
    proxy = ProxyTemplate("http://u:p@[2001:db8::1]:8080").for_session("s")
    assert proxy["server"] == "http://[2001:db8::1]:8080"


def test_without_placeholder_it_is_reported_as_rotating():
    template = ProxyTemplate("http://user:pass@gate.example.com:7000")
    assert not template.sticky
    assert "rotating" in template.describe()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://user:pass@gate.example.com:21",
        "http://gate.example.com",
        "socks5://user:pass@gate.example.com:1080",
    ],
)
def test_unusable_urls_are_refused(url):
    with pytest.raises(ValueError):
        ProxyTemplate(url)


def test_socks5_without_credentials_is_allowed():
    assert ProxyTemplate("socks5://gate.example.com:1080").for_session("x") == {
        "server": "socks5://gate.example.com:1080"
    }


def test_session_ids_are_distinct_hex():
    ids = {new_session_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(len(i) == 12 and int(i, 16) >= 0 for i in ids)


class _FakeNodeMavenProxy:
    sessions = []

    def __init__(self, login, password, **params):
        self.login, self.password, self.params = login, password, params

    def session(self, session_id):
        type(self).sessions.append(session_id)
        return self

    def playwright(self):
        return {"server": "http://gate.example.com:8080", "username": self.login}


@pytest.fixture
def fake_nodemaven(monkeypatch):
    pkg = types.ModuleType("nodemaven")
    pkg.Proxy = _FakeNodeMavenProxy
    monkeypatch.setitem(sys.modules, "nodemaven", pkg)
    monkeypatch.setenv("NODEMAVEN_LOGIN", "user")
    monkeypatch.setenv("NODEMAVEN_PASSWORD", "pass")
    monkeypatch.delenv("STEALTHMAVEN_PROXY", raising=False)


def test_nodemaven_session_ids_carry_the_tag(fake_nodemaven):
    NodeMavenSource(country="us").for_session("0a1b2c3d4e5f")
    assert _FakeNodeMavenProxy.sessions[-1] == "stealthmaven0a1b2c3d4e5f"
    pick_source(country="us", session_tag="stealthmavenmcp").for_session("0a1b2c3d4e5f")
    assert _FakeNodeMavenProxy.sessions[-1] == "stealthmavenmcp0a1b2c3d4e5f"


@pytest.mark.parametrize("tag", ["", "stealth-maven", "Stealthmaven", "x" * 25])
def test_a_session_tag_the_gateway_could_split_is_refused(fake_nodemaven, tag):
    with pytest.raises(ValueError, match="session_tag"):
        NodeMavenSource(session_tag=tag)
    with pytest.raises(ValueError, match="session_tag"):
        pick_source("http://u-{session}:p@gate.example.com:7000", session_tag=tag)


def test_the_mcp_server_tags_its_sessions(monkeypatch):
    import stealthmaven.mcp as mcp
    from stealthmaven import cli

    seen = {}

    class _Server:
        def __init__(self, session, **kwargs):
            seen.update(session)

        def serve(self):
            pass

    monkeypatch.setattr(mcp, "Session", dict)
    monkeypatch.setattr(mcp, "McpServer", _Server)
    monkeypatch.setattr(mcp, "claim_stdout", lambda: None)
    assert cli.main(["mcp"]) == 0
    assert seen["session_tag"] == "stealthmavenmcp"


def test_nodemaven_needs_both_credentials(monkeypatch, fake_nodemaven):
    monkeypatch.delenv("NODEMAVEN_PASSWORD")
    with pytest.raises(RuntimeError, match="NODEMAVEN_PASSWORD"):
        NodeMavenSource()


@pytest.mark.parametrize("name", ["NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"])
@pytest.mark.parametrize(
    "value", ["...", " ... ", "\u2026", "<Proxy Username>", "<proxy password>"]
)
def test_a_placeholder_left_from_the_example_is_refused(monkeypatch, fake_nodemaven, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=f"^{name} still holds the placeholder") as err:
        pick_source(country="us")
    assert value.strip() not in str(err.value)


@pytest.mark.parametrize("name", ["NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"])
def test_a_blank_credential_counts_as_missing(monkeypatch, fake_nodemaven, name):
    monkeypatch.setenv(name, "  \t ")
    with pytest.raises(RuntimeError, match="^no NodeMaven proxy login"):
        pick_source(country="us")


def test_a_real_looking_value_is_not_taken_for_a_placeholder(monkeypatch, fake_nodemaven):
    monkeypatch.setenv("NODEMAVEN_PASSWORD", "<p@ss...word>")
    assert isinstance(pick_source(country="us"), NodeMavenSource)


def test_pick_source_order(monkeypatch, fake_nodemaven):
    url = "http://u-{session}:p@gate.example.com:7000"
    assert isinstance(pick_source(url), ProxyTemplate)
    monkeypatch.setenv("STEALTHMAVEN_PROXY", url)
    assert isinstance(pick_source(), ProxyTemplate)
    monkeypatch.delenv("STEALTHMAVEN_PROXY")
    source = pick_source(country="de")
    assert isinstance(source, NodeMavenSource)
    assert "country=de" in source.describe()


def test_country_with_another_provider_is_refused(fake_nodemaven):
    with pytest.raises(ValueError, match="country"):
        pick_source("http://u:p@gate.example.com:7000", country="us")


def test_no_proxy_means_direct_and_country_needs_one(monkeypatch):
    for name in ("STEALTHMAVEN_PROXY", "NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert pick_source() is None
    with pytest.raises(RuntimeError, match="country needs a proxy"):
        pick_source(country="us")


@pytest.mark.parametrize("password", ["s3cr#et", "ab/cd", "ab?cd", "pa:ss:w"])
def test_a_url_that_cannot_be_parsed_never_echoes_the_password(password):
    url = f"http://user:{password}@gate.example.com:7000"
    try:
        ProxyTemplate(url)
    except ValueError as exc:
        message = str(exc)
        for piece in {password, *password.replace("#", "/").replace("?", "/").split("/")}:
            if len(piece) >= 2:
                assert piece not in message


def test_one_of_login_and_password_alone_is_refused(monkeypatch):
    monkeypatch.delenv("STEALTHMAVEN_PROXY", raising=False)
    monkeypatch.delenv("NODEMAVEN_LOGIN", raising=False)
    monkeypatch.setenv("NODEMAVEN_PASSWORD", "x")
    with pytest.raises(RuntimeError):
        pick_source()
