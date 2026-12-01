"""A screen for machines without a desktop.

A headful Chrome on a server sees the server's screen: on a Windows VPS running a
service that is 1024x768 with no taskbar, on Linux whatever the virtual display
says. Detectors count a work area as large as the screen. Chrome's new headless
mode takes the screen from `--screen-info` instead, natively, with a work area -
so where there is no desktop, the browser runs headless with a desktop-sized
screen and a window filling its work area (useragent.py takes "Headless" out of
the User-Agent).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

#: The screen given where there is none: the most common desktop size, with the
#: height of a Windows taskbar at 100 % scale.
DEFAULT = (1920, 1080)
TASKBAR = 40


def has_desktop() -> bool:
    """Whether a window would land on a desktop someone looks at.

    Windows: not session 0, where services and SYSTEM tasks run; the taskbar is
    only asked when the session cannot be read, since an auto-hidden one leaves the
    work area as large as the screen. Linux: a display that is not a virtual X
    server (Xvfb, Xvnc), whose screen has no taskbar. macOS: always."""
    if sys.platform == "win32":
        session = _windows_session()
        return session != 0 if session is not None else _windows_has_taskbar()
    if sys.platform == "darwin":
        return True
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return not (os.environ.get("DISPLAY") and _virtual_x_server_running())


VIRTUAL_X_SERVERS = ("Xvfb", "Xvnc", "Xdummy")


def _virtual_x_server_running(proc=Path("/proc")) -> bool:
    for comm in proc.glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip() in VIRTUAL_X_SERVERS:
                return True
        except OSError:
            continue
    return False


def _windows_session() -> int | None:
    import ctypes

    session = ctypes.c_ulong()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        return None
    return session.value


def _windows_has_taskbar() -> bool:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    work = wintypes.RECT()
    if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0):  # SPI_GETWORKAREA
        return True  # cannot tell: leave the browser as it is
    return (work.right - work.left, work.bottom - work.top) != (width, height)


def parse(value) -> tuple[int, int] | None:
    """`(w, h)`, "WxH", or None. Anything else is refused."""
    if value is None:
        return None
    if isinstance(value, str):
        m = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", value)
        if not m:
            raise ValueError(f'screen must be "auto", "WxH" or None, got {value!r}')
        value = (int(m.group(1)), int(m.group(2)))
    width, height = (int(v) for v in value)
    if not (640 <= width <= 7680 and 480 <= height <= 4320):
        raise ValueError(f"screen {width}x{height} is outside 640x480..7680x4320")
    return width, height


def resolve(screen, headless: bool) -> tuple[int, int] | None:
    """The screen to give the browser, or None to leave it as it is.

    "auto" gives one when the browser has no desktop to land on: it was asked to
    run headless (headless Chrome is 800x600 otherwise), or this machine has none.
    """
    if screen == "auto":
        return DEFAULT if headless or not has_desktop() else None
    return parse(screen)


def switches(size: tuple[int, int]) -> list[str]:
    """The screen and a window that fills its work area."""
    width, height = size
    return [
        f"--screen-info={{0,0 {width}x{height} workAreaBottom={TASKBAR}}}",
        f"--window-size={width},{height - TASKBAR}",
    ]
