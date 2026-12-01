"""`stealthmaven check`: reading the detectors' pages and judging them, offline."""

from stealthmaven import check
from stealthmaven.geo import Exit
from stealthmaven.identity import build

DBI_BOT = """Are you a bot?
You are a bot!
{
  "isBot": true,
  "details": {
    "hasBotUserAgent": false,
    "hasInconsistentTimingResolution": true,
    "isAutomatedWithCDP": false
  }
}"""


def _ident():
    return build(Exit(ip="8.8.8.8", country="DE", timezone="Europe/Berlin"))


def test_dbi_human_and_bot_with_the_flags_it_names():
    assert check.dbi("Are you a bot?\nYou are human!") == ("human", [])
    assert check.dbi(DBI_BOT) == ("bot", ["hasInconsistentTimingResolution"])
    assert check.judge_dbi(DBI_BOT).status == check.FAIL
    assert "hasInconsistentTimingResolution" in check.judge_dbi(DBI_BOT).detail
    assert check.judge_dbi("loading").status == check.UNKNOWN


def test_browserscan_verdicts():
    assert check.browserscan("Test Results: Normal") == "normal"
    assert check.judge_browserscan("Test Result: Robot").status == check.FAIL
    assert check.judge_browserscan("").status == check.UNKNOWN


def test_creepjs_percentages_and_the_desktop_baseline():
    text = "chromium: true\n25% like headless: abc\n0% headless: def\n0% stealth: ghi"
    assert check.creepjs(text) == {"headless": 0.0, "like_headless": 25.0, "stealth": 0.0}
    rows = {r.name: r for r in check.judge_creepjs(text)}
    assert rows["creepjs headless"].status == check.OK
    assert rows["creepjs like-headless"].status == check.INFO
    over = {r.name: r for r in check.judge_creepjs(text.replace("25%", "44%"))}
    assert over["creepjs like-headless"].status == check.WARN
    assert check.judge_creepjs("nothing")[0].status == check.UNKNOWN


def test_sannysoft_counts_only_rows_the_page_marks_failed():
    rows = [
        {"name": "WebDriver", "value": "missing (passed)", "cls": "passed"},
        {"name": "Chrome", "value": "present (failed)", "cls": "failed"},
        {"name": "Chrome", "value": "present (failed)", "cls": "failed"},
        {"name": "navigator.cookieEnabled", "value": "true", "cls": ""},
        {"name": "Plugins", "value": "5", "cls": ""},
    ]
    assert check.sannysoft_failed(rows) == ["Chrome"]
    assert check.judge_sannysoft(rows).status == check.FAIL
    assert check.judge_sannysoft(rows[3:]).status == check.OK
    assert check.judge_sannysoft([]).status == check.UNKNOWN


def _cand(addr, kind="srflx"):
    return f"candidate:1 1 udp 1 {addr} 5000 typ {kind}"


def test_webrtc_only_an_address_other_than_the_exit_is_a_leak():
    exit_ip = "8.8.8.8"
    assert check.webrtc_leak([], exit_ip) is False
    assert (
        check.webrtc_leak([_cand("abcd-1234.local", "host"), _cand("192.168.1.5", "host")], exit_ip)
        is False
    )
    assert check.webrtc_leak([_cand(exit_ip)], exit_ip) is False
    assert check.webrtc_leak([_cand("9.9.9.9")], exit_ip) is True
    assert check.webrtc_leak([_cand("9.9.9.9")], None) is None
    for local in ("fe80::1", "fd12:3456::1", "100.64.0.9", "10.1.2.3"):
        assert check.webrtc_leak([_cand(local)], exit_ip) is False


def test_the_local_page_is_judged_against_the_exit_without_printing_an_address():
    ident = _ident()
    seen = {"tz": "Europe/Berlin", "languages": ident.languages, "screen": [1920, 1080, 1920, 1040],
            "headlessUa": False, "candidates": [_cand("9.9.9.9")]}  # fmt: skip
    rows = {r.name: r for r in check.judge_local(seen, ident)}
    assert rows["timezone"].status == check.OK
    assert rows["languages"].status == check.OK
    assert rows["webrtc"].status == check.FAIL
    assert rows["screen"].status == check.OK
    assert rows["user agent"].status == check.OK
    assert "client hints" not in rows  # no userAgentData (Firefox): no row
    assert not any("9.9.9.9" in r.detail or "8.8.8.8" in r.detail for r in rows.values())

    seen.update(
        tz="America/New_York", screen=[1024, 768, 1024, 768], headlessUa=True, candidates=[]
    )
    rows = {r.name: r for r in check.judge_local(seen, ident)}
    assert rows["timezone"].status == check.FAIL
    assert rows["screen"].status == check.WARN
    assert rows["user agent"].status == check.FAIL
    assert rows["webrtc"].status == check.OK


_HINTS = {"platformVersion": "10.0.0", "fullVersionList": [{"brand": "Chromium", "version": "1"}]}
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/156.0.0.0 Safari/537.36"


def _contexts(**over):
    seen = {
        "ua": _UA,
        "languages": ["de-DE", "de", "en-US", "en"],
        "hints": dict(_HINTS),
        "worker": {"ua": _UA, "hints": dict(_HINTS)},
        "sw": {"ua": _UA},
        "bare": [],
    }
    seen.update(over)
    return seen


def _rows(seen, header="de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7"):
    return {r.name: r for r in check.judge_contexts(seen, header)}


def test_the_local_contexts_pass_on_a_clean_identity():
    rows = _rows(_contexts())
    assert {n: r.status for n, r in rows.items()} == {
        "workers": check.OK, "client hints": check.OK,
        "accept-language": check.OK, "webrtc policy": check.OK,
    }  # fmt: skip


def test_each_local_defect_fails_its_row():
    bad_sw = _contexts(sw={"ua": _UA.replace("Chrome/", "HeadlessChrome/")})
    assert _rows(bad_sw)["workers"].status == check.FAIL
    assert "service worker" in _rows(bad_sw)["workers"].detail
    short = _contexts(hints={"platformVersion": "10.0", "fullVersionList": [{"b": 1}]})
    assert _rows(short)["client hints"].status == check.FAIL
    empty = _contexts(worker={"ua": _UA, "hints": {"platformVersion": "", "fullVersionList": []}})
    assert _rows(empty)["client hints"].status == check.FAIL
    assert check.platform_version_ok("", "Linux") and not check.platform_version_ok("", "Windows")
    assert not check.platform_version_ok("10.0", "Windows")
    assert _rows(_contexts(), "en-US,en;q=0.9")["accept-language"].status == check.FAIL
    assert _rows(_contexts(bare=[_bare("10.0.0.5")]))["webrtc policy"].status == check.FAIL
    assert _rows(_contexts(sw=None))["workers"].status == check.UNKNOWN


def test_firefox_has_no_client_hints_row():
    assert "client hints" not in _rows(_contexts(hints=None, worker={"ua": _UA, "hints": None}))


def test_failed_and_render():
    rows = [check.Result("a", check.OK, "x"), check.Result("bb", check.WARN, "y")]
    assert not check.failed(rows)
    assert check.failed(rows + [check.Result("c", check.FAIL, "z")])
    assert check.render(rows).splitlines()[1].startswith("bb  warn")
    assert check.render(rows).splitlines()[-1] == "1 ok, 1 warn"
    assert "\033[33m" in check.render(rows, color=True)
    assert "\033[" not in check.render(rows)
    assert '"status": "ok"' in check.to_json(rows)


def _bare(addr):
    return f"candidate:1 1 udp 2113937151 {addr} 54321 typ host generation 0"


def test_bare_candidates_tell_an_address_from_an_mdns_name():
    assert check.judge_bare_candidates([]).status == check.OK
    mdns = check.judge_bare_candidates([_bare("0f6a1b2c-1111-2222-3333-444455556666.local")])
    assert mdns.status == check.INFO
    leak = check.judge_bare_candidates([_bare("192.168.1.20"), _bare("x.local")])
    assert leak.status == check.FAIL and "192.168" not in leak.detail
    assert check.judge_bare_candidates(None).status == check.INFO


def test_firefox_is_not_failed_for_chrome_only_sannysoft_rows():
    rows = [{"name": "Chrome (New)", "value": "missing", "cls": "failed"},
            {"name": "WebGL Vendor", "value": "x", "cls": "failed"},
            {"name": "User Agent", "value": "y", "cls": "passed"}]  # fmt: skip
    chrome = check.judge_sannysoft(rows)
    assert chrome.status == check.FAIL and "Chrome (New)" in chrome.detail
    firefox = check.judge_sannysoft(rows, firefox=True)
    assert firefox.status == check.FAIL and "Chrome (New)" not in firefox.detail
    rows[1]["cls"] = "passed"
    assert check.judge_sannysoft(rows, firefox=True).status == check.OK
