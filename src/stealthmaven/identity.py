"""The browser's identity: what it says about where it is, taken from its exit.

A browser on a German exit whose clock reads Los Angeles and whose languages are
`en-US` alone is a contradiction any page can read. The identity fixes three:

- **timezone**: the exit's IANA zone;
- **languages**: the country's usual language first, then English, which is
  what a browser installed in that language sends;
- **WebRTC**: candidates only through the proxy, so the page never sees the
  machine's own address.

Each value can be overridden; an override wins over the exit.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .geo import Exit

#: The usual browser language per country. Countries with more than one take the
#: language most of their population uses.
COUNTRY_LOCALE = {
    "AE": "ar-AE", "AR": "es-AR", "AT": "de-AT", "AU": "en-AU", "BD": "bn-BD",
    "BE": "nl-BE", "BG": "bg-BG", "BR": "pt-BR", "CA": "en-CA", "CH": "de-CH",
    "CL": "es-CL", "CN": "zh-CN", "CO": "es-CO", "CZ": "cs-CZ", "DE": "de-DE",
    "DK": "da-DK", "EG": "ar-EG", "ES": "es-ES", "FI": "fi-FI", "FR": "fr-FR",
    "GB": "en-GB", "GR": "el-GR", "HK": "zh-HK", "HR": "hr-HR", "HU": "hu-HU",
    "ID": "id-ID", "IE": "en-IE", "IL": "he-IL", "IN": "en-IN", "IT": "it-IT",
    "JP": "ja-JP", "KR": "ko-KR", "KZ": "ru-KZ", "MX": "es-MX", "MY": "ms-MY",
    "NG": "en-NG", "NL": "nl-NL", "NO": "nb-NO", "NZ": "en-NZ", "PE": "es-PE",
    "PH": "en-PH", "PK": "en-PK", "PL": "pl-PL", "PT": "pt-PT", "RO": "ro-RO",
    "RS": "sr-RS", "RU": "ru-RU", "SA": "ar-SA", "SE": "sv-SE", "SG": "en-SG",
    "SK": "sk-SK", "TH": "th-TH", "TR": "tr-TR", "TW": "zh-TW", "UA": "uk-UA",
    "US": "en-US", "VN": "vi-VN", "ZA": "en-ZA",
}  # fmt: skip
DEFAULT_LOCALE = "en-US"

#: Profile preferences that keep WebRTC to proxied traffic. Set as preferences, the
#: way Chrome's own WebRtcIPHandling policy sets them: the command-line switch
#: `--force-webrtc-ip-handling-policy` is accepted and ignored by current builds, and a
#: page still gets a STUN candidate carrying the machine's public address.
WEBRTC_PREFS = {
    "webrtc": {
        "ip_handling_policy": "disable_non_proxied_udp",
        "multiple_routes_enabled": False,
        "nonproxied_udp_enabled": False,
    }
}


def locale_for(country: str | None) -> str:
    return COUNTRY_LOCALE.get((country or "").upper(), DEFAULT_LOCALE)


def languages_for(locale: str) -> list[str]:
    """`de-DE` -> de-DE, de, en-US, en; `en-GB` -> en-GB, en; `en-US` -> en-US, en."""
    base = locale.split("-", 1)[0]
    out = [locale]
    if base != locale:
        out.append(base)
    if base != "en":
        out += ["en-US", "en"]
    return out


@dataclass(frozen=True)
class Identity:
    timezone: str | None
    locale: str
    languages: list[str]
    geolocation: dict[str, float] | None = None
    exit: Exit | None = None
    extra_args: list[str] = field(default_factory=list)

    def prefs(self) -> dict:
        """Preferences merged into the profile before every launch."""
        return WEBRTC_PREFS

    def launch_args(self) -> list[str]:
        """Chromium switches for this identity. The language goes in as switches
        rather than through Playwright's `locale`, which would send one language
        where a real browser sends its whole list."""
        return [
            f"--lang={self.locale}",
            f"--accept-lang={','.join(self.languages)}",
            *self.extra_args,
        ]


def build(
    exit: Exit | None,
    *,
    timezone: str | None = None,
    locale: str | None = None,
) -> Identity:
    """The identity for an exit; `timezone` and `locale` override it."""
    country = exit.country if exit else None
    chosen = locale or locale_for(country)
    geolocation = None
    if exit and exit.latitude is not None and exit.longitude is not None:
        geolocation = {"latitude": exit.latitude, "longitude": exit.longitude, "accuracy": 5000}
    return Identity(
        timezone=timezone or (exit.timezone if exit else None),
        locale=chosen,
        languages=languages_for(chosen),
        geolocation=geolocation,
        exit=exit,
    )
