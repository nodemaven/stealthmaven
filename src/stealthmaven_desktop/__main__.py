"""Entry point: `stealthmaven-desktop` or `python -m stealthmaven_desktop`.

stealthmaven-desktop             the app: local API + profile window
stealthmaven-desktop --no-window the local API only (servers, tests)
stealthmaven-desktop mcp         MCP over stdio, talking to the running app
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from . import __version__


def one_copy(root: Path):
    """An open file that marks the one copy of the app on this data folder, or None when
    another copy has it. The system frees it if the app crashes. Two copies would stop
    each other's profiles and take over each other's API."""
    file = open(root / "app.lock", "a+b")  # noqa: SIM115 - held until the app ends
    try:
        if sys.platform == "win32":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


def say(text: str) -> None:
    """To the console, or in a message box where there is none (pythonw)."""
    if sys.platform == "win32" and sys.executable.lower().endswith("pythonw.exe"):
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "stealthmaven desktop", 0x40)
    else:
        print(text, file=sys.stderr)


def _run_app(window: bool) -> int:
    from .api import Agent, ApiServer
    from .keystore import Secrets
    from .runner import Runner
    from .store import Store

    try:
        import keyring  # noqa: F401

        if window:
            import webview
    except ImportError as exc:
        say(f'the app needs {exc.name}: pip install "stealthmaven[app]"')
        return 2
    store = Store()
    only = one_copy(store.root)
    if only is None:
        say("stealthmaven desktop is already open.")
        return 1
    secrets = Secrets()
    runner = Runner(store, secrets)
    server = ApiServer(Agent(store, runner, secrets), store.root).start()
    try:
        if window:
            # The token rides in the fragment, which the browser never sends to the server.
            webview.create_window(
                "stealthmaven desktop",
                f"{server.url}/#token={server.token}",
                width=1200,
                height=780,
                min_size=(900, 560),
            )
            webview.start()
        else:
            print(f"local API on {server.url} (token in {server.info})", file=sys.stderr)
            done = threading.Event()
            signal.signal(signal.SIGINT, lambda *_: done.set())
            done.wait()
    finally:
        for profile in store.list():
            runner.stop(profile.id)
        server.close()
        only.close()
    return 0


def _streams() -> None:
    """A windowed build starts with no console: give print and logging somewhere to go."""
    import os

    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115


def main(argv: list[str] | None = None) -> int:
    _streams()
    parser = argparse.ArgumentParser(prog="stealthmaven-desktop")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--no-window", action="store_true", help="run the local API only")
    parser.add_argument("command", nargs="?", choices=["mcp", "child"], help="mcp: MCP over stdio")
    a, rest = parser.parse_known_args(argv)
    if a.command == "child":
        # One running profile; started by the runner (the packaged app has no `python -m`).
        from .child import main as child_main

        return child_main(rest)
    if rest:
        parser.error(f"unrecognized arguments: {' '.join(rest)}")
    if a.command == "mcp":
        from .mcp import serve

        return serve()
    return _run_app(window=not a.no_window)


if __name__ == "__main__":
    raise SystemExit(main())
