"""The relay against a fake upstream proxy and an echo server, all on 127.0.0.1."""

import base64
import socket
import threading
import time

import pytest

import stealthmaven.relay as relay_module
from stealthmaven.relay import Relay, explain_failure


def _serve(handler):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)

    def loop():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return server, server.getsockname()[1]


def _read_head(sock):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data.decode("latin-1")


@pytest.fixture
def echo():
    def handle(conn):
        with conn:
            try:
                while data := conn.recv(4096):
                    conn.sendall(data)
            except OSError:
                pass  # the other side reset the connection on close

    server, port = _serve(handle)
    yield port
    server.close()


@pytest.fixture
def upstream(echo):
    """A proxy that wants user:pass, then tunnels to the echo server."""
    seen = []
    expected = "Basic " + base64.b64encode(b"user-session-abc:pa ss").decode()

    def handle(conn):
        with conn:
            head = _read_head(conn)
            seen.append(head)
            if f"Proxy-Authorization: {expected}" not in head:
                conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
                return
            target = socket.create_connection(("127.0.0.1", echo))
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            with target:

                def back():
                    try:
                        while data := target.recv(4096):
                            conn.sendall(data)
                    except OSError:
                        pass

                threading.Thread(target=back, daemon=True).start()
                try:
                    while data := conn.recv(4096):
                        target.sendall(data)
                except OSError:
                    pass  # the relay closed its side

    server, port = _serve(handle)
    yield port, seen
    server.close()


def _tunnel(relay_address, authority, payload=b"hello"):
    host, port = relay_address.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode())
        head = _read_head(sock)
        if " 200 " not in head.split("\r\n")[0] + " ":
            return head, b""
        sock.sendall(payload)
        # The echo can come back in more than one segment under load.
        echoed = b""
        while len(echoed) < len(payload):
            chunk = sock.recv(4096)
            if not chunk:
                break
            echoed += chunk
        return head, echoed


def test_tunnel_authenticates_upstream_and_counts_both_ways(upstream, echo):
    port, seen = upstream
    relay = Relay(
        {"server": f"http://127.0.0.1:{port}", "username": "user-session-abc", "password": "pa ss"}
    )
    address = relay.start()
    try:
        head, echoed = _tunnel(address, f"echo.test:{echo}", b"x" * 1000)
        assert head.startswith("HTTP/1.1 200")
        assert echoed == b"x" * 1000
    finally:
        relay.stop()
    assert relay.tunnels == 1
    # The CONNECT request and reply are on the wire too, so the count is above
    # the payload in both directions.
    assert relay.bytes_up > 1000 and relay.bytes_down > 1000
    assert "CONNECT echo.test" in seen[0]


def test_gateway_refusal_is_passed_through_unchanged(upstream, echo):
    port, _ = upstream
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "wrong", "password": "x"})
    address = relay.start()
    try:
        head, _ = _tunnel(address, f"echo.test:{echo}")
    finally:
        relay.stop()
    assert head.startswith("HTTP/1.1 407")
    assert relay.failures == 1 and relay.tunnels == 0
    assert relay.refusal == "HTTP/1.1 407 Proxy Authentication Required"
    assert relay.upstream_error is None  # an answer is a refusal, not a missing answer


def test_a_refusal_with_bare_line_feeds_is_recognised(echo):
    # A real gateway's answer to a wrong password, byte for byte: LF line
    # endings, then the connection closes.
    def handle(conn):
        with conn:
            _read_head(conn)
            conn.sendall(
                b"HTTP/1.1 407 Proxy Authentication Required\n"
                b'Proxy-Authenticate: Basic realm="Invalid credentials"\n'
                b"Connection: close\n\n"
            )

    server, port = _serve(handle)
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "u", "password": "x"})
    address = relay.start()
    try:
        head, _ = _tunnel(address, f"echo.test:{echo}")
    finally:
        relay.stop()
        server.close()
    assert head.startswith("HTTP/1.1 407")
    assert relay.failures == 1 and relay.tunnels == 0
    assert relay.refusal == "HTTP/1.1 407 Proxy Authentication Required"


@pytest.mark.parametrize(
    "authority",
    [
        "optimizationguide-pa.googleapis.com:443",
        "update.googleapis.com:443",  # the component updater's check
        "dl.google.com:443",
        "edgedl.me.gvt1.com:443",
    ],
)
def test_chrome_background_fetches_are_refused_locally(upstream, authority):
    port, seen = upstream
    relay = Relay({"server": f"http://127.0.0.1:{port}"})
    address = relay.start()
    try:
        head, _ = _tunnel(address, authority)
    finally:
        relay.stop()
    assert head.startswith("HTTP/1.1 403")
    assert relay.blocked == 1
    assert seen == []  # nothing reached the upstream


@pytest.mark.parametrize("host", ["www.google.com", "accounts.google.com", "fonts.googleapis.com"])
def test_hosts_that_pages_use_are_not_refused(host):
    # Chrome reaches these on its own too, but so do pages: search, sign-in, fonts.
    assert not Relay(None).is_blocked(host)


def test_direct_mode_counts_without_an_upstream(echo):
    relay = Relay(None)
    address = relay.start()
    try:
        head, echoed = _tunnel(address, f"127.0.0.1:{echo}", b"abc")
        # The relay counts a chunk after passing it on, so the echo can reach
        # the client before the last count lands.
        deadline = time.monotonic() + 5
        while relay.total < 6 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        relay.stop()
    assert head.startswith("HTTP/1.1 200") and echoed == b"abc"
    assert relay.total >= 6


def test_bytes_are_counted_per_target_host(echo):
    relay = Relay(None)
    address = relay.start()
    try:
        _tunnel(address, f"127.0.0.1:{echo}", b"a" * 300)
        _tunnel(address, f"LOCALHOST:{echo}", b"b" * 100)
        # The relay counts a chunk after passing it on, so the echo can reach
        # the client before the last count lands.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            seen = relay.hosts()
            if seen.get("127.0.0.1", 0) >= 600 and seen.get("localhost", 0) >= 200:
                break
            time.sleep(0.01)
    finally:
        relay.stop()
    hosts = relay.hosts()
    assert set(hosts) == {"127.0.0.1", "localhost"}
    assert hosts["127.0.0.1"] >= 600 and hosts["localhost"] >= 200
    assert sum(hosts.values()) == relay.total


def test_only_http_upstreams_are_accepted():
    with pytest.raises(ValueError):
        Relay({"server": "socks5://127.0.0.1:1080"})


def test_plain_http_is_forwarded_in_absolute_form_with_credentials():
    seen = []

    def handle(conn):
        with conn:
            seen.append(_read_head(conn))
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    server, port = _serve(handle)
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "u", "password": "p"})
    address = relay.start()
    host, rport = address.removeprefix("http://").split(":")
    try:
        with socket.create_connection((host, int(rport)), timeout=5) as sock:
            sock.sendall(
                b"GET http://example.com/x HTTP/1.1\r\nHost: example.com\r\n"
                b"Proxy-Authorization: Basic leaked\r\n\r\n"
            )
            reply = sock.recv(4096)
    finally:
        relay.stop()
        server.close()
    assert reply.endswith(b"ok")
    assert seen[0].startswith("GET http://example.com/x HTTP/1.1")
    assert "Basic leaked" not in seen[0]  # the browser's header is dropped, ours added
    assert "Proxy-Authorization: Basic " + base64.b64encode(b"u:p").decode() in seen[0]


def test_a_post_body_reaches_the_upstream_untouched():
    seen = []

    def handle(conn):
        with conn:
            data = b""
            while b"keep-alive: body line" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            seen.append(data)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    server, port = _serve(handle)
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "u", "password": "p"})
    address = relay.start()
    host, rport = address.removeprefix("http://").split(":")
    body = b"connection: body line\r\nproxy-x: body line\r\nkeep-alive: body line"
    try:
        with socket.create_connection((host, int(rport)), timeout=5) as sock:
            sock.sendall(
                b"POST http://example.com/form HTTP/1.1\r\nHost: example.com\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
            )
            reply = sock.recv(4096)
    finally:
        relay.stop()
        server.close()
    assert reply.endswith(b"ok")
    assert seen[0].endswith(b"\r\n\r\n" + body)


def test_a_request_that_names_no_host_is_refused():
    relay = Relay(None)
    address = relay.start()
    host, rport = address.removeprefix("http://").split(":")
    try:
        with socket.create_connection((host, int(rport)), timeout=5) as sock:
            sock.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
            reply = sock.recv(4096)
    finally:
        relay.stop()
    assert reply.startswith(b"HTTP/1.1 400")


def _closed_within(sock, seconds):
    """True when the peer closes `sock` within `seconds`."""
    sock.settimeout(seconds)
    try:
        return sock.recv(1) == b""
    except (ConnectionResetError, ConnectionAbortedError):
        return True
    except TimeoutError:
        return False


def test_stop_ends_an_open_tunnel_and_an_idle_client_at_once(echo):
    relay = Relay(None)
    host, port = relay.start().rsplit("/", 1)[1].split(":")
    tunnel = socket.create_connection((host, int(port)))
    tunnel.sendall(f"CONNECT 127.0.0.1:{echo} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    assert tunnel.recv(4096).startswith(b"HTTP/1.1 200")
    idle = socket.create_connection((host, int(port)))  # connects and says nothing
    time.sleep(0.3)
    started = time.monotonic()
    relay.stop()
    try:
        assert _closed_within(tunnel, 5), "the tunnel outlived stop()"
        assert _closed_within(idle, 5), "the idle client outlived stop()"
        assert time.monotonic() - started < 5
    finally:
        tunnel.close()
        idle.close()


def test_a_loopback_target_goes_direct_even_with_an_upstream(upstream, echo):
    # The browser sends 127.0.0.1 through its proxy setting too; no upstream can reach it.
    port, seen = upstream
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "u", "password": "p"})
    address = relay.start()
    try:
        head, echoed = _tunnel(address, f"127.0.0.1:{echo}", b"local")
    finally:
        relay.stop()
    assert head.startswith("HTTP/1.1 200") and echoed == b"local"
    assert seen == []  # the upstream never saw it


def _silent_proxy():
    """A proxy that reads the CONNECT and closes without a word - what the relay sees
    when something between it and the real proxy swallows the request."""

    def handle(conn):
        with conn:
            _read_head(conn)

    return _serve(handle)


def test_a_proxy_that_sends_no_answer_is_named(echo):
    server, port = _silent_proxy()
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "u", "password": "s3cret"})
    address = relay.start()
    try:
        head, _ = _tunnel(address, f"echo.test:{echo}")
    finally:
        relay.stop()
        server.close()
    assert head == ""  # the client only sees the connection close
    assert relay.refusal is None and relay.failures == 1 and relay.tunnels == 0
    assert relay.upstream_error == f"the proxy at 127.0.0.1:{port} sent no answer to CONNECT"


def test_a_proxy_that_cannot_be_reached_is_named(echo):
    port = _free_port()
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "u", "password": "s3cret"})
    address = relay.start()
    try:
        head, _ = _tunnel(address, f"echo.test:{echo}")
    finally:
        relay.stop()
    assert head == ""
    assert relay.refusal is None and relay.failures == 1
    assert relay.upstream_error.startswith(f"could not connect to the proxy at 127.0.0.1:{port} (")
    assert "s3cret" not in relay.upstream_error


def test_a_refusal_is_explained_without_probing(monkeypatch):
    monkeypatch.setattr(
        relay_module, "captures_all_connections", lambda *a, **k: pytest.fail("probed")
    )
    relay = Relay({"server": "http://gate.example.com:8080"})
    relay.refusal = "HTTP/1.1 402 Payment Required"
    relay.upstream_error = "the proxy at gate.example.com:8080 sent no answer to CONNECT"
    assert explain_failure(relay) == "the proxy answered: HTTP/1.1 402 Payment Required"


@pytest.mark.parametrize("captured", [True, False])
def test_the_vpn_hint_comes_only_when_any_address_connects(monkeypatch, captured):
    ports = []

    def probe(port, timeout=2.0):
        ports.append(port)
        return captured

    monkeypatch.setattr(relay_module, "captures_all_connections", probe)
    relay = Relay({"server": "http://gate.example.com:8080"})
    relay.upstream_error = "the proxy at gate.example.com:8080 sent no answer to CONNECT"
    why = explain_failure(relay)
    assert why.startswith(relay.upstream_error)
    assert ("accepts connections to any address" in why) is captured
    assert ("let gate.example.com bypass it" in why) is captured
    assert ports == [8080]  # probed on the proxy's own port


def test_a_proxy_on_this_machine_gets_no_vpn_hint(monkeypatch):
    monkeypatch.setattr(
        relay_module, "captures_all_connections", lambda *a, **k: pytest.fail("probed")
    )
    relay = Relay({"server": "http://127.0.0.1:3128"})
    relay.upstream_error = "the proxy at 127.0.0.1:3128 sent no answer to CONNECT"
    assert explain_failure(relay) == relay.upstream_error


def test_nothing_to_explain_when_the_relay_saw_nothing():
    assert explain_failure(None) is None
    assert explain_failure(Relay(None)) is None
    assert explain_failure(Relay({"server": "http://gate.example.com:8080"})) is None


def _free_port():
    """A port nothing listens on. Not a closed listener: on Linux, closing a socket
    that another thread is blocked in accept() on leaves the port listening."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def test_the_probe_reports_an_accepted_connection_and_a_refused_one(monkeypatch):
    server, port = _serve(lambda conn: conn.close())
    monkeypatch.setattr(relay_module, "UNROUTABLE", "127.0.0.1")
    try:
        assert relay_module.captures_all_connections(port)
    finally:
        server.close()
    assert not relay_module.captures_all_connections(_free_port(), timeout=5)


def test_a_proxy_that_holds_the_connect_is_named_and_stop_ends_it(echo):
    # The lookup gives up after 15 s, the relay waits 30 s for the proxy: the
    # explanation has to come from the CONNECT that is still waiting.
    hung_up = threading.Event()

    def handle(conn):
        with conn:
            _read_head(conn)
            try:
                conn.recv(1)  # returns when the relay hangs up
            except OSError:
                pass
            hung_up.set()

    server, port = _serve(handle)
    relay = Relay({"server": f"http://127.0.0.1:{port}", "username": "u", "password": "p"})
    host, rport = relay.start().removeprefix("http://").split(":")
    client = socket.create_connection((host, int(rport)), timeout=5)
    try:
        client.sendall(f"CONNECT echo.test:{echo} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        deadline = time.monotonic() + 5
        while relay.pending_upstream() != "answer" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert explain_failure(relay) == (
            f"the proxy at 127.0.0.1:{port} had not answered CONNECT when the lookup gave up"
        )
    finally:
        relay.stop()
        client.close()
    try:
        assert hung_up.wait(5), "the handshake outlived stop()"
    finally:
        server.close()
    assert relay.upstream_error is None  # stop() hanging up is not the proxy's silence


def test_a_proxy_still_being_dialled_is_named(monkeypatch):
    release = threading.Event()

    def slow_open(self, host, port):
        release.wait(5)
        raise TimeoutError("timed out")

    monkeypatch.setattr(Relay, "_open", slow_open)
    monkeypatch.setattr(relay_module, "captures_all_connections", lambda *a, **k: False)
    relay = Relay({"server": "http://gate.example.com:8080", "username": "u", "password": "p"})
    host, rport = relay.start().removeprefix("http://").split(":")
    client = socket.create_connection((host, int(rport)), timeout=5)
    try:
        client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: x\r\n\r\n")
        deadline = time.monotonic() + 5
        while relay.pending_upstream() != "connect" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert explain_failure(relay) == (
            "the proxy at gate.example.com:8080 was still not reachable when the lookup gave up"
        )
    finally:
        release.set()
        relay.stop()
        client.close()


def test_exit_explains_a_proxy_that_never_answers(monkeypatch, capsys):
    # The whole path a user sees: `stealthmaven exit` looks the exit up through the
    # relay, the proxy swallows the CONNECT, and the error says so instead of only
    # naming the lookup service's disconnect.
    from stealthmaven import cli

    server, port = _silent_proxy()
    monkeypatch.delenv("IPINFO_TOKEN", raising=False)
    try:
        code = cli.main(["exit", "--proxy", f"http://u:s3cret@127.0.0.1:{port}"])
    finally:
        server.close()
    err = capsys.readouterr().err
    assert code == 2
    assert err.strip() == (
        "error: could not read the exit's location (ipinfo.io: RemoteDisconnected); "
        f"the proxy at 127.0.0.1:{port} sent no answer to CONNECT"
    )


class _FakeSock:
    """A socket for the paths a real one reaches only by timing: a peer gone mid-send."""

    def __init__(self, reply=b"", fail_send=False):
        self.reply, self.fail_send, self.closed = reply, fail_send, False

    def sendall(self, data):
        if self.fail_send:
            raise ConnectionResetError("the peer went away")

    def recv(self, n):
        data, self.reply = self.reply, b""
        return data

    def settimeout(self, timeout):
        pass

    def shutdown(self, how):
        pass

    def close(self):
        self.closed = True


def _relay_opening(monkeypatch, upstream):
    monkeypatch.setattr(Relay, "_open", lambda self, host, port: upstream)
    return Relay({"server": "http://gate.example.com:8080", "username": "u", "password": "p"})


# Each early return before _pump closes the upstream socket and stops tracking it,
# rather than leaving it open until stop().


def test_a_plain_request_that_cannot_be_sent_closes_the_upstream(monkeypatch):
    upstream = _FakeSock(fail_send=True)
    relay = _relay_opening(monkeypatch, upstream)
    relay._forward(_FakeSock(), "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
    assert upstream.closed and not relay._live and relay.failures == 1


def test_a_refusal_the_browser_left_before_closes_the_upstream(monkeypatch):
    upstream = _FakeSock(reply=b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
    relay = _relay_opening(monkeypatch, upstream)
    relay._tunnel(_FakeSock(fail_send=True), "example.com:443")
    assert upstream.closed and not relay._live
    assert relay.failures == 1  # counted once, not again for the browser being gone
    assert relay.refusal == "HTTP/1.1 407 Proxy Authentication Required"


def test_a_tunnel_the_browser_left_before_the_200_closes_the_upstream(monkeypatch):
    upstream = _FakeSock(reply=b"HTTP/1.1 200 Connection established\r\n\r\n")
    relay = _relay_opening(monkeypatch, upstream)
    relay._tunnel(_FakeSock(fail_send=True), "example.com:443")
    assert upstream.closed and not relay._live


REFUSED = b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"
ESTABLISHED = b"HTTP/1.1 200 Connection established\r\n\r\n"


def _relay_opening_each(monkeypatch, *upstreams):
    queue = list(upstreams)
    monkeypatch.setattr(Relay, "_open", lambda self, host, port: queue.pop(0))
    monkeypatch.setattr(relay_module, "captures_all_connections", lambda *a, **k: False)
    return Relay({"server": "http://gate.example.com:8080", "username": "u", "password": "p"})


# The latest CONNECT decides what a failed lookup is blamed on: a lookup can ask more
# than one service, each through its own CONNECT.


def test_a_refusal_before_a_connect_that_went_through_explains_nothing(monkeypatch):
    relay = _relay_opening_each(monkeypatch, _FakeSock(reply=REFUSED), _FakeSock(reply=ESTABLISHED))
    relay._tunnel(_FakeSock(), "first.example:443")
    relay._tunnel(_FakeSock(fail_send=True), "second.example:443")  # stops before _pump
    assert relay.refusal == "HTTP/1.1 407 Proxy Authentication Required"  # kept as a record
    assert explain_failure(relay) is None  # but not blamed: the proxy let the last one through


def test_a_refusal_after_a_connect_that_went_through_is_explained(monkeypatch):
    relay = _relay_opening_each(monkeypatch, _FakeSock(reply=ESTABLISHED), _FakeSock(reply=REFUSED))
    relay._tunnel(_FakeSock(fail_send=True), "first.example:443")
    relay._tunnel(_FakeSock(), "second.example:443")
    assert explain_failure(relay) == (
        "the proxy answered: HTTP/1.1 407 Proxy Authentication Required"
    )


def test_a_connect_still_waiting_comes_before_an_older_refusal(monkeypatch):
    release = threading.Event()

    class _Held(_FakeSock):
        def recv(self, n):
            release.wait(5)
            return b""

    relay = _relay_opening_each(monkeypatch, _FakeSock(reply=REFUSED), _Held())
    relay._tunnel(_FakeSock(), "first.example:443")
    waiting = threading.Thread(target=relay._tunnel, args=(_FakeSock(), "second.example:443"))
    waiting.start()
    try:
        deadline = time.monotonic() + 5
        while relay.pending_upstream() != "answer" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert explain_failure(relay) == (
            "the proxy at gate.example.com:8080 had not answered CONNECT when the lookup gave up"
        )
    finally:
        release.set()
        waiting.join(5)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.8.9.1", "::1", "[::1]", "localhost",
                                  "app.localhost"])  # fmt: skip
def test_loopback_names(host):
    from stealthmaven.relay import is_loopback

    assert is_loopback(host)
    assert not is_loopback("example.com") and not is_loopback("10.0.0.1")
