"""stealthmaven: a real Chromium whose timezone, languages and WebRTC match its proxy exit."""

from .browser import Browser, NoProxyWarning, launch
from .geo import Exit, LookupFailed
from .identity import Identity

__version__ = "0.0.1.dev0"
__all__ = [
    "Browser",
    "Exit",
    "Identity",
    "LookupFailed",
    "NoProxyWarning",
    "launch",
    "__version__",
]
