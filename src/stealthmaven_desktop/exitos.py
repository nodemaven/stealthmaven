"""Which operating system the exit of a proxy runs, as a site can tell.

The first packet of a TCP connection shows the system that sent it. Through a proxy
that is the exit device, whatever the browser says, so it cannot be set, only chosen:
other sessions are tried until one exits through the system asked for. Only the far end
of a connection sees the packet, so a public service that repeats it is asked.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

CHECK_URL = "https://tls.peet.ws/api/all"
READ_TIMEOUT = 10.0
MAX_TRIES = 80
SEARCH_SECONDS = 60.0
PARALLEL = 4

#: What a profile can ask for. Android is a Linux, and the two look alike from outside.
NAMES = {"windows": "Windows", "linux": "Android or Linux"}
_ALL_NAMES = {**NAMES, "apple": "Apple", "other": "another system"}

_WINDOWS = ["mss", "nop", "wscale"]
_LINUX = ["mss", "sackOK", "timestamp"]
_APPLE = ["mss", "nop", "wscale", "nop", "nop", "timestamp", "sackOK"]


def name(system: str) -> str:
    return _ALL_NAMES[system]


def guess(ttl: int, options: list[str]) -> str:
    """The system behind a first packet. Systems start the TTL at 64 or 128 and every
    router takes one off, and each lists the TCP options in an order of its own. The two
    have to agree."""
    if 64 < ttl <= 128 and options[:3] == _WINDOWS:
        return "windows"
    if 0 < ttl <= 64 and options[:3] == _LINUX:
        return "linux"
    if 0 < ttl <= 64 and options[:7] == _APPLE:
        return "apple"
    return "other"


def read(proxy_url: str) -> tuple[str, str] | None:
    """The system and address of the exit behind an unauthenticated HTTP proxy, or None
    when they could not be read."""
    from stealthmaven import geo

    try:
        packet = geo._fetch(CHECK_URL, proxy_url, READ_TIMEOUT)["tcpip"]["tcp_syn"]
        return guess(int(packet["ttl"]), list(packet["options"])), str(packet["src_ip"])
    except Exception:  # noqa: BLE001 - the service is down, or answers in another form
        return None


class NotFound(RuntimeError):
    """The search ended without a fitting exit. The message is for the person."""


def refused(error: str) -> bool:
    """Whether the proxy said no to what it was asked, which another try does not change:
    407 the login, 402 the traffic, 406 no IP in the city."""
    return bool(re.search(r" (402|406|407)\b", error))


def search(
    want: str,
    attempt: Callable[[str], dict],
    new_session: Callable[[], str],
    cancelled: Callable[[], bool],
    tried: Callable[[int], None],
) -> tuple[str, dict]:
    """The first of many sessions for which `attempt` returns a check that is ok, and that
    check. Sessions are tried a few at a time."""
    seen: Counter[str] = Counter()
    deadline = time.monotonic() + SEARCH_SECONDS
    pool = ThreadPoolExecutor(max_workers=PARALLEL)
    running = {}
    started, ended, unread = 0, 0, 0
    try:
        while time.monotonic() < deadline and not cancelled():
            while started < MAX_TRIES and len(running) < PARALLEL:
                session = new_session()
                running[pool.submit(attempt, session)] = session
                started += 1
            if not running:
                break
            for future in wait(running, 0.5, FIRST_COMPLETED).done:
                session, result = running.pop(future), future.result()
                ended += 1
                if result["ok"]:
                    return session, result
                if refused(result.get("error", "")):
                    raise NotFound(result["error"])  # so would every other session
                if result.get("os"):
                    seen[result["os"]] += 1
                else:
                    unread += 1
            tried(ended)
            if unread >= 2 * PARALLEL and not seen:
                raise NotFound("could not read the system of any exit, try again later")
    finally:
        # A stalled session must not hold the answer up; its request ends by itself.
        pool.shutdown(wait=False, cancel_futures=True)
    if cancelled():
        raise NotFound("the search was cancelled")
    counts = ", ".join(f"{n} {name(system)}" for system, n in seen.most_common())
    raise NotFound(
        f"no fitting {name(want)} exit among {ended} tried" + (f": {counts}" * bool(counts))
    )
