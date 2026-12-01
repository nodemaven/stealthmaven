"""The browsers stealthmaven drives, and fetching them.

The default engine needs patchright's Chromium, which lives in a folder shared by
every project on the machine. When it is missing, the first launch downloads it,
so `pip install stealthmaven` (or `uvx stealthmaven ...`) is the whole setup.
`STEALTHMAVEN_NO_DOWNLOAD=1` turns that off; `stealthmaven install` does it ahead
of time, and on Linux `--with-deps` also installs the system libraries.

The installer's own output goes to stderr: over MCP stdio, stdout belongs to the
protocol.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Mapping

INSTALL_COMMAND = "stealthmaven install"
NO_DOWNLOAD = "STEALTHMAVEN_NO_DOWNLOAD"


def _stderr():
    """Where a child's output goes: this process's stderr, or nowhere."""
    try:
        sys.stderr.flush()
        return sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        return subprocess.DEVNULL


def chromium_command(with_deps: bool = False) -> list[str]:
    command = [sys.executable, "-m", "patchright", "install", "--no-shell"]
    if with_deps:
        command.append("--with-deps")
    return command + ["chromium"]


def camoufox_command() -> list[str]:
    return [sys.executable, "-m", "camoufox", "fetch"]


def run_installer(command: list[str], run: Callable[..., int] = subprocess.call) -> int:
    """Run an installer with its output on stderr; its exit code."""
    return run(command, stdout=_stderr(), stdin=subprocess.DEVNULL)


def ensure_chromium(
    executable_path: str,
    *,
    env: Mapping[str, str] | None = None,
    run: Callable[..., int] = subprocess.call,
) -> None:
    """Download Chromium if `executable_path` is not on disk.

    Raises RuntimeError naming the command to run when downloading is turned off
    or fails.
    """
    if os.path.exists(executable_path):
        return
    env = os.environ if env is None else env
    if env.get(NO_DOWNLOAD, "").strip() not in ("", "0"):
        raise RuntimeError(f"Chromium is not installed. Run: {INSTALL_COMMAND}")
    print(
        "stealthmaven: Chromium is not installed; downloading it once for this machine",
        file=sys.stderr,
        flush=True,
    )
    code = run_installer(chromium_command(), run=run)
    if code != 0 or not os.path.exists(executable_path):
        raise RuntimeError(f"the Chromium download did not finish. Run: {INSTALL_COMMAND}")
