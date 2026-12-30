import pytest

from stealthmaven import profiles


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    return tmp_path


def test_a_profile_keeps_its_session_id():
    ids = iter(["aaa111", "bbb222"])
    first = profiles.open_or_create("shop-1", lambda: next(ids))
    again = profiles.open_or_create("shop-1", lambda: next(ids))
    assert first.session_id == again.session_id == "aaa111"
    assert [p.name for p in profiles.list_profiles()] == ["shop-1"]


def test_a_profile_keeps_the_session_tag_it_was_made_with(home):
    made = profiles.open_or_create("shop-2", lambda: "aaa111", session_tag="stealthmavenmcp")
    again = profiles.open_or_create("shop-2", lambda: "bbb222", session_tag="stealthmaven")
    assert made.session_tag == again.session_tag == "stealthmavenmcp"
    assert profiles.list_profiles()[0].session_tag == "stealthmavenmcp"


def test_a_profile_saved_before_tags_keeps_the_plain_one(home):
    import json

    old = home / "profiles" / "old"
    old.mkdir(parents=True)
    (old / "profile.json").write_text(json.dumps({"name": "old", "session_id": "aaa111"}))
    opened = profiles.open_or_create("old", lambda: "bbb222", session_tag="stealthmavenmcp")
    assert (opened.session_id, opened.session_tag) == ("aaa111", "stealthmaven")


def test_a_bad_tag_is_not_saved(home):
    with pytest.raises(ValueError, match="session_tag"):
        profiles.open_or_create("shop-4", lambda: "aaa111", session_tag="bad-tag")
    assert not (home / "profiles" / "shop-4").exists()


def test_launch_uses_the_profiles_own_tag(monkeypatch):
    from stealthmaven import browser

    profiles.open_or_create("shop-3", lambda: "aaa111", session_tag="stealthmaven")
    tags = []

    class _Stop(Exception):
        pass

    def pick(proxy, country, tag, *place):
        tags.append((tag, country, *place))
        return object()

    def stop(source, session_id, lookup, attempts):
        raise _Stop

    monkeypatch.setattr(browser, "pick_source", pick)
    monkeypatch.setattr(browser, "_open_exit", stop)
    with pytest.raises(_Stop):
        browser.launch(
            profile="shop-3",
            session_tag="stealthmavenmcp",
            country="us",
            region="ohio",
            city="akron",
        )
    place = ("us", "ohio", "akron")
    assert tags == [("stealthmavenmcp", *place), ("stealthmaven", *place)]


def test_delete():
    profiles.open_or_create("a", lambda: "x")
    assert profiles.delete("a") and not profiles.delete("a")
    assert profiles.list_profiles() == []


@pytest.mark.parametrize("name", ["../up", "", "-x", "a/b", "x" * 65])
def test_bad_names_are_refused(name):
    with pytest.raises(ValueError):
        profiles.open_or_create(name, lambda: "x")
