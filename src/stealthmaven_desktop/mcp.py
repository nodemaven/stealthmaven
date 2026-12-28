"""MCP server over stdio: lets an AI agent list, start and stop profiles.

It talks to the running app through the local API (port and token from
`api.json`), so the app stays the one owner of profiles and browsers. A started
profile returns its CDP endpoint; page work then goes through any CDP client,
or through stealthmaven's own MCP tools.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from typing import Any

from . import __version__
from .store import home

PROTOCOL = "2025-06-18"

TOOLS = [
    {
        "name": "list_profiles",
        "description": "List browser profiles with their proxy country, tags and state.",
        "inputSchema": {"type": "object", "properties": {"tag": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "start_profile",
        "description": "Start a profile by name or id. Returns its CDP endpoint for automation.",
        "inputSchema": {
            "type": "object",
            "properties": {"profile": {"type": "string"}},
            "required": ["profile"],
        },
    },
    {
        "name": "stop_profile",
        "description": "Stop a running profile by name or id.",
        "inputSchema": {
            "type": "object",
            "properties": {"profile": {"type": "string"}},
            "required": ["profile"],
        },
    },
]


class AppClient:
    def __init__(self, info: dict):
        self.base = f"http://127.0.0.1:{info['port']}"
        self.token = info["token"]

    @classmethod
    def from_home(cls) -> AppClient:
        path = home() / "api.json"
        if not path.exists():
            raise RuntimeError("stealthmaven desktop is not running; start the app first")
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=150) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(json.loads(exc.read() or b"{}").get("error", str(exc))) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("stealthmaven desktop is not answering; is the app open?") from exc

    def find(self, ref: str) -> dict:
        profiles = self.call("GET", "/api/v1/profiles")["profiles"]
        for p in profiles:
            if ref in (p["id"], p["name"]):
                return p
        raise RuntimeError(f"no profile named {ref!r}")


def handle(client_factory, tool: str, args: dict) -> str:
    client = client_factory()
    if tool == "list_profiles":
        query = f"?tag={args['tag']}" if args.get("tag") else ""
        rows = client.call("GET", f"/api/v1/profiles{query}")["profiles"]
        return json.dumps(
            [
                {
                    "name": p["name"],
                    "id": p["id"],
                    "country": p["country"],
                    "tags": p["tags"],
                    "state": p["status"]["state"],
                }
                for p in rows
            ]
        )
    profile = client.find(args.get("profile", ""))
    if tool == "start_profile":
        return json.dumps(client.call("POST", f"/api/v1/profiles/{profile['id']}/start"))
    if tool == "stop_profile":
        return json.dumps(client.call("POST", f"/api/v1/profiles/{profile['id']}/stop"))
    raise RuntimeError(f"unknown tool {tool}")


def respond(message: dict, client_factory=AppClient.from_home) -> dict | None:
    method, mid = message.get("method"), message.get("id")
    if mid is None:
        return None  # a notification
    if method == "initialize":
        result: Any = {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "stealthmaven-desktop", "version": __version__},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = message.get("params") or {}
        try:
            text = handle(client_factory, params.get("name", ""), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}]}
        except RuntimeError as exc:
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        reply = respond(message)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0
