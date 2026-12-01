"""The screen given where there is no desktop: choosing it. The real browser is in
test_browser_local.py."""

import sys

import pytest

from stealthmaven import launch, screen


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, None),
        ((1600, 900), (1600, 900)),
        ("1366x768", (1366, 768)),
        (" 2560 X 1440 ", (2560, 1440)),
    ],
)
def test_screen_values_are_parsed(value, expected):
    assert screen.parse(value) == expected


@pytest.mark.parametrize("value", ["big", "1920", "100x100", (9000, 1080), "auto"])
def test_bad_screen_values_are_refused(value):
    with pytest.raises(ValueError):
        screen.parse(value)


@pytest.mark.parametrize(
    "desktop, headless, expected",
    [(True, False, None), (False, False, screen.DEFAULT), (True, True, screen.DEFAULT)],
)
def test_auto_gives_a_screen_only_without_a_desktop_or_when_headless(
    monkeypatch, desktop, headless, expected
):
    monkeypatch.setattr(screen, "has_desktop", lambda: desktop)
    assert screen.resolve("auto", headless) == expected


def test_none_never_gives_a_screen(monkeypatch):
    monkeypatch.setattr(screen, "has_desktop", lambda: False)
    assert screen.resolve(None, True) is None


def test_switches_give_a_work_area_and_a_matching_window():
    info, window = screen.switches((1600, 900))
    assert info == f"--screen-info={{0,0 1600x900 workAreaBottom={screen.TASKBAR}}}"
    assert window == f"--window-size=1600,{900 - screen.TASKBAR}"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"engine": "camoufox", "screen": (1600, 900)},
        {"screen": (1600, 900), "args": ["--window-size=800,600"]},
        {"args": ["--user-agent=x"]},
        {"args": ["--screen-info={0,0 800x600}"]},
    ],
)
def test_conflicting_screen_options_are_refused_before_anything_starts(kwargs):
    with pytest.raises(ValueError):
        launch(lookup=False, **kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"engine": "camoufox", "cdp_port": 0},
        {"args": ["--remote-debugging-port=9222"]},
    ],
)
def test_cdp_options_that_cannot_work_are_refused_before_anything_starts(kwargs):
    with pytest.raises(ValueError):
        launch(lookup=False, **kwargs)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sessions")
def test_this_windows_session_is_read_and_session_0_means_no_desktop():
    session = screen._windows_session()
    assert session is not None
    # Services and SYSTEM tasks (and some CI runners) run in session 0.
    assert screen.has_desktop() == (session != 0)


def test_a_virtual_x_server_is_not_a_desktop(tmp_path, monkeypatch):
    for pid, name in (("12", "bash"), ("345", "Xvfb")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "comm").write_text(name + "\n")
    assert screen._virtual_x_server_running(tmp_path)
    (tmp_path / "345" / "comm").write_text("Xorg\n")
    assert not screen._virtual_x_server_running(tmp_path)
