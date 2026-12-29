"""Tells a visitor what the first packet of its own connection looked like.

The packet that opens a TCP connection shows the system of the device that sent it. Behind a
proxy that is the exit. Linux keeps the packet for whoever accepts the connection, so this
needs neither root nor a packet capture. Nothing may stand in front of it, such as Caddy or
Cloudflare: their packet would be the one it sees. It writes no log.

    python3 first_packet.py --port 80 [--cert cert.pem --key key.pem]

GET / answers {"ip", "ttl", "window", "mss", "options"}.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import ssl
import struct

TCP_SAVE_SYN, TCP_SAVED_SYN = 27, 28  # Linux; Python has no names for them
OPTIONS = {0: "eol", 1: "nop", 2: "mss", 3: "wscale", 4: "sackOK", 8: "timestamp"}
MAX_CONNECTIONS = 500
SECONDS = 10.0


def describe(packet: bytes) -> dict:
    """The sender's address, the TTL left and the TCP options, in the order they came."""
    if packet[0] >> 4 == 4:
        start, ttl, sender = (packet[0] & 15) * 4, packet[8], packet[12:16]
    else:
        start, ttl, sender = 40, packet[7], packet[8:24]
    tcp = packet[start:]
    rest = tcp[20 : (tcp[12] >> 4) * 4]
    names, mss = [], None
    while rest:
        kind = rest[0]
        names.append(OPTIONS.get(kind, str(kind)))
        if kind == 0:
            break
        size = 1 if kind == 1 else rest[1] if len(rest) > 1 else 0
        if size < 1 or (kind != 1 and size < 2) or size > len(rest):
            break  # cut short or made up: what was read so far stands
        if kind == 2 and size == 4:
            mss = struct.unpack("!H", rest[2:4])[0]
        rest = rest[size:]
    return {
        "ip": str(ipaddress.ip_address(sender)),
        "ttl": ttl,
        "window": struct.unpack("!H", tcp[14:16])[0],
        "mss": mss,
        "options": names,
    }


class Service:
    def __init__(self) -> None:
        self.open = 0

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.open += 1
        try:
            if self.open <= MAX_CONNECTIONS:
                await asyncio.wait_for(self._answer(reader, writer), SECONDS)
        except (OSError, ValueError, EOFError, asyncio.TimeoutError, asyncio.LimitOverrunError):
            pass  # a visitor that left, stalled or sent something else
        finally:
            self.open -= 1
            writer.close()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        method, path, _ = head.split(b"\r\n")[0].split(b" ", 2)
        status, body = "404 Not Found", {"error": "GET / is all there is"}
        if method == b"GET" and path == b"/":
            sock = writer.get_extra_info("socket")
            packet = sock.getsockopt(6, TCP_SAVED_SYN, 512)
            status, body = "200 OK", describe(packet)
        data = json.dumps(body).encode()
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(data)}\r\nCache-Control: no-store\r\n"
            "Connection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()


async def listen(host: str | None, port: int, tls: ssl.SSLContext | None = None) -> asyncio.Server:
    more = {"ssl": tls, "ssl_handshake_timeout": SECONDS} if tls else {}
    server = await asyncio.start_server(
        Service().serve, host, port, limit=8192, backlog=512, start_serving=False, **more
    )
    for sock in server.sockets:
        sock.setsockopt(6, TCP_SAVE_SYN, 1)
    await server.start_serving()
    return server


async def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    args.add_argument("--host", default=None, help="the address to listen on; all by default")
    args.add_argument("--port", type=int, default=80)
    args.add_argument("--cert")
    args.add_argument("--key")
    given = args.parse_args()
    logging.getLogger("asyncio").setLevel(logging.CRITICAL)  # its warnings name visitors
    tls = None
    if given.cert:
        tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        tls.load_cert_chain(given.cert, given.key)
    server = await listen(given.host, given.port, tls)
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
