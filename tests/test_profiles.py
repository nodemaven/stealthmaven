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


def test_delete():
    profiles.open_or_create("a", lambda: "x")
    assert profiles.delete("a") and not profiles.delete("a")
    assert profiles.list_profiles() == []


@pytest.mark.parametrize("name", ["../up", "", "-x", "a/b", "x" * 65])
def test_bad_names_are_refused(name):
    with pytest.raises(ValueError):
        profiles.open_or_create(name, lambda: "x")
