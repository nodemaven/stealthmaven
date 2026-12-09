"""`stealthmaven check`: what public bot detectors say about this identity.

Opens, in one browser with the identity `launch()` gave it:

- a page served from 127.0.0.1 by this process, with a worker and a service worker:
  the User-Agent in all three, the client hints, the Accept-Language header against
  `navigator.languages`, and whether WebRTC offers a candidate with no proxy in the
  way (it should offer none);
- a page on example.com, where the browser's own timezone, languages, screen and
  WebRTC candidates are compared with the exit;
- deviceandbrowserinfo.com/are_you_a_bot: its human/bot verdict and the signals
  behind it;
- browserscan.net/bot-detection: its verdict;
- CreepJS: its headless, like-headless and stealth percentages;
- bot.sannysoft.com: the rows the page itself marks as failed.

Nothing is submitted anywhere, and no address is printed: the WebRTC check reports
whether a candidate carries an address other than the exit's, not the address.
"""

from __future__ import annotations

import ipaddress
import json
import re
import threading
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OK, WARN, FAIL, INFO, UNKNOWN = "ok", "warn", "fail", "info", "unknown"

#: CreepJS counts 16 "like headless" signals; 3 of them test Android-only APIs, so a
#: desktop Chrome with nothing wrong reads 19 %, and a light colour scheme adds one.
LIKE_HEADLESS_DESKTOP = 25.0


@dataclass
class Result:
    name: str
    status: str
    detail: str


LOCAL = """async () => {
  const out = {tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
               languages: Array.from(navigator.languages || []),
               screen: [screen.width, screen.height, screen.availWidth, screen.availHeight],
               headlessUa: /Headless/.test(navigator.userAgent), candidates: []};
  try {
    const pc = new RTCPeerConnection({iceServers: [{urls: 'stun:stun.l.google.com:19302'}]});
    pc.createDataChannel('x');
    pc.onicecandidate = e => { if (e.candidate) out.candidates.push(e.candidate.candidate); };
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise(r => setTimeout(r, 4000)); pc.close();
  } catch (e) { out.webrtcError = String(e).slice(0, 80); }
  return out; }"""

#: The local page: User-Agent and client hints in the page, a worker and a service
#: worker, and WebRTC with no ICE server, where a working policy offers nothing.
CONTEXTS_PAGE = b"""<!doctype html><title>stealthmaven check</title><script>
(async () => {
  const res = {ua: navigator.userAgent, languages: Array.from(navigator.languages || [])};
  res.hints = navigator.userAgentData ? await navigator.userAgentData
    .getHighEntropyValues(['platformVersion', 'fullVersionList']) : null;
  try {
    const w = new Worker('w.js');
    res.worker = await new Promise(r => {
      w.onmessage = e => r(e.data); setTimeout(() => r(null), 5000); });
  } catch (e) { res.worker = null; }
  try {
    const reg = await navigator.serviceWorker.register('sw.js');
    await navigator.serviceWorker.ready;
    res.sw = await new Promise(r => {
      navigator.serviceWorker.onmessage = e => r(e.data);
      (reg.active || reg.installing || reg.waiting).postMessage('q');
      setTimeout(() => r(null), 5000); });
  } catch (e) { res.sw = null; }
  res.bare = [];
  try {
    const pc = new RTCPeerConnection({iceServers: []});
    pc.createDataChannel('x');
    pc.onicecandidate = e => {
      if (e.candidate && e.candidate.candidate) res.bare.push(e.candidate.candidate); };
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise(r => setTimeout(r, 2000)); pc.close();
  } catch (e) { res.bare = null; }
  document.documentElement.dataset.res = JSON.stringify(res);
})();
</script>"""
CONTEXTS_WORKER = b"""(async () => { postMessage({ua: navigator.userAgent, hints:
  navigator.userAgentData ? await navigator.userAgentData.getHighEntropyValues(
  ['platformVersion', 'fullVersionList']) : null}); })();"""
CONTEXTS_SW = b"""self.addEventListener('message', async () => {
  for (const c of await self.clients.matchAll({includeUncontrolled: true}))
    c.postMessage({ua: navigator.userAgent}); });"""

TEXT = "() => document.body ? document.body.innerText : ''"

SANNY = """() => { const out = []; document.querySelectorAll('tr').forEach(tr => {
  const c = tr.querySelectorAll('td, th'); if (c.length < 2) return;
  const name = (c[0].innerText || '').trim(); if (!name) return;
  out.push({name: name.slice(0, 40), value: (c[1].innerText || '').trim().slice(0, 40),
            cls: (c[1].className || '').trim().slice(0, 24)}); }); return out; }"""

# -- reading what a page says ---------------------------------------------------------------


def dbi(text: str) -> tuple[str | None, list[str]]:
    """The verdict and the detection signals the page reports as true."""
    low = text.lower()
    verdict = "human" if "you are human" in low else "bot" if "you are a bot" in low else None
    flags = re.findall(r'"(\w+)":\s*true', text)
    return verdict, [f for f in flags if f != "isBot"]


def browserscan(text: str) -> str | None:
    m = re.search(r"Test Results?:\s*(Normal|Robot|Bot|Abnormal)", text, re.I)
    return m.group(1).lower() if m else None


def creepjs(text: str) -> dict[str, float | None]:
    def num(label):
        m = re.search(rf"(\d+(?:\.\d+)?)%\s*{label}", text, re.I)
        return float(m.group(1)) if m else None

    return {"headless": num("headless"), "like_headless": num("like headless"),
            "stealth": num("stealth")}  # fmt: skip


def sannysoft_failed(rows: list[dict]) -> list[str]:
    """Rows the page itself marks failed. Rows without a pass/fail class are values
    to read (cookieEnabled "true" among them), not verdicts."""
    out = []
    for row in rows:
        if "fail" in (row["cls"] or "").lower() and row["name"] not in out:
            out.append(row["name"])
    return out


def _routable(addr: str) -> bool:
    """A globally routable address: not mDNS, private, link-local, CGNAT or loopback."""
    try:
        return ipaddress.ip_address(addr).is_global
    except ValueError:  # an mDNS name (<uuid>.local) or nothing
        return False


def webrtc_leak(candidates: list[str], exit_ip: str | None) -> bool | None:
    """True if a candidate carries a public address that is not the exit's."""
    public = []
    for cand in candidates:
        parts = cand.split()
        addr = parts[4] if len(parts) > 4 else ""
        if not _routable(addr):
            continue
        public.append(addr)
    if not public:
        return False
    if exit_ip is None:
        return None
    return any(a != exit_ip for a in public)


# -- judging --------------------------------------------------------------------------------


def judge_local(seen: dict, ident) -> list[Result]:
    out = []
    exit_tz = ident.exit.timezone if ident.exit else None
    if exit_tz:
        out.append(Result("timezone", OK if seen["tz"] == exit_tz else FAIL,
                          f"{seen['tz']}, exit {exit_tz}"))  # fmt: skip
    else:
        out.append(Result("timezone", UNKNOWN, f"{seen['tz']}, exit not looked up"))
    want = list(ident.languages)
    out.append(Result("languages", OK if seen["languages"] == want else FAIL,
                      ",".join(seen["languages"])))  # fmt: skip
    leak = webrtc_leak(seen["candidates"], ident.exit.ip if ident.exit else None)
    if "webrtcError" in seen:
        out.append(Result("webrtc", INFO, "WebRTC unavailable"))
    elif leak is None:
        out.append(Result("webrtc", UNKNOWN, "public candidates, exit not looked up"))
    else:
        detail = "an address other than the exit's" if leak else "no other address"
        out.append(Result("webrtc", FAIL if leak else OK, detail))
    w, h, aw, ah = seen["screen"]
    if (w, h) == (aw, ah):
        out.append(Result("screen", WARN, f"{w}x{h}, work area is the whole screen"))
    else:
        out.append(Result("screen", OK, f"{w}x{h}, work area {aw}x{ah}"))
    out.append(Result("user agent", FAIL if seen["headlessUa"] else OK,
                      "says Headless" if seen["headlessUa"] else "no Headless"))  # fmt: skip
    return out


def header_languages(header: str) -> list[str]:
    """`de-DE,de;q=0.9,en;q=0.8` -> de-DE, de, en."""
    return [part.split(";")[0].strip() for part in header.split(",") if part.strip()]


def platform_version_ok(version, platform=None) -> bool:
    """Chrome on Windows and macOS sends three numbers ("10.0.0" on Windows 10);
    "10.0" or nothing there is a value only an override produces. Chrome on Linux
    sends an empty string."""
    if platform == "Linux" and (version or "") == "":
        return True
    return bool(re.fullmatch(r"\d+\.\d+\.\d+", version or ""))


def judge_contexts(seen: dict, accept_language: str | None) -> list[Result]:
    out = []
    worker, sw = seen.get("worker"), seen.get("sw")
    agents = (("page", seen.get("ua")), ("worker", (worker or {}).get("ua")),
              ("service worker", (sw or {}).get("ua")))  # fmt: skip
    headless = [name for name, ua in agents if ua and "Headless" in ua]
    if headless:
        out.append(Result("workers", FAIL, "Headless in the " + ", ".join(headless)))
    elif worker is None or sw is None:
        missing = [n for n, v in (("worker", worker), ("service worker", sw)) if v is None]
        out.append(Result("workers", UNKNOWN, "no answer from the " + " and ".join(missing)))
    else:
        out.append(Result("workers", OK, "no Headless in page, worker or service worker"))
    hints = [h for h in (seen.get("hints"), (worker or {}).get("hints")) if h]
    if hints:
        bad = [h.get("platformVersion") for h in hints
               if not platform_version_ok(h.get("platformVersion"), h.get("platform"))]  # fmt: skip
        empty = any(not h.get("fullVersionList") for h in hints)
        if bad or empty:
            detail = [f"platformVersion {bad[0]!r}"] if bad else []
            detail += ["fullVersionList empty"] if empty else []
            out.append(Result("client hints", FAIL, ", ".join(detail)))
        else:
            first = hints[0]
            out.append(Result("client hints", OK, f"platformVersion {first['platformVersion']}, "
                              f"{len(first['fullVersionList'])} brands"))  # fmt: skip
    if accept_language is not None:
        same = header_languages(accept_language) == seen.get("languages")
        out.append(Result("accept-language", OK if same else FAIL,
                          "header matches navigator.languages" if same
                          else "header and navigator.languages differ"))  # fmt: skip
    out.append(judge_bare_candidates(seen.get("bare")))
    return out


def judge_bare_candidates(candidates) -> Result:
    """WebRTC with no ICE server. A candidate with an address (public or private)
    shows this machine's network; an mDNS name (<uuid>.local) shows nothing, but it
    is still a candidate outside the proxy. The address is never printed."""
    if candidates is None:
        return Result("webrtc policy", INFO, "WebRTC unavailable")
    if not candidates:
        return Result("webrtc policy", OK, "no candidate outside the proxy")
    addresses = 0
    for cand in candidates:
        parts = cand.split()
        addr = parts[4] if len(parts) > 4 else ""
        try:
            ipaddress.ip_address(addr.strip("[]"))
            addresses += 1
        except ValueError:
            pass  # an mDNS name
    if addresses:
        return Result("webrtc policy", FAIL, f"{addresses} candidates with a local address")
    return Result("webrtc policy", INFO,
                  f"{len(candidates)} mDNS candidates outside the proxy, no address")  # fmt: skip


def judge_dbi(text: str) -> Result:
    verdict, flags = dbi(text)
    if verdict == "human":
        return Result("deviceandbrowserinfo", OK, "human")
    if verdict == "bot":
        return Result("deviceandbrowserinfo", FAIL, "bot: " + (", ".join(flags) or "no flag named"))
    return Result("deviceandbrowserinfo", UNKNOWN, "no verdict on the page")


def judge_browserscan(text: str) -> Result:
    verdict = browserscan(text)
    if verdict is None:
        return Result("browserscan", UNKNOWN, "no verdict on the page")
    return Result("browserscan", OK if verdict == "normal" else FAIL, verdict)


def judge_creepjs(text: str) -> list[Result]:
    c = creepjs(text)
    if c["headless"] is None and c["like_headless"] is None:
        return [Result("creepjs", UNKNOWN, "no percentages on the page")]
    out = [Result("creepjs headless", FAIL if (c["headless"] or 0) > 0 else OK,
                  f"{c['headless']:.0f}%" if c["headless"] is not None else "?")]  # fmt: skip
    like = c["like_headless"]
    if like is not None:
        status = WARN if like > LIKE_HEADLESS_DESKTOP else INFO
        out.append(Result("creepjs like-headless", status,
                          f"{like:.0f}% (a desktop Chrome reads 19-25%)"))  # fmt: skip
    if c["stealth"]:
        out.append(Result("creepjs stealth", WARN, f"{c['stealth']:.0f}%"))
    return out


#: sannysoft rows that test for Chrome itself; Firefox fails them by being Firefox.
CHROME_ONLY_ROWS = ("Chrome (New)", "Chrome(New)", "Chrome (Old)", "Chrome(Old)")


def judge_sannysoft(rows: list[dict], firefox: bool = False) -> Result:
    if not rows:
        return Result("sannysoft", UNKNOWN, "no table on the page")
    failed = sannysoft_failed(rows)
    if firefox:
        failed = [f for f in failed if " ".join(f.split()) not in CHROME_ONLY_ROWS]
    if failed:
        return Result(
            "sannysoft", FAIL, f"{len(failed)} of {len(rows)} failed: " + ", ".join(failed[:6])
        )
    return Result("sannysoft", OK, f"{len(rows)} rows, none failed")


# -- running --------------------------------------------------------------------------------


def _goto(page, url: str) -> None:
    # The document is enough: these pages keep loading ads long after their verdict.
    page.goto(url, timeout=60000, wait_until="domcontentloaded")


def evaluate_within(page, fn: str, timeout_ms: int = 30000):
    """`page.evaluate(fn)` that gives up after `timeout_ms`.

    `page.evaluate` has no timeout, and on a page whose document never arrived it waits
    for an execution context that never comes. `wait_for_function` carries a timeout
    the driver enforces; the predicate wraps the result so it is always truthy.
    """
    handle = page.wait_for_function(
        f"async () => JSON.stringify({{v: await ({fn})()}})", timeout=timeout_ms, polling=100
    )
    return json.loads(handle.json_value()).get("v")  # undefined drops the key


def _read(page, url: str, settle_ms: int, ready, extra_s: int = 20) -> str:
    _goto(page, url)
    page.wait_for_timeout(settle_ms)
    text, waited = evaluate_within(page, TEXT) or "", 0
    while not ready(text) and waited < extra_s:
        page.wait_for_timeout(2000)
        waited += 2
        text = evaluate_within(page, TEXT) or ""
    return text


class _Local(BaseHTTPRequestHandler):
    seen_language: str | None = None

    def do_GET(self):  # noqa: N802 - http.server's name
        path = self.path.split("?")[0]
        if path == "/":
            type(self).seen_language = self.headers.get("Accept-Language")
        body, kind = {"/w.js": (CONTEXTS_WORKER, "text/javascript"),
                      "/sw.js": (CONTEXTS_SW, "text/javascript")}.get(
                          path, (CONTEXTS_PAGE, "text/html"))  # fmt: skip
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _contexts(page) -> list[Result]:
    """The local page on 127.0.0.1, which the proxy never sees (loopback is bypassed)."""
    handler = type("_Handler", (_Local,), {})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        page.goto(f"http://127.0.0.1:{server.server_address[1]}/", timeout=30000)
        page.wait_for_function("document.documentElement.dataset.res", timeout=30000)
        seen = json.loads(evaluate_within(page, "() => document.documentElement.dataset.res"))
    finally:
        server.shutdown()
    return judge_contexts(seen, handler.seen_language)


def run(browser, progress=None) -> list[Result]:
    """Every check, in order; a page that cannot be reached becomes an `unknown` row."""
    say = progress or (lambda name: None)
    page = browser.pages[0] if browser.pages else browser.new_page()
    ident = browser.identity
    results: list[Result] = []

    def step(name, fn):
        say(name)
        try:
            got = fn()
            results.extend(got if isinstance(got, list) else [got])
        except Exception as exc:  # noqa: BLE001 - a page that does not answer is a result
            results.append(Result(name, UNKNOWN, f"{type(exc).__name__}: {str(exc)[:80]}"))

    step("contexts", lambda: _contexts(page))

    def local():
        _goto(page, "https://www.example.com/")
        return judge_local(evaluate_within(page, LOCAL), ident)

    step("identity", local)
    step(
        "deviceandbrowserinfo",
        lambda: judge_dbi(
            _read(
                page, "https://deviceandbrowserinfo.com/are_you_a_bot", 12000, lambda t: dbi(t)[0]
            )
        ),
    )
    step(
        "browserscan",
        lambda: judge_browserscan(
            _read(page, "https://www.browserscan.net/bot-detection", 15000, browserscan)
        ),
    )
    step("creepjs", lambda: judge_creepjs(_read(
        page, "https://abrahamjuliot.github.io/creepjs/", 25000,
        lambda t: creepjs(t)["like_headless"] is not None)))  # fmt: skip

    def sanny():
        _goto(page, "https://bot.sannysoft.com/")
        page.wait_for_timeout(8000)
        firefox = "Firefox/" in (evaluate_within(page, "() => navigator.userAgent") or "")
        return judge_sannysoft(evaluate_within(page, SANNY), firefox)

    step("sannysoft", sanny)
    return results


def failed(results: list[Result]) -> bool:
    return any(r.status == FAIL for r in results)


_COLORS = {OK: "32", WARN: "33", FAIL: "31", INFO: "36", UNKNOWN: "2"}


def render(results: list[Result], color: bool = False) -> str:
    """One line per check and a count at the end; ANSI colour for a terminal."""
    width = max(len(r.name) for r in results)

    def status(s):
        cell = f"{s:<7}"
        return f"\033[{_COLORS[s]}m{cell}\033[0m" if color else cell

    lines = [f"{r.name:<{width}}  {status(r.status)}  {r.detail}" for r in results]
    counts = {s: sum(r.status == s for r in results) for s in (OK, WARN, FAIL, UNKNOWN)}
    lines.append("")
    lines.append(", ".join(f"{n} {s}" for s, n in counts.items() if n))
    return "\n".join(lines)


def color_ok(stream) -> bool:
    """Colour only on an interactive terminal that renders ANSI."""
    import os
    import sys

    if not getattr(stream, "isatty", lambda: False)() or os.environ.get("NO_COLOR"):
        return False
    if sys.platform != "win32":
        return True
    try:  # turn on VT processing for the classic Windows console
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            return bool(kernel.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError):
        pass
    return bool(os.environ.get("WT_SESSION") or os.environ.get("TERM"))


def to_json(results: list[Result]) -> str:
    return json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2)
