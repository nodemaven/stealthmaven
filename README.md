<div align="center">

<h1><img src="https://raw.githubusercontent.com/nodemaven/stealthmaven/main/src/stealthmaven/assets/nodemaven-mark.svg" alt="" height="44" align="absmiddle"> stealthmaven</h1>

<p><b>An open-source multi-accounting browser: many profiles, each with its own proxy and an identity that matches its exit.</b><br>
by <a href="https://nodemaven.com/?utm_source=github&utm_medium=readme&utm_campaign=stealthmaven&utm_content=header">NodeMaven</a></p>

[![python](https://img.shields.io/badge/python-3.10%2B-blue?style=flat-square)](https://www.python.org/)
[![license](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](https://github.com/nodemaven/stealthmaven/blob/main/LICENSE)
[![NodeMaven residential proxies](https://img.shields.io/badge/proxies-NodeMaven-1153FC?style=flat-square)](https://dashboard.nodemaven.com/accounts/signup/?utm_source=github&utm_medium=readme&utm_campaign=stealthmaven&utm_content=badge)

[Install](#install) · [Profiles](#profiles) · [Local API](#local-api) · [AI agents (MCP)](#ai-agents-mcp) · [Python library](https://github.com/nodemaven/stealthmaven/blob/main/docs/library.md)

</div>

Every profile is a browser of its own: separate cookies, tabs and history, its own proxy,
and a timezone, language and location taken from where that proxy really exits. WebRTC
stays inside the proxy. Profiles run side by side, by hand or from a script.

> Early version. All profiles on one computer share its hardware fingerprint (canvas,
> WebGL, fonts, audio), so a site that compares those can tell that two profiles run on
> the same machine. Changing that takes a Chromium build of our own, which this
> repository is working towards.

<!-- mcp-name: io.github.nodemaven/stealthmaven -->

## Install

With Python 3.10 or newer:

```bash
pip install "stealthmaven[app] @ git+https://github.com/nodemaven/stealthmaven"
stealthmaven-desktop
```

The first profile you start downloads its browser, once per machine. The window is
tested on Windows; `stealthmaven-desktop --no-window` runs the local API alone.

To build the Windows folder that needs no Python installed, give the build script
[python.org's embeddable package](https://www.python.org/downloads/release/python-31317/):

```bash
python packaging/build_portable.py python-3.13.17-embed-amd64.zip
```

## Profiles

- **Browsers**: the bundled Chromium, the Google Chrome installed on the machine, or
  Firefox through Camoufox (`pip install "stealthmaven[camoufox]"`; not in the Windows
  folder). Extensions from the web store are not supported yet.
- **Proxies**: NodeMaven by country and city, with a sticky session per profile; any HTTP proxy
  with a login; SOCKS5 without a login, with a fixed timezone and language.
- **Exit check**: where the profile's proxy exits and how fast, before you start it. A
  profile remembers the country of its first exit, and its browser does not open in another
  one. Until then a NodeMaven profile has to exit in the country you chose. The country
  only: the address and the city can change. A SOCKS5 exit is not checked.
- **City**: with your NodeMaven dashboard key, choose a city for a profile. The IP is usually
  in it or near it, as far as IP databases know, so the app shows where it is and does not stop
  the profile for a neighbouring town. When the city has no free IP, the app says so.
- **Your NodeMaven account**: with the same key, the traffic left, and the static IPs you
  bought there with the day they are paid until and the profiles on each; make a profile on
  one in two clicks. HTTP only: a browser cannot log in to a SOCKS5 proxy. The key stays in
  the system keyring and goes to NodeMaven only. `NODEMAVEN_APIKEY` is used when none is
  saved.
- **One IP, one account**: give a profile its site, and it does not open from an IP that
  another profile of that site was on in the last 30 days, because the site could connect
  the two. Ask the proxy for a new IP, or let the two share it. Hosts of one domain, such
  as ads.shop.example and shop.example, are one site. The site also opens at start, when no
  tabs came back; a start with `cdp` leaves that to the script. A SOCKS5 exit is not known, so it cannot be compared.
- **Connections**: which account goes out through which IP, now or when it was last open.
  Red where two accounts of one site have one IP that you did not let them share, or a
  profile needs you. Green where the IP
  was seen within the hour and no other account of the site is on it. Grey is not known.
- **History**: every opening with its IP (not for SOCKS5), and what was changed in the profile. It stays on
  this computer and goes with the profile when you delete it.
- **Banned accounts**: mark a profile as banned, with the day, and it shows what a site
  could see change in the 7 days before: location, IP, browser version, settings,
  imported cookies, a copy you went back to, an IP you let two profiles share. These
  are changes, not the cause. A banned profile is not started together with others.
- **Copies**: when a browser closes, its cookies, logins and tabs are copied, without
  caches, so that you can go back after a crash or an update damaged a profile. The last
  two copies are kept, and the last one of each of three days; what was there before you
  went back is kept for a week. They stay in the profile's
  folder and are deleted with it. A browser that crashed is not copied, and nothing is
  while less than 1 GB is free on the disk; the profile's history says so. Settings can
  turn copies off.
- **New profiles**: Settings say which country and browser the form starts with, and
  whether it shows all settings. Profiles from a file or a script do not take them.
- **Several at once**: up to 500 numbered profiles with the same settings, each with an IP
  of its own; with your own proxies, one address per line.
- **System at the exit**: a site can tell from the first network packet whether the device
  behind an IP runs Windows or Android/Linux, whatever the browser says. A profile can ask
  for one of the two: a new profile looks for such an exit at its first start, for up to a
  minute, and an account whose exit runs another system does not open until you choose. It
  is an estimate, NodeMaven proxies only, read through the proxy with `tls.peet.ws`; when
  that service does not answer, the profile opens. How common a system is depends on the
  country.
- **Fingerprint check**: each time a browser opens, and before the app opens the profile's site, a page
  from this computer reads what the browser says of itself in a page, in its workers and in
  its requests: the time zone, languages, name and version, system, hardware and WebRTC. What
  does not agree, or a time zone that does not fit the IP, is named in the profile. It takes
  under a second, and about three at the first opening with a new browser version. Not with
  a SOCKS5 proxy, and a new Firefox profile may stay unchecked at its first opening, while its
  ad blocker loads its lists. It does not compare profiles: they share this computer's graphics and fonts.
- **Import**: cookies from JSON or `cookies.txt`, profiles from a CSV, shown before
  anything is created, with a `name` column and any of `site`, `folder`, `tags`, `country`,
  `region` and `city` (codes, as in `new_york` and `new_york_city`), `exit_os` (`windows`, `linux`), `proxy`, `engine` (`chromium`, `chrome`, `firefox`),
  `timezone`, `locale`, `notes`. When another profile is known to have
  the same cookies, you are asked first: a site could take the two for one browser. To tell,
  the app keeps fingerprints (SHA-256) of a profile's cookies while its browser is open, up
  to date to about a minute, and not the cookies. A profile that was not opened since the app
  does this is not compared. Only long values with a digit count: strangers have the
  shorter ones, such as a language, in common.
- **Export**: the cookies of an open profile, as a JSON file in Downloads. The file is not
  encrypted: who has it has the account's logins.
- **Secrets**: proxy passwords go to the system keyring, never to the app's files.
  Cookies queued for import wait in the profile's folder, unencrypted, until its next
  start.

## Local API

While the app runs it listens on 127.0.0.1, on a random port. The port and the token are
in `api.json` in the app's folder (`%LOCALAPPDATA%\stealthmaven-desktop` on Windows). A
web page cannot use it: every call needs the token, and requests from other origins are
refused.

```python
import json, os, urllib.request
from patchright.sync_api import sync_playwright

home = os.path.join(os.environ["LOCALAPPDATA"], "stealthmaven-desktop")
info = json.load(open(os.path.join(home, "api.json")))


# Straight to this computer: a system proxy would be handed the token.
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method, path, body=None):
    request = urllib.request.Request(
        f"http://127.0.0.1:{info['port']}/api/v1/{path}",
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"Bearer {info['token']}"},
    )
    return json.load(direct.open(request))


profile = call("GET", "profiles")["profiles"][0]
started = call("POST", f"profiles/{profile['id']}/start", {"cdp": True})
with sync_playwright() as p:
    page = p.chromium.connect_over_cdp(started["cdp_ws"]).contexts[0].new_page()
    page.goto("https://example.com")
call("POST", f"profiles/{profile['id']}/stop")
```

| Call | What it does |
|---|---|
| `GET`, `POST /api/v1/profiles` | list (`?folder=`, `?tag=`), create. Each profile carries its `status` and `check`, the last answer about its present proxy, `shared`, the profile of its site that was on its IP before, `exit`, where it goes out or last did (`ip`, `country`, `city`, `at`, `net`: what a site takes for one connection, `site`: its domain), or null, `fingerprint`, what was seen of its browser at the last opening (`at`, `clashes`, each with `what` and `text`, `place`: whether its time was compared with the IP's, `webrtc`: whether WebRTC was read, and `engine`) or null when that has to be looked at again, and `search` while an exit is being looked for |
| `GET`, `PATCH`, `DELETE /api/v1/profiles/<id>` | read, change, delete with its browser data. `city` needs its `region`, and both a `country`; another country or region alone drops what was in the old one. `banned` is the day of a ban, as in `2026-01-31` |
| `POST /api/v1/profiles/<id>/start`, `/stop` | start waits until the browser is up; with `{"cdp": true}` it returns a DevTools endpoint. A start that fails answers 502 with the reason in `error` |
| `GET /api/v1/profiles/<id>/status` | `stopped` (after a start that failed, with `error` and `reason`: `failed`, `moved` to another country, `shared` when another profile of its site was opened from this IP, or `system` when no exit runs the one the profile asks for), `starting`, `installing` (the first start downloads the browser), `running`, `saving` (the browser has closed and is being copied) |
| `POST /api/v1/profiles/<id>/check` | where the proxy exits |
| `POST /api/v1/profiles/<id>/cookies` | queue cookies: `{"text": "<file content>"}`. `409` with `same` when another profile has these cookies; `"anyway": true` queues them all the same |
| `POST /api/v1/profiles/<id>/export-cookies` | save the cookies of an open profile as a file in Downloads: `file` with its folder, `count` |
| `POST /api/v1/profiles/<id>/repin` | accept another country: `{"country": "pl"}` for that one, no body for the one the next start gets |
| `GET /api/v1/account` | `key`: whether there is a dashboard key, a saved one or `NODEMAVEN_APIKEY`; `left`: the traffic in bytes, as of `at`; `frozen`; `same`: whether the key is of the saved proxy login; `error`. `?ask=0` answers at once with what is known |
| `GET /api/v1/cities?country=us` | the cities to choose from: `city` and `region` as a profile takes them, their names, and `many` where there are many IPs |
| `GET /api/v1/static-ips` | the account's static IPs, without their passwords, each with its `profiles` and `expires`, when it is paid until; `unread`: how many orders could not be read. A new profile gets one with `"static_ip": "<order>/<id>"` |
| `GET /api/v1/profiles/<id>/history` | its openings and changes, the newest first, 200 at a time: `more` says whether there are older ones, `?before=<event id>` gives them |
| `GET /api/v1/profiles/<id>/history?from=<time>&to=<time>` | what happened between the two, in seconds since 1970 and at most 31 days apart, and `before`: the last opening before that |
| `GET`, `POST /api/v1/profiles/<id>/copies` | the copies of its browser data; with `{"copy": "<id>"}`, go back to that one |
| `GET`, `POST /api/v1/settings/copies` | when copies are made: `{"when": "close"}`, `day` or `never` |
| `GET`, `POST /api/v1/settings/new-profiles` | what the window's form of a new profile starts with: `country`, `engine` and `all`, whether it shows all settings. Not used for profiles made here |
| `POST /api/v1/profiles/<id>/keep-ip` | let the profile share an IP with another one of its site: `{"ip": "192.0.2.7", "with": "<the other's id>"}` |
| `POST /api/v1/profiles/<id>/new-exit` | ask the proxy for another exit. With `exit_os` set in the profile, look for one through that system for up to a minute; 502 when none is found |

Connect with patchright: stock Playwright and Puppeteer drive the browser too, but
announce themselves in ways detectors read. Firefox profiles have no DevTools endpoint.

A DevTools endpoint has no password. While a profile started with `cdp` runs, any program
on the computer can control it; a profile started from the window has no such port. Each
running profile also uses a local proxy port, through which programs on the computer can
reach the internet by that profile's proxy. Web pages cannot see either port.

## AI agents (MCP)

With the app open, an agent can list, start and stop profiles:

```bash
claude mcp add stealthmaven-desktop -- stealthmaven-desktop mcp
```

For one browser that an agent drives page by page, without the app, see
[`stealthmaven mcp`](https://github.com/nodemaven/stealthmaven/blob/main/docs/library.md#ai-agents-mcp).

## License

MIT. stealthmaven is made by [NodeMaven](https://nodemaven.com/?utm_source=github&utm_medium=readme&utm_campaign=stealthmaven&utm_content=footer),
which sells residential and mobile proxies; it works with any provider.
