"""What carries the NodeMaven name: links, the mark, the start page of `open`, the CLI
banner. Nothing here reaches a page the browser visits - the start page is shown only
in `stealthmaven open` without a URL, as local content with no requests and no
scripts bound to the page.
"""

from __future__ import annotations

from html import escape
from importlib.resources import files

from . import __version__

NAME = "stealthmaven"
BY = "by NodeMaven"
REPO = "https://github.com/nodemaven/stealthmaven"
SITE = (
    "https://nodemaven.com/?utm_source=stealthmaven&utm_medium={medium}&utm_campaign=stealthmaven"
)
SIGNUP = (
    "https://dashboard.nodemaven.com/accounts/signup/"
    "?utm_source=stealthmaven&utm_medium={medium}&utm_campaign=stealthmaven"
)

#: NodeMaven's mark, as in the organisation's GitHub assets.
MARK_SVG = files(__package__).joinpath("assets/nodemaven-mark.svg").read_text(encoding="utf-8")

#: The pages `stealthmaven check` reads, offered on the start page as plain links.
DETECTORS = (
    ("deviceandbrowserinfo.com", "https://deviceandbrowserinfo.com/are_you_a_bot"),
    ("BrowserScan", "https://www.browserscan.net/bot-detection"),
    ("CreepJS", "https://abrahamjuliot.github.io/creepjs/"),
    ("bot.sannysoft.com", "https://bot.sannysoft.com/"),
)


def banner() -> str:
    return f"{NAME} {__version__} {BY}"


def signup(medium: str = "cli") -> str:
    return SIGNUP.format(medium=medium)


def start_page(ident, proxy: str, screen=None) -> str:
    """The page `stealthmaven open` shows when no URL is given: who this browser is."""
    where = "not looked up"
    if ident.exit:
        where = ident.exit.country + (f", {ident.exit.city}" if ident.exit.city else "")
    rows = [
        ("Exit", where),
        ("Timezone", ident.timezone or "this machine's"),
        ("Languages", ", ".join(ident.languages)),
        ("Proxy", proxy),
    ]
    if screen:
        rows.append(("Screen", f"{screen[0]}x{screen[1]}, headless"))
    table = "".join(f"<tr><th>{escape(k)}</th><td>{escape(v)}</td></tr>" for k, v in rows)
    links = "".join(f'<a href="{escape(u)}">{escape(n)}</a>' for n, u in DETECTORS)
    site = escape(SITE.format(medium="start_page"))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{NAME}</title><style>
:root {{ --fg:#0b1220; --muted:#5b6475; --card:#f5f7fb; --line:#e2e7f0; --bg:#ffffff;
        --accent:#1153FC; }}
@media (prefers-color-scheme: dark) {{ :root {{ --fg:#e8edf7; --muted:#97a1b5;
        --card:#141b2b; --line:#24304a; --bg:#0b1020; --accent:#6f9bff; }} }}
* {{ box-sizing:border-box }}
body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:var(--bg);
       color:var(--fg); font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif }}
main {{ width:min(560px,92vw) }}
header {{ display:flex; align-items:center; gap:14px; margin-bottom:22px }}
header svg {{ width:40px; height:48px }}
h1 {{ margin:0; font-size:26px; letter-spacing:-.01em }}
.by {{ color:var(--muted); font-size:14px }}
.by a {{ color:inherit }}
table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line);
        border-radius:12px; overflow:hidden }}
th, td {{ text-align:left; padding:10px 14px; border-bottom:1px solid var(--line) }}
tr:last-child th, tr:last-child td {{ border-bottom:0 }}
th {{ width:32%; color:var(--muted); font-weight:500 }}
h2 {{ font-size:14px; color:var(--muted); font-weight:500; margin:26px 0 10px }}
nav {{ display:flex; flex-wrap:wrap; gap:8px }}
nav a {{ padding:7px 12px; border:1px solid var(--line); border-radius:8px; color:var(--accent);
        text-decoration:none }}
nav a:hover {{ border-color:var(--accent) }}
footer {{ margin-top:26px; color:var(--muted); font-size:13px }}
footer a {{ color:inherit }}
</style></head><body><main>
<header>{MARK_SVG}<div><h1>{NAME}</h1>
<div class="by">{BY} &middot; <a href="{site}">nodemaven.com</a></div></div></header>
<table>{table}</table>
<h2>Check this identity</h2><nav>{links}</nav>
<footer>{NAME} {__version__} &middot; <a href="{REPO}">{REPO.removeprefix("https://")}</a>
&middot; or run <code>stealthmaven check</code></footer>
</main></body></html>"""
