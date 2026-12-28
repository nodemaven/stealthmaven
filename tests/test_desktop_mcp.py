import json

from stealthmaven_desktop.mcp import TOOLS, respond


class FakeClient:
    def __init__(self):
        self.calls = []

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        if path.startswith("/api/v1/profiles") and method == "GET":
            return {
                "profiles": [
                    {
                        "id": "a" * 32,
                        "name": "fb 01",
                        "country": "us",
                        "tags": [],
                        "status": {"state": "stopped"},
                    }
                ]
            }
        return {"state": "running", "cdp": "http://127.0.0.1:9"}

    def find(self, ref):
        rows = self.call("GET", "/api/v1/profiles")["profiles"]
        for p in rows:
            if ref in (p["id"], p["name"]):
                return p
        raise RuntimeError(f"no profile named {ref!r}")


def test_initialize_and_tools_list():
    init = respond({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init["result"]["serverInfo"]["name"] == "stealthmaven-desktop"
    listed = respond({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [t["name"] for t in listed["result"]["tools"]] == [t["name"] for t in TOOLS]


def test_start_by_name_goes_to_the_app_and_returns_the_cdp_endpoint():
    client = FakeClient()
    reply = respond(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "start_profile", "arguments": {"profile": "fb 01"}},
        },
        client_factory=lambda: client,
    )
    assert json.loads(reply["result"]["content"][0]["text"])["cdp"] == "http://127.0.0.1:9"
    assert ("POST", f"/api/v1/profiles/{'a' * 32}/start") in client.calls


def test_an_unknown_profile_is_a_tool_error_not_a_crash():
    reply = respond(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "stop_profile", "arguments": {"profile": "nope"}},
        },
        client_factory=FakeClient,
    )
    assert reply["result"]["isError"] and "nope" in reply["result"]["content"][0]["text"]


def test_notifications_get_no_reply():
    assert respond({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
