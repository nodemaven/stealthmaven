"""The NodeMaven name where only the person at the screen sees it."""

from stealthmaven import brand
from stealthmaven.browser import THEME_COLOR, theme_prefs
from stealthmaven.geo import Exit
from stealthmaven.identity import build


def test_the_start_page_shows_the_identity_escaped_and_never_the_address():
    ident = build(Exit(ip="8.8.8.8", country="DE", timezone="Europe/Berlin", city="<b>Berlin</b>"))
    page = brand.start_page(ident, "NodeMaven gateway (country=de, sticky)", (1920, 1080))
    assert "Europe/Berlin" in page and "de-DE, de, en-US, en" in page
    assert "&lt;b&gt;Berlin&lt;/b&gt;" in page and "<b>Berlin</b>" not in page
    assert "8.8.8.8" not in page
    assert "<script" not in page.lower()
    assert brand.MARK_SVG.startswith("<svg")


def test_the_theme_is_nodemaven_blue_as_chrome_stores_it():
    stored = theme_prefs()["browser"]["theme"]["user_color"]
    assert stored < 0 and stored + (1 << 32) == THEME_COLOR


def test_banner_and_signup_link():
    assert brand.banner().startswith("stealthmaven ") and brand.banner().endswith("by NodeMaven")
    assert "utm_campaign=stealthmaven" in brand.signup()
