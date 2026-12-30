"""Starts and stops profiles, one child process each (see `child.py`)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import history
from .child import EXPORT, EXPORTED
from .keystore import Secrets, nodemaven_login
from .store import Store

START_TIMEOUT = 120.0
#: For the first start on a machine, which downloads the browser.
INSTALL_TIMEOUT = 3600.0
CANCELLED = "the start was cancelled"
#: What a browser's process does not get from the app's own environment.
LEFT_OUT = ("NODEMAVEN_LOGIN", "NODEMAVEN_PASSWORD", "NODEMAVEN_APIKEY", "STEALTHMAVEN_PROXY")
#: How long a stop waits for a closed browser's data to be copied.
COPY_TIMEOUT = 900.0
#: How long an open browser may take to write its cookies to a file.
EXPORT_TIMEOUT = 30.0
#: How a start ends without a browser.
ENDED = ("failed", "moved", "shared")


def born(pid: int) -> str:
    """When the running process `pid` started, '' if there is none. The system gives a pid
    to another program once its process ends; the pair names one process only."""
    if pid <= 0:
        return ""
    if sys.platform == "win32":
        return _born_windows(pid)
    if sys.platform == "linux":
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return ""
        # The name in brackets may hold spaces; the state and the start time come after it.
        rest = stat.rsplit(")", 1)[1].split()
        return "" if rest[0] == "Z" else rest[19]
    done = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
    return done.stdout.strip()


def _born_windows(pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, wintypes.LPDWORD]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        times = [wintypes.FILETIME() for _ in range(4)]
        if code.value != 259 or not kernel32.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return ""  # 259 is STILL_ACTIVE
        return str(times[0].dwHighDateTime << 32 | times[0].dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def _answer(path: Path, asked: str) -> dict | None:
    """What the browser's process answered to that request, or None as long as it did not."""
    try:
        said = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(said, dict) or said.pop("id", None) != asked:
        return None
    return said


class Runner:
    def __init__(self, store: Store, secrets: Secrets | None = None, lookup: bool = True):
        self.store = store
        self.secrets = secrets
        self.lookup = lookup
        self._procs: dict[str, subprocess.Popen] = {}
        #: Why the last start of a profile ended without a browser, until the next one.
        self._failures: dict[str, dict] = {}
        #: The start each profile is in, until something makes its failure say nothing.
        self._starts: dict[str, object] = {}
        #: Held while a lock file is judged, taken or cleared: requests come in threads.
        self._locks = threading.RLock()
        self._exporting = threading.Lock()

    def _paths(self, profile_id: str) -> tuple[Path, Path, Path]:
        folder = self.store.profile_dir(profile_id)
        return folder / "running.lock", folder / "status.json", folder / "stop"

    def _owner(self, lock: Path) -> dict:
        """The process the lock names, {} once it has ended. A lock a crash left behind may
        carry a pid that belongs to some other program by now: that is not the owner."""
        with self._locks:
            try:
                owner = json.loads(lock.read_text(encoding="utf-8"))
                pid, started = owner["pid"], owner["born"]
            except (OSError, ValueError, KeyError, TypeError):
                return {}
        return owner if started and born(pid) == started else {}

    def _reserve(self, profile_id: str) -> None:
        """Take the lock for a start, in this app's own name until the child exists."""
        lock, status, _ = self._paths(profile_id)
        with self._locks:
            if self.status(profile_id)["state"] == "stopped":
                me = os.getpid()
                ready = lock.with_name(f"running.{uuid.uuid4().hex}.tmp")
                ready.write_text(json.dumps({"pid": me, "born": born(me), "starting": True}))
                try:
                    os.link(ready, lock)  # appears whole, and only if there is none
                    status.unlink(missing_ok=True)
                    return
                except FileExistsError:
                    pass  # another copy of the app was faster
                finally:
                    ready.unlink()
        raise RuntimeError("the profile is already running")

    @contextmanager
    def held(self, profile_id: str) -> Iterator[None]:
        """Keep the profile from starting while its browser data is worked on. Refused
        while it runs."""
        self._reserve(profile_id)
        lock, status, _ = self._paths(profile_id)
        try:
            status.write_text(json.dumps({"state": "saving"}), encoding="utf-8")
            yield
        finally:
            status.unlink(missing_ok=True)
            lock.unlink(missing_ok=True)

    def status(self, profile_id: str) -> dict:
        lock, status, _ = self._paths(profile_id)
        stopped = {"state": "stopped", **self._failures.get(profile_id, {})}
        with self._locks:
            if not lock.exists():
                return stopped
            if not self._owner(lock) and self._clear(profile_id):
                return stopped
        try:
            return json.loads(status.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"state": "starting"}

    def _clear(self, profile_id: str) -> bool:
        """Remove what a crash left behind. False when the profile has an owner after all:
        another copy of the app may have cleared it and started it since it was looked at."""
        lock, status, _ = self._paths(profile_id)
        with self.store.alone() as conn:
            if self._owner(lock):
                return False
            history.drop_unopened(conn, profile_id)
            status.unlink(missing_ok=True)
            lock.unlink(missing_ok=True)  # the last: from here on a start may come
        return True

    def _env(self, profile_id: str) -> dict[str, str]:
        profile = self.store.get(profile_id)
        env = {k: v for k, v in os.environ.items() if k not in LEFT_OUT}
        env["PYTHONIOENCODING"] = "utf-8"
        if profile.proxy_kind == "nodemaven":
            login, password = nodemaven_login(self.secrets)
            if not (login and password):
                raise RuntimeError("no NodeMaven proxy login saved; add it in Settings")
            env["NODEMAVEN_LOGIN"], env["NODEMAVEN_PASSWORD"] = login, password
        if self.secrets and profile.proxy_kind == "custom":
            env["SMD_PROXY_PASSWORD"] = self.secrets.get(Secrets.proxy_key(profile_id)) or ""
        return env

    def start(self, profile_id: str, timeout: float = START_TIMEOUT, cdp: bool = False) -> dict:
        """Start the profile and wait until its browser is up. Refused if it runs. `cdp`
        opens its DevTools port, which has no password: only when a script asked for it."""
        self._reserve(profile_id)
        this = object()
        with self._locks:
            self._failures.pop(profile_id, None)
            self._starts[profile_id] = this
        state = self._start(profile_id, timeout, cdp)
        if state["state"] != "running" and state.get("error") != CANCELLED:
            why = {k: state[k] for k in ("error", "country", "city", "ip") if k in state}
            with self._locks:
                if self._starts.get(profile_id) is this:
                    self._failures[profile_id] = {
                        **why,
                        "reason": state["state"],
                        "at": time.time(),
                    }
        return state

    def fail(self, profile_id: str, reason: str, error: str) -> None:
        """Keep why a start was refused before it came to a browser."""
        with self._locks:
            self._failures[profile_id] = {"reason": reason, "error": error}

    def forget(self, profile_id: str) -> None:
        """Drop the reason of the last failed start, and of one under way: it no longer
        holds."""
        with self._locks:
            self._failures.pop(profile_id, None)
            self._starts.pop(profile_id, None)

    def _start(self, profile_id: str, timeout: float, cdp: bool) -> dict:
        lock, status, _ = self._paths(profile_id)
        proc = None
        try:
            proc = self._spawn(profile_id, cdp)
            with self._locks, self.store.alone():  # half written it looks left behind
                owner = {"pid": proc.pid, "born": born(proc.pid)}
                lock.write_text(json.dumps(owner), encoding="utf-8")
        except BaseException:
            if proc:
                proc.kill()
                proc.wait(10)
                self.store.drop_unopened(profile_id)
            lock.unlink(missing_ok=True)
            raise
        self._procs[profile_id] = proc
        began = time.monotonic()
        deadline, installing = began + timeout, False
        while time.monotonic() < deadline:
            state = self.status(profile_id)
            if (state["state"] == "installing") != installing:
                installing = not installing
                deadline = time.monotonic() + (INSTALL_TIMEOUT if installing else timeout)
            if state["state"] in ("running", *ENDED):
                if state["state"] != "running":
                    proc.wait(10)
                return state
            if proc.poll() is not None:
                return self._last_words(profile_id)
            time.sleep(0.25)
        self.stop(profile_id)
        what = "download" if installing else "start"
        waited = time.monotonic() - began
        return {"state": "failed", "error": f"the browser did not {what} within {waited:.0f} s"}

    def _last_words(self, profile_id: str) -> dict:
        """What a child that ended during its start left behind; its lock went with it."""
        _, status, _ = self._paths(profile_id)
        try:
            state = json.loads(status.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if state.get("state") in ENDED:
            return state
        if profile_id not in self._procs:
            return {"state": "failed", "error": CANCELLED}
        return {
            "state": "failed",
            "error": "the browser process ended at start; see child.log in the profile folder",
        }

    def _spawn(self, profile_id: str, cdp: bool = False) -> subprocess.Popen:
        launcher = (
            [sys.executable, "child"]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-m", "stealthmaven_desktop.child"]
        )
        cmd = [
            *launcher,
            "--root",
            str(self.store.root),
            "--profile",
            profile_id,
        ]
        if cdp:
            cmd.append("--cdp")
        if not self.lookup:
            cmd.append("--no-lookup")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        env = self._env(profile_id)
        try:
            with open(self.store.profile_dir(profile_id) / "child.log", "ab") as log:
                # Python looks for modules in the current folder first, which for this app
                # may be anything, such as Downloads.
                return subprocess.Popen(
                    cmd,
                    env=env,
                    stdout=log,
                    stderr=log,
                    creationflags=flags,
                    cwd=self.store.root,
                )
        except OSError as exc:
            raise RuntimeError(
                f"could not start {Path(cmd[0]).name}: {exc.strerror or exc}. If the file is gone, "
                "an antivirus may have removed it"
            ) from exc

    def export_cookies(self, profile_id: str, timeout: float = EXPORT_TIMEOUT) -> dict:
        """Have the profile's open browser write its cookies to a file in Downloads: its
        name, and how many. Only the browser can read them, so it has to be open."""
        folder = self.store.profile_dir(profile_id)
        request, answer = folder / EXPORT, folder / EXPORTED
        asked = uuid.uuid4().hex
        with self._exporting:
            if self.status(profile_id)["state"] != "running":
                raise RuntimeError("the profile is not open; start it first")
            answer.unlink(missing_ok=True)  # one that nobody waited for
            ready = folder / "export.tmp"
            ready.write_text(json.dumps({"id": asked}), encoding="utf-8")
            os.replace(ready, request)
            said, deadline = None, time.monotonic() + timeout
            while not said and time.monotonic() < deadline:
                time.sleep(0.1)
                open_still = self.status(profile_id)["state"] == "running"
                said = _answer(answer, asked)  # after the state: it may answer and close
                if not open_still:
                    break
            request.unlink(missing_ok=True)
            answer.unlink(missing_ok=True)
        if not said:
            raise RuntimeError(
                "the browser did not say that its cookies are saved. Look in Downloads before "
                "trying again: their file may be there"
            )
        if "error" in said:
            raise RuntimeError(f"the cookies were not saved: {said['error']}")
        return said

    def stop_all(self) -> None:
        """Close every browser before the app ends. All are told at once, and the copies
        they make are not waited for: those processes end by themselves."""
        running = [p.id for p in self.store.list() if self._paths(p.id)[0].exists()]
        for profile_id in running:
            self._paths(profile_id)[2].write_text("1")
        for profile_id in running:
            self.stop(profile_id, copied=False)

    def stop(self, profile_id: str, timeout: float = 20.0, copied: bool = True) -> None:
        """Close the profile's browser. With `copied`, return once its data is copied too."""
        lock, _, stop = self._paths(profile_id)
        if not lock.exists():
            return
        stop.write_text("1")
        began = time.monotonic()
        while (owner := self._owner(lock)) and time.monotonic() < began + timeout:
            if self.status(profile_id)["state"] == "saving":
                if not copied:
                    self._procs.pop(profile_id, None)
                    return
                timeout = COPY_TIMEOUT  # the browser has closed
            time.sleep(0.25)
        if owner.get("starting"):
            return  # no process of its own yet, only this app's name on the lock
        proc = self._procs.pop(profile_id, None)
        if owner:
            if proc and proc.pid == owner["pid"]:
                proc.kill()
                proc.wait(10)
            elif sys.platform == "win32":
                system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
                kill = [str(system / "taskkill.exe"), "/F", "/T", "/PID", str(owner["pid"])]
                subprocess.run(kill, capture_output=True)
            else:
                os.kill(owner["pid"], signal.SIGKILL)
        self.status(profile_id)  # clears what a killed child left
