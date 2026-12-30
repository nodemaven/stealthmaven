import sqlite3

import pytest

from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.store import _SCHEMA, Profile, Store, split_password


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def test_a_profile_round_trips_with_its_fields(store):
    made = store.add(Profile(name="fb 01", folder="ads", tags=["warm"], country="us"))
    got = store.get(made.id)
    assert got == made
    assert store.user_data(made.id).is_dir()


def test_names_are_unique_on_add_and_on_rename(store):
    a = store.add(Profile(name="a"))
    store.add(Profile(name="b"))
    with pytest.raises(ValueError, match="already exists"):
        store.add(Profile(name="a"))
    a.name = "b"
    with pytest.raises(ValueError, match="already exists"):
        store.update(a)


def test_list_filters_by_folder_and_tag_and_sorts_by_name(store):
    store.add(Profile(name="Zed", folder="x", tags=["t"]))
    store.add(Profile(name="alpha", folder="x"))
    store.add(Profile(name="beta", folder="y", tags=["t"]))
    assert [p.name for p in store.list()] == ["alpha", "beta", "Zed"]
    assert [p.name for p in store.list(folder="x")] == ["alpha", "Zed"]
    assert [p.name for p in store.list(tag="t")] == ["beta", "Zed"]


def test_delete_removes_the_browser_data_and_is_refused_while_running(store):
    p = store.add(Profile(name="p"))
    (store.profile_dir(p.id) / "running.lock").write_text("1")
    with pytest.raises(RuntimeError, match="running"):
        store.delete(p.id)
    (store.profile_dir(p.id) / "running.lock").unlink()
    store.delete(p.id)
    assert not store.profile_dir(p.id).exists()
    with pytest.raises(KeyError):
        store.get(p.id)


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"name": " lead"}, "name"),
        ({"name": "x", "engine": "safari"}, "engine"),
        ({"name": "x", "country": "USA"}, "country"),
        ({"name": "x", "proxy_kind": "custom", "proxy_url": "ftp://h:1"}, "custom proxy"),
        ({"name": "x", "proxy_kind": "custom", "proxy_url": "http://u:pw@h:1"}, "keyring"),
        ({"name": "x", "proxy_kind": "custom", "proxy_url": "socks5://u@h:1"}, "without a login"),
        ({"name": "x", "proxy_kind": "custom", "proxy_url": "socks5://h:1"}, "timezone and lang"),
    ],
)
def test_bad_fields_are_refused_with_the_field_named(store, fields, message):
    with pytest.raises(ValueError, match=message):
        store.add(Profile(**fields))


def test_socks5_is_taken_with_a_fixed_timezone_and_language(store):
    store.add(
        Profile(
            name="s",
            proxy_kind="custom",
            proxy_url="socks5://h:1",
            timezone="Asia/Tokyo",
            locale="ja-JP",
        )
    )


def test_a_used_profile_keeps_its_browser_family(store):
    p = store.add(Profile(name="p", last_used=1.0))
    p.engine = "chrome"  # the same kind of browser data
    store.update(p)
    p.engine = "camoufox"
    with pytest.raises(ValueError, match="new profile"):
        store.update(p)
    assert store.get(p.id).engine == "chrome"


def test_an_unused_profile_changes_engine_and_keeps_its_session(store, monkeypatch):
    """A proxy check makes stealthmaven's own record before the first start."""
    from stealthmaven import profiles

    monkeypatch.setenv("STEALTHMAVEN_HOME", str(store.root))
    p = store.add(Profile(name="p"))
    profiles.open_or_create(p.id, lambda: "abcdef012345", "patchright")
    p.engine = "camoufox"
    store.update(p)
    assert profiles.open_or_create(p.id, None, "camoufox").session_id == "abcdef012345"


def test_a_custom_proxy_password_reaches_the_keyring_and_not_the_database(store, tmp_path):
    secrets = Secrets(MemoryBackend())
    url, password = split_password("http://user:s3cret-pw@proxy.example:8080")
    assert url == "http://user@proxy.example:8080"
    p = store.add(Profile(name="c", proxy_kind="custom", proxy_url=url))
    secrets.set(Secrets.proxy_key(p.id), password)
    assert secrets.get(Secrets.proxy_key(p.id)) == "s3cret-pw"
    assert b"s3cret-pw" not in (tmp_path / "profiles.db").read_bytes()


def test_split_password_keeps_ipv6_hosts_and_urls_without_one():
    assert split_password("socks5://u:p@[::1]:1080") == ("socks5://u@[::1]:1080", "p")
    assert split_password("http://h:1") == ("http://h:1", "")


def test_the_schema_version_is_recorded_and_reopening_keeps_the_data(tmp_path):
    p = Store(tmp_path).add(Profile(name="keep"))
    again = Store(tmp_path)
    assert again.get(p.id).name == "keep"
    conn = sqlite3.connect(tmp_path / "profiles.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(_SCHEMA)
    conn.close()


@pytest.mark.parametrize("field", ["name", "country"])
def test_a_line_break_at_the_end_is_refused(field):
    said = {"name": "a", "country": "us"}
    Profile(**said).check()
    with pytest.raises(ValueError, match=f"^{field}"):
        Profile(**{**said, field: said[field] + "\n"}).check()
