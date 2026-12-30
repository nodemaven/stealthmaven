"""Copies of a profile's browser data, and the ban mark with what came before it."""

import json
import os
import shutil
import threading
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from stealthmaven_desktop import copies, history
from stealthmaven_desktop.api import Agent, ApiError
from stealthmaven_desktop.keystore import MemoryBackend, Secrets
from stealthmaven_desktop.runner import Runner, born
from stealthmaven_desktop.store import Profile, Store

DAY = 86400


@pytest.fixture(autouse=True)
def room(monkeypatch):
    """The computer the tests run on may have a full disk."""
    monkeypatch.setattr(copies, "SPARE", 0)


@pytest.fixture
def agent(tmp_path):
    store, secrets = Store(tmp_path), Secrets(MemoryBackend())
    return Agent(store, Runner(store, secrets), secrets)


@pytest.fixture
def one(agent):
    return agent.store.add(Profile(name="one"))


def browse(folder, cookies="old", exit_type="Normal"):
    """Leave browser data behind, as Chromium does."""
    data = folder / "user-data"
    for name, text in {
        "Local State": "{}",
        "Default/Preferences": json.dumps({"profile": {"exit_type": exit_type}}),
        "Default/Network/Cookies": cookies,
        "Default/Cache/data_1": "cache",
        "Default/IndexedDB/site/Cache/1": "of the site",
        "ShaderCache/index": "cache",
        "thumbnails/1.png": "cache",
        "BrowserMetrics-spare.pma": "report",
        "lockfile": "",
    }.items():
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_text(text)
    return data / "Default/Network/Cookies"


def folder_of(agent, p):
    return agent.store.profile_dir(p.id)


def test_going_back_brings_the_cookies_and_can_be_undone(agent, one):
    folder = folder_of(agent, one)
    cookies = browse(folder)
    copies.after_close(folder, "close", lambda: None)
    [made] = agent.copies(one.id)["copies"]
    cookies.write_text("damaged")
    (folder / "user-data" / "new-file").write_text("x")
    now = agent.copies(one.id, {"copy": made["id"]})["copies"]
    assert cookies.read_text() == "old"
    assert not (folder / "user-data" / "new-file").exists()
    assert [c["undo"] for c in now] == [True, False]
    agent.copies(one.id, {"copy": now[0]["id"]})
    assert cookies.read_text() == "damaged"
    assert [e["kind"] for e in agent.store.history(one.id)] == ["restored", "restored"]
    left = {p.name for p in folder.iterdir()}
    assert left == {"user-data", "copies"}


def test_a_copy_leaves_out_caches_and_keeps_what_sites_store(agent, one):
    folder = folder_of(agent, one)
    browse(folder)
    names = {
        p.relative_to(folder / "user-data").as_posix() for p in copies._files(folder / "user-data")
    }
    assert names == {
        "Local State",
        "Default/Preferences",
        "Default/Network/Cookies",
        "Default/IndexedDB/site/Cache/1",
    }


@pytest.mark.parametrize("exit_type", ["Crashed", "SessionEnded", None])
def test_a_crashed_browser_does_not_replace_a_good_copy(agent, one, exit_type):
    folder = folder_of(agent, one)
    browse(folder, exit_type=exit_type)
    copies.after_close(folder, "close", lambda: pytest.fail("a copy is made"))
    assert copies.listed(folder) == []


def test_a_copy_is_made_when_the_settings_say(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    browse(folder)
    said = []
    copies.after_close(folder, "never", lambda: said.append("never"))
    copies.after_close(folder, "day", lambda: said.append("day"))
    copies.after_close(folder, "day", lambda: said.append("again"))
    assert said == ["day"]
    now = time.time()
    monkeypatch.setattr(copies.time, "time", lambda: now + DAY)
    copies.after_close(folder, "day", lambda: said.append("tomorrow"))
    assert said == ["day", "tomorrow"]


def test_the_last_two_copies_and_the_last_of_each_of_three_days_are_kept(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    cookies = browse(folder)
    noon = time.mktime((2026, 3, 10, 12, 0, 0, 0, 0, -1))
    for hours in (0, 24, 47, 48, 72, 73, 74):
        monkeypatch.setattr(copies.time, "time", lambda at=noon + hours * 3600: at)
        cookies.write_text(str(hours))
        copies.make(folder)
    kept = copies.listed(folder)
    assert [round((c["at"] - noon) / 3600) for c in kept] == [74, 73, 48, 24]
    copies.go_back(folder, kept[-1]["id"])
    assert cookies.read_text() == "24"


def test_trying_one_copy_after_another_keeps_what_was_there(agent, one, monkeypatch):
    folder, clock = folder_of(agent, one), [time.time()]
    monkeypatch.setattr(copies.time, "time", lambda: clock[0])
    ids = []
    for day in ("monday", "tuesday"):
        browse(folder, day)
        ids.append(copies.make(folder))
        clock[0] += 60
    cookies = browse(folder, "today", exit_type="Crashed")
    for copy in reversed(ids):
        agent.copies(one.id, {"copy": copy})
        clock[0] += 60
    assert cookies.read_text() == "monday"
    [_, first] = [c["id"] for c in copies.listed(folder) if c["undo"]]
    agent.copies(one.id, {"copy": first})
    assert cookies.read_text() == "today"
    clock[0] += 8 * DAY
    copies.make(folder)
    assert len([c for c in copies.listed(folder) if c["undo"]]) == 1


def test_going_back_works_when_the_present_data_is_damaged(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    cookies = browse(folder, "good")
    good = copies.make(folder)
    browse(folder, "bad")
    read = copies._read

    def damaged(file):
        if file == cookies:
            raise PermissionError(13, "Permission denied", str(file))
        read(file)

    monkeypatch.setattr(copies, "_read", damaged)
    monkeypatch.setattr(copies.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        copies.make(folder)  # an ordinary copy is whole or not there
    agent.copies(one.id, {"copy": good})
    assert cookies.read_text() == "good"
    event = agent.store.history(one.id)[0]
    assert (event["kind"], event["unread"]) == ("restored", 1)
    shutil.rmtree(folder / "user-data")
    agent.copies(one.id, {"copy": good})
    assert cookies.read_text() == "good"


def test_a_file_held_for_a_moment_does_not_cost_the_copy(agent, one, monkeypatch):
    folder, held, read = folder_of(agent, one), [1, 1], copies._read
    browse(folder)

    def busy(file):
        if held:
            held.pop()
            raise PermissionError(13, "in use")
        read(file)

    monkeypatch.setattr(copies, "_read", busy)
    monkeypatch.setattr(copies.time, "sleep", lambda _: None)
    assert copies.make(folder)


def test_files_of_an_earlier_try_do_not_get_into_a_copy(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    cookies = browse(folder, "good")
    good = copies.make(folder)
    cookies.write_text("now")
    (folder / "user-data.new").mkdir()
    (folder / "user-data.new" / "other").write_text("of another copy")
    monkeypatch.setattr(copies, "settle", lambda folder: None)  # they are held
    with pytest.raises(ApiError, match="nothing was changed: files of an earlier try"):
        agent.copies(one.id, {"copy": good})
    assert cookies.read_text() == "now"


@pytest.mark.parametrize("ended, made", [(True, 1), (False, 0)])
def test_firefox_writes_down_how_it_ended_too(agent, one, ended, made):
    folder = folder_of(agent, one)
    data = folder / "user-data"
    data.mkdir(exist_ok=True)
    said = {"final-ui-startup": True} | ({"profile-before-change": True} if ended else {})
    (data / "sessionCheckpoints.json").write_text(json.dumps(said))
    why = copies.after_close(folder, "close", lambda: None)
    assert len(copies.listed(folder)) == made and bool(why) != bool(made)


def test_a_copy_thinned_out_while_listing_is_no_error(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    browse(folder)
    copies.make(folder)
    monkeypatch.setattr(type(folder), "glob", lambda self, _: [self / "1.zip"])
    assert copies.listed(folder) == []


def test_the_copy_gone_back_to_is_not_thinned_out(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    cookies = browse(folder, "first")
    first = copies.make(folder, undo=True)
    cookies.write_text("second")
    copies.go_back(folder, first)
    assert cookies.read_text() == "first"
    assert first in [c["id"] for c in copies.listed(folder)]


def test_a_damaged_copy_changes_nothing(agent, one):
    folder = folder_of(agent, one)
    cookies = browse(folder)
    name = copies.make(folder)
    pack = folder / "copies" / f"{name}.zip"
    raw = bytearray(pack.read_bytes())
    raw[60:80] = bytes(20)
    pack.write_bytes(raw)
    cookies.write_text("now")
    with pytest.raises(ApiError, match="nothing was changed") as said:
        agent.copies(one.id, {"copy": name})
    assert said.value.status == 500 and str(folder) not in str(said.value)
    assert cookies.read_text() == "now"
    assert {p.name for p in folder.iterdir()} == {"user-data", "copies"}
    assert agent.store.history(one.id) == []


def test_a_running_profile_does_not_go_back(agent, one):
    folder = folder_of(agent, one)
    cookies = browse(folder)
    name = copies.make(folder)
    cookies.write_text("now")
    me = {"pid": os.getpid(), "born": born(os.getpid())}
    (folder / "running.lock").write_text(json.dumps(me))
    with pytest.raises(ApiError, match="running") as said:
        agent.copies(one.id, {"copy": name})
    assert said.value.status == 409 and cookies.read_text() == "now"


def test_a_profile_going_back_cannot_start_or_be_deleted(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    browse(folder)
    name = copies.make(folder)
    tried = []

    def go_back(*_):
        tried.append(agent.runner.status(one.id)["state"])
        for act in (lambda: agent.start(one.id, {}), lambda: agent.delete(one.id)):
            with pytest.raises(ApiError) as said:
                act()
            tried.append(said.value.status)

    monkeypatch.setattr(copies, "go_back", go_back)
    agent.copies(one.id, {"copy": name})
    assert tried == ["saving", 409, 409]
    assert agent.runner.status(one.id)["state"] == "stopped"


@pytest.mark.parametrize("copy", [None, 7, "", "../../secret", "1"])
def test_only_a_copy_of_the_profile_can_be_asked_for(agent, one, copy):
    with pytest.raises(ApiError, match="^copy: "):
        agent.copies(one.id, {"copy": copy})


def test_a_change_cut_short_is_undone_at_the_next_start(agent, one):
    folder = folder_of(agent, one)
    cookies = browse(folder)
    (folder / "user-data").rename(folder / "user-data.old")
    (folder / "user-data.new").mkdir()
    copies.settle(folder)
    assert cookies.read_text() == "old"
    assert {p.name for p in folder.iterdir()} == {"user-data"}


def test_a_full_disk_costs_a_line_in_the_log(agent, one, monkeypatch, capsys):
    folder = folder_of(agent, one)
    browse(folder)
    monkeypatch.setattr(copies, "SPARE", 1000)
    free = SimpleNamespace(free=999)
    monkeypatch.setattr(copies.shutil, "disk_usage", lambda _: free)
    copies.after_close(folder, "close", lambda: None)
    assert copies.listed(folder) == [] and "too little space" in capsys.readouterr().err
    assert agent.copy_settings(None)["full"] is True


def test_copies_go_with_the_profile(agent, one):
    folder = folder_of(agent, one)
    browse(folder)
    copies.make(folder)
    assert agent.copy_settings(None)["size"] > 0
    agent.delete(one.id)
    assert not folder.exists() and agent.copy_settings(None)["size"] == 0


def test_a_stop_waits_for_the_copy(agent, one, monkeypatch):
    folder = folder_of(agent, one)
    me = {"pid": os.getpid(), "born": born(os.getpid())}
    (folder / "running.lock").write_text(json.dumps(me))
    (folder / "status.json").write_text(json.dumps({"state": "saving"}))
    done = threading.Timer(1.5, (folder / "running.lock").unlink)
    done.start()
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("the copy was cut short"))
    began = time.monotonic()
    agent.runner.stop(one.id, timeout=0.3)
    assert time.monotonic() - began > 1
    done.join()


def test_closing_the_app_does_not_wait_for_copies(agent, monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("a copy was cut short"))
    me = json.dumps({"pid": os.getpid(), "born": born(os.getpid())})
    folders = [folder_of(agent, agent.store.add(Profile(name=n))) for n in "abc"]
    for folder in folders[:2]:
        (folder / "running.lock").write_text(me)
        (folder / "status.json").write_text(json.dumps({"state": "saving"}))
    began = time.monotonic()
    agent.runner.stop_all()
    assert time.monotonic() - began < 5
    assert [(f / "stop").exists() for f in folders] == [True, True, False]
    assert all((f / "running.lock").exists() for f in folders[:2])


def test_a_clock_set_back_does_not_lock_a_banned_profile(agent, one):
    one.banned = (date.today() + timedelta(1)).isoformat()
    agent.store.update(one)
    agent.update(one.id, {"notes": "x"})
    assert agent.store.get(one.id).notes == "x"
    with pytest.raises(ApiError, match="^banned: "):
        agent.update(one.id, {"banned": one.banned})


def test_the_setting_is_kept_and_checked(agent, tmp_path):
    assert agent.copy_settings(None)["when"] == "close"
    agent.copy_settings({"when": "day"})
    assert Store(tmp_path).settings()["copies"] == "day"
    with pytest.raises(ApiError, match="^when: "):
        agent.copy_settings({"when": "hourly"})
    for damaged in ("", "[]", '{"copies": 5}'):
        (tmp_path / "settings.json").write_text(damaged)
        assert agent.copy_settings(None)["when"] == "close"


def test_a_ban_is_a_day_that_has_come(agent, one):
    today = date.today()
    agent.update(one.id, {"banned": today.isoformat(), "notes": "x"})
    agent.update(one.id, {"banned": ""})
    said = agent.store.history(one.id)
    assert [(e["kind"], e.get("day"), e.get("fields")) for e in said] == [
        ("banned", "", None),
        ("changed", None, ["notes"]),
        ("banned", today.isoformat(), None),
    ]
    for wrong in ((today + timedelta(1)).isoformat(), "yesterday", "20260101", "2026-02-30"):
        with pytest.raises(ApiError, match="^banned: "):
            agent.update(one.id, {"banned": wrong})


def test_what_came_before_a_ban_is_compared_with_the_opening_before(agent, one):
    store = agent.store
    opened = [store.note(one.id, "opened", f"192.0.2.{n}", up=n != 2) for n in range(5)]
    now = time.time()
    with store._db() as conn:
        for n, event in enumerate(opened):
            conn.execute("UPDATE events SET at = ? WHERE id = ?", (now - (10 - n) * DAY, event))
    asked = {"from": str(int(now - 7.5 * DAY)), "to": str(int(now - 6.5 * DAY))}
    found = agent.history(one.id, asked)
    assert [e["ip"] for e in found["events"]] == ["192.0.2.3"]
    assert found["before"]["ip"] == "192.0.2.1"  # .2 never opened
    assert agent.history(one.id, {"from": "0", "to": "1"}) == {"events": [], "before": None}
    for wrong in ({"from": "1"}, {"to": "1"}, {"from": "x", "to": "1"}):
        with pytest.raises(ApiError, match="^from and to: "):
            agent.history(one.id, wrong)


def test_a_time_of_the_history_has_a_limit_and_both_its_ends(agent, one):
    whole = {"from": "0", "to": str(history.SPAN)}
    assert agent.history(one.id, whole) == {"events": [], "before": None}
    with pytest.raises(ApiError, match="at most 31 days"):
        agent.history(one.id, {**whole, "to": str(history.SPAN + 1)})
    with pytest.raises(ApiError, match="from is later than to"):
        agent.history(one.id, {"from": "2", "to": "1"})


def test_the_opening_before_is_found_without_reading_all_of_them(agent, one, monkeypatch):
    row = (one.id, 1.0, "opened", None, '{"up": true}', 1.0)
    with agent.store._db() as conn:
        sql = "INSERT INTO events (profile, at, kind, net, data, written) VALUES (?,?,?,?,?,?)"
        conn.executemany(sql, [row] * 1000)
        read = []
        loads = lambda text: read.append(1) or json.loads(text)  # noqa: E731
        monkeypatch.setattr(history, "json", SimpleNamespace(loads=loads))
        assert history.between(conn, one.id, 5, 6)["before"]["id"] == 1000
    assert len(read) == 1


def test_settings_saved_at_once_do_not_get_in_each_others_way(agent):
    failed = []

    def save(when):
        try:
            for _ in range(40):
                agent.store.set_copies(when)
        except OSError as exc:
            failed.append(exc)

    threads = [threading.Thread(target=save, args=(w,)) for w in copies.WHEN * 2]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert failed == [] and agent.store.settings()["copies"] in copies.WHEN


PLAIN = {"country": "", "engine": "patchright", "all": False}


def test_what_new_profiles_start_with_is_kept_and_checked(agent, tmp_path):
    assert agent.new_settings(None) == PLAIN
    assert agent.new_settings({"country": "us", "all": True}) == {
        **PLAIN,
        "country": "us",
        "all": True,
    }
    assert agent.new_settings({"engine": "chrome"})["country"] == "us"  # the rest stays
    agent.copy_settings({"when": "never"})  # one file, two settings
    kept = Store(tmp_path).settings()
    assert kept["copies"] == "never"
    assert kept["new_profiles"] == {"country": "us", "engine": "chrome", "all": True}
    for wrong in (
        {"country": "us\n"},
        {"country": "USA"},
        {"country": None},
        {"engine": "opera"},
        {"all": "yes"},
        {"x": 1},
    ):
        with pytest.raises(ApiError, match=f"^{next(iter(wrong))}: "):
            agent.new_settings(wrong)
    assert Store(tmp_path).settings() == kept


def test_a_damaged_setting_costs_only_itself(agent, tmp_path):
    said = {"copies": "day", "new_profiles": {"country": 5, "engine": "chrome", "all": "x"}}
    (tmp_path / "settings.json").write_text(json.dumps(said))
    assert agent.new_settings(None) == {**PLAIN, "engine": "chrome"}
    assert agent.copy_settings(None)["when"] == "day"
    for damaged in ("", "[]", '{"new_profiles": []}', '{"new_profiles": {"engine": []}}'):
        (tmp_path / "settings.json").write_text(damaged)
        assert agent.new_settings(None) == PLAIN


def test_a_profile_made_by_a_script_does_not_get_them(agent):
    agent.new_settings({"country": "us", "engine": "chrome"})
    made = agent.create({"name": "by a script"})
    assert (made["country"], made["engine"]) == ("", "patchright")


def test_a_banned_account_is_named_as_one_on_a_shared_ip(agent):
    first, second = (
        agent.store.add(Profile(name=n, site="shop.example")) for n in ("first", "second")
    )
    agent.store.open_from(first, "192.0.2.7")
    agent.update(first.id, {"banned": date.today().isoformat()})
    found = agent.store.shared({second.id: "192.0.2.7"})[second.id]
    assert found["banned"] == date.today().isoformat()


@pytest.mark.skipif(shutil.which("true") is None, reason="needs symlinks")
def test_links_are_not_followed(agent, one, tmp_path):
    folder = folder_of(agent, one)
    browse(folder)
    try:
        os.symlink(tmp_path / "elsewhere", folder / "user-data" / "SingletonLock")
    except OSError:
        pytest.skip("no right to make a link")
    assert "SingletonLock" not in [p.name for p in copies._files(folder / "user-data")]
