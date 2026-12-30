"""The speech-voices extension: what it declares and how it joins the switches."""

import json
import time
import warnings
from types import SimpleNamespace

import pytest
from patchright.sync_api import TimeoutError

from stealthmaven import browser

MANIFEST = json.loads((browser.VOICES_EXTENSION / "manifest.json").read_text(encoding="ascii"))


def test_the_extension_declares_chromes_google_voices_as_network_voices():
    voices = MANIFEST["tts_engine"]["voices"]
    assert len(voices) == 19
    assert voices[1] == {
        "voice_name": "Google US English",
        "lang": "en-US",
        "remote": True,
        "event_types": ["start", "end", "error"],
    }
    assert all(v["voice_name"].startswith("Google") and v["remote"] for v in voices)
    # ttsEngine declares the voices; tts lets launch() ask the browser, from the
    # extension's worker, whether it lists them yet (browser.wait_for_voices).
    assert MANIFEST["permissions"] == ["ttsEngine", "tts"]
    assert (browser.VOICES_EXTENSION / MANIFEST["background"]["service_worker"]).is_file()


def test_the_extension_is_loaded_and_nothing_else_is_allowed():
    path = str(browser.VOICES_EXTENSION)
    assert browser.with_voices(["--lang=en-US"]) == [
        "--lang=en-US",
        f"--disable-extensions-except={path}",
        f"--load-extension={path}",
    ]


def test_extensions_the_caller_loads_are_kept_in_one_switch():
    path = str(browser.VOICES_EXTENSION)
    out = browser.with_voices(["--load-extension=C:/a,C:/b", "--disable-extensions-except=C:/a"])
    assert out == [
        f"--disable-extensions-except={path},C:/a,C:/b",
        f"--load-extension={path},C:/a,C:/b",
    ]


def test_only_the_bundled_chromium_and_its_headless_channel_get_the_voices():
    assert browser.wants_voices(None)
    assert browser.wants_voices("chromium")
    for branded in ("chrome", "chrome-beta", "chrome-canary", "msedge", "msedge-dev"):
        assert not browser.wants_voices(branded)


class Context:
    """A browser that lists the extension's worker at the third look, and never says so."""

    def __init__(self, url, looks=3):
        self.url, self.looks, self.asked, self.waits = url, looks, 0, []

    @property
    def service_workers(self):
        self.looks -= 1
        other = SimpleNamespace(url="chrome-extension://another/worker.js")
        return [other, self] if self.looks < 0 else [other]

    def wait_for_event(self, name, predicate, timeout):
        assert name == "serviceworker"
        self.waits.append(timeout)
        time.sleep(0.01)
        raise TimeoutError(f"Timeout {timeout}ms exceeded")

    def evaluate(self, script):
        self.asked += 1
        return 0 if self.asked < 3 else 19


def test_a_worker_that_is_not_announced_is_found_all_the_same():
    context = Context("chrome-extension://ours/engine.js")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        browser.wait_for_voices(context, timeout=5)
    assert context.asked == 3


def test_a_launch_does_not_wait_for_the_voices_for_ever():
    context = Context("chrome-extension://ours/engine.js", looks=10**6)
    with pytest.warns(UserWarning, match="not listed within"):
        browser.wait_for_voices(context, timeout=0.2)
    assert context.asked == 0
    # No single wait goes past the end, and none is 0, which would have no end.
    assert context.waits and all(1 <= w < 201 for w in context.waits)
