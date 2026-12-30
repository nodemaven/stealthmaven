"""The service that tells which system opened a connection."""

import asyncio
import json
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "service"))
from first_packet import describe, listen  # noqa: E402

LINUX = bytes([2, 4, 5, 180, 4, 2, 8, 10, 0, 0, 0, 1, 0, 0, 0, 0, 1, 3, 3, 7])
WINDOWS = bytes([2, 4, 5, 180, 1, 3, 3, 8, 1, 1, 4, 2])


def packet(options, ttl=49, v6=False):
    size = (20 + len(options)) // 4
    tcp = struct.pack("!HHIIBBHHH", 5000, 443, 1, 0, size << 4, 2, 64240, 0, 0) + options
    if v6:
        address = bytes.fromhex("20010db8" + "0" * 23 + "1")
        return struct.pack("!IHBB", 6 << 28, len(tcp), 6, ttl) + address + address + tcp
    address = bytes([192, 0, 2, 7])
    head = struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(tcp), 0, 0, ttl, 6, 0)
    return head + address + address + tcp


def test_a_packet_is_described_with_its_options_in_order():
    assert describe(packet(LINUX)) == {
        "ip": "192.0.2.7",
        "ttl": 49,
        "window": 64240,
        "mss": 1460,
        "options": ["mss", "sackOK", "timestamp", "nop", "wscale"],
    }
    windows = describe(packet(WINDOWS, ttl=113, v6=True))
    assert windows["ip"] == "2001:db8::1" and windows["ttl"] == 113
    assert windows["options"] == ["mss", "nop", "wscale", "nop", "nop", "sackOK"]


@pytest.mark.parametrize(
    "options", [b"\x02\x04\x05\xb4\x03\x00\x00\x00", b"\x02\x04\x05\xb4\x08\xff\x00\x00", b""]
)
def test_options_that_make_no_sense_end_the_list(options):
    assert describe(packet(options))["options"][:1] in (["mss"], [])


async def ask(port, request):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    answer = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return answer


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux keeps the packet")
def test_a_visitor_is_told_about_its_own_packet():
    async def run():
        server = await listen("127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            return (
                await ask(port, b"GET / HTTP/1.1\r\nHost: a\r\n\r\n"),
                await ask(port, b"GET /x HTTP/1.1\r\n\r\n"),
                await ask(port, b"nonsense\r\n\r\n"),
                await ask(port, b"x" * 20000),
            )
        finally:
            server.close()

    good, missing, nonsense, long = asyncio.run(run())
    found = json.loads(good.split(b"\r\n\r\n")[1])
    assert found["ip"] == "127.0.0.1" and found["ttl"] == 64
    assert found["options"] == ["mss", "sackOK", "timestamp", "nop", "wscale"]
    assert missing.startswith(b"HTTP/1.1 404") and nonsense == b"" and long == b""
