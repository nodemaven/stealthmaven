"""`stealthmaven mcp`: a Model Context Protocol server over stdio that drives one browser.

JSON-RPC 2.0, one message per line on stdin and stdout, written against the MCP
specification without the SDK. stdout carries protocol messages only; both streams
are UTF-8 whatever the system's default encoding is.

Register it with an MCP client as a command, for example:

    {"command": "stealthmaven", "args": ["mcp", "--country", "us"],
     "env": {"NODEMAVEN_LOGIN": "<Proxy Username>", "NODEMAVEN_PASSWORD": "<Proxy Password>"}}

The browser starts on the first call that needs it. Pages are described to the model
as an accessibility snapshot whose elements carry refs (`[ref=e5]`); `click` and
`type` take a ref from the latest snapshot.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
from typing import IO, Any

from . import __version__

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SNAPSHOT_CHARS = 25000
TEXT_CHARS = 20000
TIMEOUT_MS = 30000


def _tool(name, description, properties=None, required=(), read_only=False):
    return {
        "name": name,
        "description": description,
        "annotations": {"readOnlyHint": read_only, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": properties or {},
            "required": list(required),
        },
    }


_REF = {"type": "string", "description": "Element ref from the latest snapshot, e.g. e12."}

TOOLS = [
    _tool(
        "open_page",
        "Open a URL in the browser. Returns the page's status, title and an accessibility "
        "snapshot whose elements carry refs for click and type. The first call starts the "
        "browser and can take a few seconds.",
        {"url": {"type": "string", "description": "Absolute URL, http or https."}},
        ["url"],
    ),
    _tool(
        "snapshot",
        "The current page as an accessibility snapshot with element refs.",
        read_only=True,
    ),
    _tool("click", "Click an element.", {"ref": _REF}, ["ref"]),
    _tool(
        "type",
        "Type text into an element, as keystrokes.",
        {
            "ref": _REF,
            "text": {"type": "string"},
            "submit": {"type": "boolean", "description": "Press Enter afterwards."},
        },
        ["ref", "text"],
    ),
    _tool(
        "press",
        "Press a key or chord on the focused element, e.g. Enter, Tab, ArrowDown, Control+A.",
        {"key": {"type": "string"}},
        ["key"],
    ),
    _tool(
        "scroll",
        "Scroll the page by about one screen.",
        {"direction": {"type": "string", "enum": ["down", "up"]}},
    ),
    _tool("back", "Go back in the browser history."),
    _tool(
        "extract_text",
        "The page's visible text.",
        {"max_chars": {"type": "integer", "minimum": 100}},
        read_only=True,
    ),
    _tool(
        "screenshot",
        "A PNG screenshot of the visible part of the page.",
        {"full_page": {"type": "boolean"}},
        read_only=True,
    ),
    _tool(
        "identity",
        "Where the browser appears to be: the exit's country and city, and the timezone and "
        "languages the browser reports.",
        read_only=True,
    ),
    _tool(
        "new_identity",
        "Close the browser and start a new one on a new exit with a fresh profile. If the "
        "server was started with a named profile, that profile and its exit are kept.",
        {"country": {"type": "string", "description": "Two letters, NodeMaven only."}},
    ),
]
_NAMES = {t["name"] for t in TOOLS}


class ToolError(Exception):
    """A call that failed in a way the model should read and act on."""


class Session:
    """One browser, started lazily, with the options the server was started with."""

    def __init__(self, launch_options: dict[str, Any], launcher=None) -> None:
        if launcher is None:
            from .browser import launch as launcher
        self._launch = launcher
        self._options = dict(launch_options)
        self.browser = None

    @property
    def page(self):
        if self.browser is None:
            self.browser = self._launch(**self._options)
        pages = [p for p in self.browser.context.pages if not p.is_closed()]
        page = pages[-1] if pages else self.browser.new_page()
        page.set_default_timeout(TIMEOUT_MS)
        return page

    def restart(self, country: str | None) -> None:
        if country:
            # Refuse before anything changes, so a bad country never sticks to the session.
            from .proxy import pick_source

            try:
                pick_source(self._options.get("proxy"), country)
            except (ValueError, RuntimeError) as exc:
                raise ToolError(str(exc)) from None
        self.close()
        if country:
            self._options["country"] = country

    def close(self) -> None:
        if self.browser is not None:
            try:
                self.browser.close()
            finally:
                self.browser = None


def _snapshot(page) -> str:
    text = page.aria_snapshot(mode="ai")
    head = f"url: {page.url}\ntitle: {page.title()}\n"
    if len(text) > SNAPSHOT_CHARS:
        text = text[:SNAPSHOT_CHARS] + f"\n... (cut at {SNAPSHOT_CHARS} characters)"
    return head + text


REF_TIMEOUT_MS = 5000


def _ref(args) -> str:
    ref = str(args.get("ref") or "").strip()
    if not ref:
        raise ToolError("ref is required: take one from the latest snapshot")
    return ref


def _element(page, args):
    """The element a ref names, or a ToolError a model can act on."""
    ref = _ref(args)
    # The selector rather than get_by_ref(), which Camoufox's Playwright does not have.
    target = page.locator(f"aria-ref={ref}")
    try:
        found = target.count()
    except Exception:  # noqa: BLE001 - an unknown ref can raise instead of matching nothing
        found = 0
    if not found:
        raise ToolError(f"no element {ref} on this page: take a new snapshot and use its refs")
    return target


class McpServer:
    def __init__(self, session: Session, *, stdout: IO[str] | None = None) -> None:
        self.session = session
        self._out = stdout if stdout is not None else _utf8(sys.stdout, newline="\n")

    def serve(self, stdin: IO[str] | None = None) -> None:
        stdin = stdin if stdin is not None else _utf8(sys.stdin, errors="replace")
        try:
            for line in stdin:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    self._write({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32700, "message": "parse error"}})  # fmt: skip
                    continue
                try:
                    reply = self.handle(message)
                except Exception as exc:  # noqa: BLE001 - one bad message must not end the server
                    ident = message.get("id") if isinstance(message, dict) else None
                    reply = {"jsonrpc": "2.0", "id": ident,
                             "error": {"code": -32603, "message": type(exc).__name__}}  # fmt: skip
                if reply is not None:
                    self._write(reply)
        finally:
            self.session.close()

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "invalid request"}}  # fmt: skip
        method, ident = message.get("method"), message.get("id")
        if ident is None:
            return None
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": ident,
                    "error": {"code": -32602, "message": "params must be an object"}}  # fmt: skip
        try:
            result = self._dispatch(method, params)
        except _RpcError as exc:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": exc.code, "message": str(exc)}}
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {
                "protocolVersion": asked if asked in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": _server_info(),
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            name = params.get("name")
            if name not in _NAMES:
                raise _RpcError(-32602, f"unknown tool: {name}")
            try:
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    raise ToolError("arguments must be an object")
                return getattr(self, "_t_" + name)(arguments)
            except ToolError as exc:
                return _error(str(exc))
            except Exception as exc:  # noqa: BLE001 - the model reads it and decides
                first = (str(exc).splitlines() or [""])[0][:300]
                return _error(f"{type(exc).__name__}: {first}" if first else type(exc).__name__)
        raise _RpcError(-32601, f"method not found: {method}")

    # -- tools -------------------------------------------------------------------

    def _t_open_page(self, args):
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ToolError("url must start with http:// or https://")
        page = self.session.page
        response = page.goto(url, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("load", timeout=10000)
        except Exception:  # noqa: BLE001 - a page that keeps loading is still readable
            pass
        status = response.status if response else None
        return _text(f"status: {status}\n" + _snapshot(page))

    def _t_snapshot(self, args):
        return _text(_snapshot(self.session.page))

    def _t_click(self, args):
        page = self.session.page
        _element(page, args).click(timeout=REF_TIMEOUT_MS)
        page.wait_for_timeout(500)
        return _text(_snapshot(self.session.page))

    def _t_type(self, args):
        page = self.session.page
        target = _element(page, args)
        target.click(timeout=REF_TIMEOUT_MS)
        target.press_sequentially(str(args.get("text") or ""), delay=40)
        if args.get("submit"):
            target.press("Enter")
            page.wait_for_timeout(1000)
        return _text(_snapshot(self.session.page))

    def _t_press(self, args):
        key = str(args.get("key") or "").strip()
        if not key:
            raise ToolError("key is required")
        page = self.session.page
        page.keyboard.press(key)
        page.wait_for_timeout(300)
        return _text(_snapshot(self.session.page))

    def _t_scroll(self, args):
        page = self.session.page
        sign = -1 if args.get("direction") == "up" else 1
        page.mouse.wheel(0, sign * 700)
        page.wait_for_timeout(500)
        return _text(_snapshot(page))

    def _t_back(self, args):
        page = self.session.page
        # "commit": a page restored from the back-forward cache never fires its load
        # events again, and waiting for them times out.
        if page.go_back(wait_until="commit", timeout=15000) is None and page.url == "about:blank":
            raise ToolError("nothing to go back to")
        page.wait_for_timeout(500)
        return _text(_snapshot(page))

    def _t_extract_text(self, args):
        limit = args.get("max_chars", TEXT_CHARS)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 100:
            raise ToolError("max_chars must be an integer, 100 or more")
        from .check import TEXT, evaluate_within

        text = evaluate_within(self.session.page, TEXT) or ""
        return _text(text[:limit])

    def _t_screenshot(self, args):
        png = self.session.page.screenshot(full_page=bool(args.get("full_page")))
        data = base64.b64encode(png).decode("ascii")
        return {"content": [{"type": "image", "data": data, "mimeType": "image/png"}]}

    def _t_identity(self, args):
        _ = self.session.page  # starts the browser if needed
        ident = self.session.browser.identity
        body = {
            "timezone": ident.timezone,
            "languages": ident.languages,
            "proxy": self.session.browser.proxy,
        }
        size = getattr(self.session.browser, "screen", None)
        if size:
            body["screen"] = f"{size[0]}x{size[1]}"
        if ident.exit:
            body.update(country=ident.exit.country, city=ident.exit.city)
        return _text(json.dumps(body, ensure_ascii=False))

    def _t_new_identity(self, args):
        self.session.restart(str(args.get("country") or "") or None)
        return self._t_identity({})

    def _write(self, message: dict[str, Any]) -> None:
        self._out.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._out.flush()


def _server_info() -> dict[str, Any]:
    """Name, version, and how MCP clients that show servers label it: a title and the
    NodeMaven mark (clients that do not know these fields ignore them)."""
    from . import brand

    icon = "data:image/svg+xml;base64," + base64.b64encode(brand.MARK_SVG.encode()).decode()
    return {
        "name": brand.NAME,
        "title": f"{brand.NAME} {brand.BY}",
        "version": __version__,
        "websiteUrl": brand.REPO,
        "icons": [{"src": icon, "mimeType": "image/svg+xml", "sizes": ["any"]}],
    }


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _text(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def claim_stdout() -> IO[str]:
    """Keep stdout for protocol messages and return it.

    Anything else this process prints, and anything a child process writes to its
    inherited stdout (a browser download, say), goes to stderr from here on.
    """
    sys.stdout.flush()
    fd = sys.stdout.fileno()
    protocol = os.dup(fd)
    os.dup2(sys.stderr.fileno(), fd)
    sys.stdout = sys.stderr
    return open(protocol, "w", encoding="utf-8", newline="\n", closefd=True)  # noqa: SIM115


def _utf8(stream, **kwargs):
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        return stream
    return io.TextIOWrapper(buffer, encoding="utf-8", line_buffering=True, **kwargs)
