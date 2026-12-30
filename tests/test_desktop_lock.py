"""One running copy per profile, and Stop touches only that copy. No browsers here:
a sleeping Python stands in for the profile's process."""

import json
import subprocess
import sys
import threading
import time

import pytest

from stealthmaven_desktop import runner as runner_module
from stealthmaven_desktop.runner import Runner, born
from stealthmaven_desktop.store import Profile, Store

_popen = subprocess.Popen


def _sleeper():
    return _popen([sys.executable, "-c", "import time; time.sleep(60)"])


@pytest.fixture
def sleeper():
    proc = _sleeper()
    yield proc
    proc.kill()
    proc.wait()


@pytest.fixture
def profile(tmp_path):
    store = Store(tmp_path)
    return store, store.add(Profile(name="p", proxy_kind="none"))


def _left_behind(store, profile_id, lock):
    folder = store.profile_dir(profile_id)
    (folder / "running.lock").write_text(json.dumps(lock))
    (folder / "status.json").write_text(json.dumps({"state": "running"}))


def test_a_lock_whose_pid_went_to_another_program_is_stale(profile, sleeper):
    store, p = profile
    _left_behind(store, p.id, {"pid": sleeper.pid, "born": "another start"})
    runner = Runner(store)
    runner.stop(p.id, timeout=0.5)
    assert sleeper.poll() is None, "Stop ended a program that is not the profile"
    assert runner.status(p.id) == {"state": "stopped"}


def test_stop_ends_a_profile_left_by_an_earlier_run_of_the_app(profile, sleeper):
    store, p = profile
    _left_behind(store, p.id, {"pid": sleeper.pid, "born": born(sleeper.pid)})
    runner = Runner(store)
    assert runner.status(p.id) == {"state": "running"}
    runner.stop(p.id, timeout=0.5)
    assert sleeper.wait(10) is not None
    assert runner.status(p.id) == {"state": "stopped"}


def test_a_profile_that_is_still_starting_is_not_stopped_with_the_app(profile):
    """The lock names the app itself until the profile's process exists."""
    store, p = profile
    runner = Runner(store)
    runner._reserve(p.id)
    runner.stop(p.id, timeout=0.5)
    assert runner.status(p.id) == {"state": "starting"}


@pytest.mark.parametrize("apps", [1, 2])
def test_two_starts_at_once_make_one_process(profile, monkeypatch, apps):
    store, p = profile
    made, refused = [], []

    def slow(*args, **kwargs):
        time.sleep(0.3)  # both callers are past the check by now, if there is a gap
        made.append(_sleeper())
        return made[-1]

    monkeypatch.setattr(runner_module.subprocess, "Popen", slow)
    runners = [Runner(store) for _ in range(apps)]
    gate = threading.Barrier(2)

    def start(runner):
        gate.wait()
        try:
            runner.start(p.id, timeout=1)
        except RuntimeError as exc:
            refused.append(str(exc))

    threads = [threading.Thread(target=start, args=(runners[i % apps],)) for i in range(2)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        for proc in made:
            proc.kill()
    assert len(made) == 1
    assert refused == ["the profile is already running"]


def test_a_start_that_never_got_a_process_can_be_repeated(profile, monkeypatch):
    store, _ = profile
    p = store.add(Profile(name="nm", proxy_kind="nodemaven"))
    monkeypatch.delenv("NODEMAVEN_LOGIN", raising=False)
    monkeypatch.delenv("NODEMAVEN_PASSWORD", raising=False)
    runner = Runner(store)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="no NodeMaven proxy login"):
            runner.start(p.id)


def test_a_start_that_came_while_a_stale_lock_was_looked_at_keeps_its_lock(profile, monkeypatch):
    store, p = profile
    _left_behind(store, p.id, {"pid": 1, "born": "another start"})
    slow, fast = Runner(store), Runner(store)
    look = slow._owner

    def then_the_other_starts(lock):
        owner = look(lock)
        if not owner:
            monkeypatch.setattr(slow, "_owner", look)
            fast._reserve(p.id)
            (store.profile_dir(p.id) / "status.json").write_text('{"state": "running"}')
        return owner

    monkeypatch.setattr(slow, "_owner", then_the_other_starts)
    assert slow.status(p.id) == {"state": "running"}
    assert (store.profile_dir(p.id) / "running.lock").exists()
    with pytest.raises(RuntimeError, match="already running"):
        slow._reserve(p.id)


def test_a_lock_being_written_does_not_look_left_behind(profile, monkeypatch, sleeper):
    store, p = profile
    mine, other = Runner(store), Runner(store)
    lock = store.profile_dir(p.id) / "running.lock"
    write, seen = type(lock).write_text, []

    def half(self, text, **kw):
        if self != lock:
            return write(self, text, **kw)
        write(self, "", **kw)
        looker = threading.Thread(target=lambda: seen.append(other.status(p.id)["state"]))
        looker.start()
        looker.join(0.5)
        write(self, text, **kw)
        monkeypatch.setattr(type(lock), "write_text", write)
        monkeypatch.setattr(mine, "stop", lambda _: looker.join())

    mine._reserve(p.id)
    monkeypatch.setattr(mine, "_spawn", lambda *_: sleeper)
    monkeypatch.setattr(type(lock), "write_text", half)
    mine._start(p.id, 0.1, False)
    assert seen == ["starting"] and lock.exists()
