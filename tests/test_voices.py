"""The speech-voices extension: what it declares and how it joins the switches."""

import json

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
