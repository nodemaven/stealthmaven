"""A loopback CONNECT relay that authenticates upstream and counts the wire.

The browser is pointed at 127.0.0.1 with no credentials; the relay opens each
tunnel to the real proxy with `Proxy-Authorization` and copies bytes both ways.
It solves two problems at once:

- **Traffic.** Summing `Content-Length` misses headers, TLS overhead and chunked
  responses, so it undercounts what a provider bills. Counting sockets counts
  what the gateway sees.
- **Credentials.** Chrome takes none in `--proxy-server`, so a driver that
  talks to Chrome over raw CDP cannot use an authenticated proxy without this.

It never retries (a failed tunnel fails in the browser exactly as it would
without the relay), never touches the bytes inside a tunnel (TLS is end to end,
so the target sees the browser's own handshake), and never logs the header it
builds, which is base64 and not encryption.

A few hosts are refused locally, because no page needs them and every byte
they fetch is billed proxy traffic: Chrome's Optimization Guide and its
component updater, which a fresh profile otherwise uses to download models and
data files of its own. The updater is stopped at its check: refused on its
download hosts, it falls back to a mirror on www.google.com, which pages need.
"""

from __future__ import annotations

import base64
import ipaddress
import select
import socket
import threading
from urllib.parse import urlsplit

CONNECT_TIMEOUT = 30.0
IDLE_TIMEOUT = 120.0
#: How often an open tunnel looks up from its sockets to see whether stop() was called.
POLL_S = 1.0
CHUNK = 65536
MAX_HEAD_BYTES = 65536
VENDOR_FETCH = frozenset(
    {
        "optimizationguide-pa.googleapis.com",
        # Chrome's component updater. Its check (update2/json) names the files
        # to download; a fresh profile then fetches about 9 MB of them. Refused
        # on the download hosts below, the same files come from
        # www.google.com/dl/..., which cannot be refused, so the check itself is.
        "update.googleapis.com",
        "dl.google.com",
        ".gvt1.com",
    }
)


class Relay:
    """One upstream identity on a loopback port.

    `upstream` is a Playwright-style proxy dict (`server`, optional `username`
    and `password`) with an `http://` server, or None to connect directly - the
    counting is the same either way.
    """

    def __init__(self, upstream: dict[str, str] | None, *, block_hosts=VENDOR_FETCH) -> None:
        self._auth = ""
        self._upstream_addr = None
        self._upstream_name = ""
        if upstream is not None:
            parts = urlsplit(upstream["server"])
            if parts.scheme != "http":
                raise ValueError(f"the relay speaks HTTP to the upstream proxy, not {parts.scheme}")
            self._upstream_addr = (parts.hostname, parts.port or 80)
            self._upstream_name = _authority(*self._upstream_addr)
            if upstream.get("username"):
                pair = f"{upstream['username']}:{upstream.get('password', '')}".encode()
                self._auth = f"Proxy-Authorization: Basic {base64.b64encode(pair).decode()}\r\n"
        self.block_hosts = frozenset(block_hosts)
        self._lock = threading.Lock()
        self.bytes_up = 0
        self.bytes_down = 0
        self.tunnels = 0
        self.failures = 0
        self.blocked = 0
        self._hosts: dict[str, int] = {}
        #: Status line of the last CONNECT the upstream proxy refused, such as
        #: `HTTP/1.1 402 traffic exhausted`. The browser only reports a failed
        #: tunnel; this is the proxy's reason.
        self.refusal: str | None = None
        #: Why the last connection to the upstream proxy got no answer at all: it
        #: could not be opened, or the proxy sent nothing back to the CONNECT. Names
        #: the proxy's host and port, never its credentials. A proxy that answers
        #: with a status lands in `refusal` instead.
        self.upstream_error: str | None = None
        #: Connections to the upstream proxy still being opened, and CONNECTs sent to
        #: it still waiting for an answer.
        self._dialing = 0
        self._awaiting = 0
        #: Whether the latest attempt to CONNECT through the upstream went through
        #: (None before any). `refusal` and `upstream_error` keep the last failure
        #: whenever it happened; this says whether one has succeeded since.
        self._last_connect_ok: bool | None = None
        self._server: socket.socket | None = None
        self._threads: list[threading.Thread] = []
        #: Client and upstream sockets in use, closed by stop().
        self._live: set[socket.socket] = set()
        self._closing = threading.Event()
        #: Whether a port of this machine is to look closed to pages.
        self._hidden = lambda port: False
        self._port = 0

    # -- lifecycle -------------------------------------------------------------

    def start(self) -> str:
        """Listen on a free loopback port and return `http://127.0.0.1:<port>`."""
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(64)
        server.settimeout(0.5)
        self._server = server
        self._port = server.getsockname()[1]
        thread = threading.Thread(target=self._accept_loop, name="stealthmaven-relay", daemon=True)
        thread.start()
        self._threads.append(thread)
        return self.url

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def hide(self, hidden) -> None:
        """Make ports of this machine look closed to pages when `hidden(port)` is true.
        A page that scans this machine must not find out what runs the browser. The
        relay's own port is always hidden."""
        self._hidden = hidden

    def stop(self) -> None:
        """Stop listening and end every open tunnel now, so no authenticated upstream
        connection outlives the browser."""
        self._closing.set()
        if self._server is not None:
            _close(self._server)
            self._server = None
        with self._lock:
            open_now = list(self._live)
            self._live.clear()
        for sock in open_now:
            # shutdown() first: on Linux close() alone does not wake a thread blocked
            # in recv() on the socket, and the peer is never told.
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            _close(sock)

    def __enter__(self) -> Relay:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def pending_upstream(self) -> str | None:
        """What a connection to the upstream proxy is waiting for right now:
        "answer" (a CONNECT was sent), "connect" (it is still being opened), or None."""
        with self._lock:
            if self._awaiting:
                return "answer"
            if self._dialing:
                return "connect"
        return None

    @property
    def total(self) -> int:
        with self._lock:
            return self.bytes_up + self.bytes_down

    def hosts(self) -> dict[str, int]:
        """Bytes both ways per target host, the CONNECT exchange included.

        A plain-HTTP connection the browser keeps alive for requests to other
        hosts is counted under its first host; that traffic is a few small
        revocation checks and redirects."""
        with self._lock:
            return dict(self._hosts)

    # -- serving ---------------------------------------------------------------

    def _accept_loop(self) -> None:
        while not self._closing.is_set():
            try:
                client, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            # An accepted socket does not inherit the listener's timeout: without one,
            # a local client that connects and sends nothing would hold a thread forever.
            client.settimeout(CONNECT_TIMEOUT)
            with self._lock:
                self._live.add(client)
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        try:
            head = _read_head(client)
            if not head:
                return
            line = _first_line(head)
            method, _, rest = line.partition(" ")
            if method.upper() == "CONNECT":
                self._tunnel(client, rest.split(" ", 1)[0])
            else:
                self._forward(client, head)
        except Exception:
            # Counted, never narrated: a traceback would carry the request line.
            with self._lock:
                self.failures += 1
        finally:
            with self._lock:
                self._live.discard(client)
            _close(client)

    def _open(self, host: str, port: int) -> socket.socket:
        sock = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
        sock.settimeout(CONNECT_TIMEOUT)
        return sock

    def _open_direct(self, host: str, port: int) -> socket.socket:
        """A connection from this machine itself. To a hidden port it is a connection to
        a port that really is closed, so that it fails the same way and as slowly."""

        def hidden() -> bool:
            return port == self._port or self._hidden(port)

        if is_loopback(host) and hidden():
            return self._open(host, _closed_port())
        sock = self._open(host, port)
        # A public name can point at this machine too.
        if is_loopback(sock.getpeername()[0]) and not is_loopback(host) and hidden():
            _close(sock)
            raise ConnectionRefusedError("hidden port")
        return sock

    def _open_upstream(self) -> socket.socket:
        with self._lock:
            self._dialing += 1
        try:
            upstream = self._open(*self._upstream_addr)
        except OSError as exc:
            if not self._closing.is_set():
                self._last_connect_ok = False
                self.upstream_error = (
                    f"could not connect to the proxy at {self._upstream_name} "
                    f"({type(exc).__name__})"
                )
            raise
        finally:
            with self._lock:
                self._dialing -= 1
        with self._lock:
            # From here stop() ends it, handshake included: an authenticated
            # connection must not outlive the browser waiting for an answer.
            self._live.add(upstream)
        return upstream

    def _drop(self, upstream: socket.socket) -> None:
        """Close an upstream socket that will not reach _pump, and stop tracking it."""
        with self._lock:
            self._live.discard(upstream)
        _close(upstream)

    def _refuse(self, client: socket.socket) -> None:
        with self._lock:
            self.blocked += 1
        try:
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        except OSError:
            pass

    def is_blocked(self, host: str) -> bool:
        """Whether `host` is refused: an exact entry, or a `.suffix` entry
        matching the host or any of its subdomains."""
        host = host.lower()
        if host in self.block_hosts:
            return True
        return any(
            entry.startswith(".") and (host.endswith(entry) or host == entry[1:])
            for entry in self.block_hosts
        )

    def _fail(self) -> None:
        with self._lock:
            self.failures += 1

    def _tunnel(self, client: socket.socket, authority: str) -> None:
        host, port = _split_authority(authority, 443)
        if self.is_blocked(host):
            self._refuse(client)
            return
        try:
            if self._upstream_addr is None or is_loopback(host):
                upstream = self._open_direct(host, port)
            else:
                upstream = self._handshake(client, authority, host)
                if upstream is None:
                    return
        except OSError:  # the socket could not be opened, so there is nothing to close
            self._fail()
            return
        with self._lock:
            self.tunnels += 1
        try:
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        except OSError:
            self._drop(upstream)
            return
        self._pump(client, upstream, host)

    def _handshake(self, client: socket.socket, authority: str, host: str) -> socket.socket | None:
        """CONNECT through the upstream proxy. The socket on a 200; otherwise None,
        with the reason recorded, the socket closed and the proxy's own answer passed
        to the browser."""
        upstream = self._open_upstream()
        request = (
            f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n"
            f"{self._auth}Proxy-Connection: Keep-Alive\r\n\r\n"
        ).encode()
        with self._lock:
            self._awaiting += 1
        try:
            try:
                upstream.sendall(request)
                self._count(up=len(request), host=host)
            except OSError:
                pass  # the read below finds the socket closed and returns nothing
            reply = _read_head(upstream)
        finally:
            with self._lock:
                self._awaiting -= 1
        self._count(down=len(reply), host=host)
        if _status(reply) == 200:
            self._last_connect_ok = True
            return upstream
        # Pass the gateway's own answer through: its status is the evidence (a bad
        # parameter is 406 or 407 on some gateways).
        self._fail()
        self.refusal = _first_line(reply)[:200] or None
        if not self._closing.is_set():  # stop() hanging up is not the proxy's doing
            self._last_connect_ok = False
            if not reply:
                self.upstream_error = (
                    f"the proxy at {self._upstream_name} sent no answer to CONNECT"
                )
        self._drop(upstream)
        if reply:
            try:
                client.sendall(reply.encode("latin-1"))
            except OSError:
                pass  # the browser left; the refusal is recorded all the same
        return None

    def _forward(self, client: socket.socket, head: str) -> None:
        """Plain HTTP in absolute-URI form (revocation checks, http:// redirects),
        one request per connection."""
        target = urlsplit(head.split("\r\n", 1)[0].split(" ")[1])
        host = (target.hostname or "").lower()
        if not host:  # origin-form ("GET / HTTP/1.1"): not a proxy request, nowhere to send it
            try:
                client.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            return
        if self.is_blocked(host):
            self._refuse(client)
            return
        # Only the head is rewritten: bytes after its blank line are the body's.
        head, blank, body = head.partition("\r\n\r\n")
        # One request per connection: the browser may reuse a proxy connection
        # for another host, and the next request would bypass the checks above
        # and go to this host's server. `Connection: close` makes the server end
        # it after the answer, so the browser opens a new one. An Upgrade
        # (WebSocket) keeps its own headers: it becomes one stream to this host.
        lines = [ln for ln in head.split("\r\n") if not ln.lower().startswith("proxy-")]
        if not any(ln.lower().startswith("upgrade:") for ln in lines[1:]):
            lines = [
                ln for ln in lines if not ln.lower().startswith(("connection:", "keep-alive:"))
            ]
            lines.insert(1, "Connection: close")
        upstream = None
        try:
            if self._upstream_addr is None or is_loopback(host):
                upstream = self._open_direct(target.hostname, target.port or 80)
                path = target.path or "/"
                if target.query:
                    path += "?" + target.query
                method, _, rest = lines[0].partition(" ")
                lines[0] = f"{method} {path} {rest.rsplit(' ', 1)[-1]}"
                rebuilt = "\r\n".join(lines) + blank + body
            else:
                upstream = self._open_upstream()
                rebuilt = lines[0] + "\r\n" + self._auth + "\r\n".join(lines[1:]) + blank + body
            data = rebuilt.encode("latin-1")
            upstream.sendall(data)
            self._count(up=len(data), host=host)
        except OSError:
            if upstream is not None:
                self._drop(upstream)
            self._fail()
            return
        self._pump(client, upstream, host)

    def _pump(self, client: socket.socket, upstream: socket.socket, host: str) -> None:
        """Copy both ways until either end closes, counting per chunk so a
        keep-alive tunnel's bytes land on the page that used them."""
        client.settimeout(None)
        upstream.settimeout(None)
        with self._lock:
            self._live.add(upstream)
        idle = 0.0
        try:
            while not self._closing.is_set() and idle < IDLE_TIMEOUT:
                readable, _, broken = select.select(
                    [client, upstream], [], [client, upstream], POLL_S
                )
                if broken:
                    break
                if not readable:
                    idle += POLL_S
                    continue
                idle = 0.0
                for source in readable:
                    data = source.recv(CHUNK)
                    if not data:
                        return
                    if source is client:
                        upstream.sendall(data)
                        self._count(up=len(data), host=host)
                    else:
                        client.sendall(data)
                        self._count(down=len(data), host=host)
        except (OSError, ValueError):  # ValueError: a socket closed by stop()
            pass
        finally:
            with self._lock:
                self._live.discard(upstream)
            _close(upstream)

    def _count(self, *, up: int = 0, down: int = 0, host: str = "") -> None:
        with self._lock:
            self.bytes_up += up
            self.bytes_down += down
            if host:
                self._hosts[host] = self._hosts.get(host, 0) + up + down


def _closed_port() -> int:
    """A port nothing on this machine listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def is_loopback(host: str) -> bool:
    """This machine: 127.0.0.0/8, ::1 or localhost. The browser sends such requests
    through its proxy setting too, and an upstream proxy cannot reach them, so the
    relay connects them itself; they never leave the machine."""
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


#: An address from a block reserved for documentation (RFC 5737): no host on the
#: internet answers it, so only something on this machine can accept a connection to it.
UNROUTABLE = "203.0.113.1"


def captures_all_connections(port: int, timeout: float = 2.0) -> bool:
    """Whether something between this machine and the internet accepts TCP
    connections to any address.

    A VPN client that captures traffic on a TUN device and terminates TCP itself
    accepts a connection before it knows whether the far end exists, so a
    connection to UNROUTABLE succeeds; so does a transparent proxy on the network.
    The probe cannot tell the two apart. Either way every connection to the upstream
    proxy goes through it, and what it does with it decides whether the proxy ever
    sees it. Opens one connection and sends nothing.
    """
    try:
        sock = socket.create_connection((UNROUTABLE, port), timeout=timeout)
    except OSError:
        return False
    _close(sock)
    return True


def explain_failure(relay: Relay | None) -> str | None:
    """What the relay saw of its upstream proxy, for the message of a lookup that
    failed through it: the proxy's own refusal, or why no answer came. None when
    it saw nothing - the failure was then past the proxy.

    Call it before relay.stop(): the lookup gives up sooner than the relay waits
    for the proxy, and a CONNECT still waiting is part of the answer."""
    if relay is None:
        return None
    # The latest attempt decides: a CONNECT still waiting, then whether the last one
    # went through - an older failure explains nothing after that - then what failed.
    name, waiting = relay._upstream_name, relay.pending_upstream()
    if waiting == "answer":
        reason = f"the proxy at {name} had not answered CONNECT when the lookup gave up"
    elif waiting == "connect":
        reason = f"the proxy at {name} was still not reachable when the lookup gave up"
    elif relay._last_connect_ok:
        return None
    elif relay.refusal:  # the gateway's own status line: 407 wrong password, 402 no traffic
        return f"the proxy answered: {relay.refusal}"
    else:
        reason = relay.upstream_error
    if not reason:
        return None
    host, port = relay._upstream_addr
    # A proxy on this machine is reached over loopback, which no TUN device carries.
    if not is_loopback(host) and captures_all_connections(port):
        reason += (
            "; something between this machine and the internet accepts connections to any "
            f"address (one to {UNROUTABLE}, which nothing on the internet answers, succeeded) - "
            "a VPN client in TUN mode here, or a transparent proxy on the network - so the "
            f"connection to the proxy went through it: let {host} bypass it"
        )
    return reason


def _read_head(sock: socket.socket) -> str:
    """Read a message head, up to the blank line that ends it.

    A bare LF ends a line too (RFC 9112 section 2.2 allows it), and the
    NodeMaven gateway frames its refusals that way. Every spelling of the
    blank line ends in `\\n\\n` or `\\n\\r\\n`. A head cut short by the
    peer closing is returned empty, never parsed.
    """
    buffer = b""
    while b"\n\n" not in buffer and b"\n\r\n" not in buffer:
        try:
            chunk = sock.recv(CHUNK)
        except OSError:
            return ""
        if not chunk:
            return ""
        buffer += chunk
        if len(buffer) > MAX_HEAD_BYTES:
            return ""
    return buffer.decode("latin-1")


def _first_line(head: str) -> str:
    return head.split("\n", 1)[0].rstrip("\r")


def _status(reply: str) -> int:
    parts = _first_line(reply).split(" ")
    return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0


def _authority(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _split_authority(authority: str, default_port: int) -> tuple[str, int]:
    if authority.startswith("["):
        host, _, rest = authority[1:].partition("]")
        port = rest.lstrip(":")
    else:
        host, _, port = authority.rpartition(":") if ":" in authority else (authority, "", "")
    return host.lower(), int(port) if port.isdigit() else default_port


def _close(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError:
        pass
