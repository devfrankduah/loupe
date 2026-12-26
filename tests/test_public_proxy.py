"""The proxy that keeps a guarded rendered scan's browser to public addresses.

Every server here is on 127.0.0.1, which the proxy refuses. A made-up name,
allowed.test, stands in for a public site: the tests' admit function lets it
through to 127.0.0.1, so a request that reaches the server shows what was
let through, and one that doesn't shows what was refused.
"""

from __future__ import annotations

import socket
import socketserver
import threading
import time
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
import requests

from loupe_scan.local_fetch import FetchedHtml, FetchError
from loupe_scan.public_proxy import PublicOnlyProxy, public_addresses

from .route_site import Route, RouteSite, html_route, serve_routes

ALLOWED = "allowed.test"


def _admit(host: str, port: int) -> Sequence[str]:
    if host == ALLOWED:
        return ["127.0.0.1"]
    return public_addresses()(host, port)


@pytest.fixture
def site() -> Iterator[RouteSite]:
    routes = {
        "/ok": html_route("<p>ok</p>"),
        "/ok?x=1": html_route("<p>ok</p>"),
        "/ok.png": Route(body=b"\x89PNG\r\n\x1a\n", headers={"content-type": "image/png"}),
        "/hop": Route(status=302, headers={"location": "/placeholder"}),
    }
    with serve_routes(routes) as served:
        served.routes["/hop"] = Route(status=302, headers={"location": served.url("/after-hop")})
        yield served


def _port(site: RouteSite) -> int:
    return int(site.base_url.rsplit(":", 1)[1])


def _through(proxy: PublicOnlyProxy, url: str) -> requests.Response:
    session = requests.Session()
    session.trust_env = False
    return session.get(url, proxies={"http": proxy.url}, timeout=10, allow_redirects=False)


def test_a_public_host_is_reached_at_its_checked_address_with_its_name_kept(site: RouteSite) -> None:
    with PublicOnlyProxy(_admit) as proxy:
        response = _through(proxy, f"http://{ALLOWED}:{_port(site)}/ok?x=1")
        assert (response.status_code, response.text, proxy.refused) == (200, "<p>ok</p>", 0)
    path, headers = site.requests[-1]
    assert path == "/ok?x=1"
    assert headers["host"] == f"{ALLOWED}:{_port(site)}"
    assert headers["connection"] == "close" and "proxy-connection" not in headers


def test_bytes_sent_along_with_a_tunnels_request_go_through_it(site: RouteSite) -> None:
    authority = f"{ALLOWED}:{_port(site)}"
    inside = f"GET /ok HTTP/1.1\r\nhost: {authority}\r\nconnection: close\r\n\r\n"
    with PublicOnlyProxy(_admit) as proxy:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=10) as client:
            client.sendall(f"CONNECT {authority} HTTP/1.1\r\n\r\n{inside}".encode())
            answer = b""
            while chunk := client.recv(65_536):
                answer += chunk
    assert answer.endswith(b"<p>ok</p>")


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_a_request_to_this_machine_is_refused_and_never_sent(site: RouteSite, host: str) -> None:
    with PublicOnlyProxy(_admit) as proxy:
        response = _through(proxy, f"http://{host}:{_port(site)}/ok")
        assert response.status_code == 403 and "non-public address" in response.text
        assert proxy.refused == 1
    assert site.requests == []


def test_proxy_and_connection_headers_stop_at_the_proxy(site: RouteSite) -> None:
    port = _port(site)
    head = (
        f"GET http://{ALLOWED}:{port}/ok HTTP/1.1\r\nhost: {ALLOWED}:{port}\r\nproxy-connection: keep-alive\r\n"
        "connection: keep-alive\r\nproxy-authorization: Basic c2VjcmV0\r\nkeep-alive: 30\r\n\r\n"
    )
    with PublicOnlyProxy(_admit) as proxy:
        connection, _ = _raw(proxy, head.encode())
        connection.close()
    _, headers = site.requests[-1]
    assert "proxy-authorization" not in headers and "proxy-connection" not in headers and "keep-alive" not in headers
    assert headers["connection"] == "close"


def test_the_default_check_refuses_this_machine_and_a_name_that_doesnt_resolve() -> None:
    admit = public_addresses(resolve=lambda host, port: [])
    with pytest.raises(FetchError):
        admit("nowhere.test", 80)
    with pytest.raises(FetchError):
        public_addresses()("127.0.0.1", 80)
    assert public_addresses(resolve=lambda host, port: ["93.184.216.34"])("example.test", 443) == ["93.184.216.34"]


def _raw(proxy: PublicOnlyProxy, data: bytes) -> tuple[socket.socket, bytes]:
    connection = socket.create_connection(("127.0.0.1", proxy.port), timeout=10)
    connection.sendall(data)
    return connection, connection.recv(65_536)


def test_a_tunnel_opens_only_to_a_public_host(site: RouteSite) -> None:
    port = _port(site)
    with PublicOnlyProxy(_admit) as proxy:
        tunnel, reply = _raw(proxy, f"CONNECT {ALLOWED}:{port} HTTP/1.1\r\nhost: {ALLOWED}:{port}\r\n\r\n".encode())
        with tunnel:
            assert reply == b"HTTP/1.1 200 Connection Established\r\n\r\n"
            tunnel.sendall(f"GET /ok HTTP/1.1\r\nhost: {ALLOWED}\r\nconnection: close\r\n\r\n".encode())
            answer = b""
            while chunk := tunnel.recv(65_536):
                answer += chunk
        assert answer.startswith(b"HTTP/1.0 200") or answer.startswith(b"HTTP/1.1 200")
        assert answer.endswith(b"<p>ok</p>")
        refused, reply = _raw(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        refused.close()
        assert reply.startswith(b"HTTP/1.1 403 Forbidden")
        assert proxy.refused == 1
    assert site.requested() == ["/ok"]


@pytest.mark.parametrize(
    "request_head",
    [
        b"NONSENSE\r\n\r\n",
        b"GET ftp://allowed.test/x HTTP/1.1\r\n\r\n",
        b"CONNECT user@allowed.test:443 HTTP/1.1\r\n\r\n",
        b"GET /relative HTTP/1.1\r\n\r\n",
    ],
)
def test_a_request_it_cant_read_is_refused_as_bad(request_head: bytes) -> None:
    with PublicOnlyProxy(_admit) as proxy:
        connection, reply = _raw(proxy, request_head)
        connection.close()
    assert reply.startswith(b"HTTP/1.1 400 Bad Request")


@pytest.mark.parametrize("method", ["GET", "CONNECT"])
@pytest.mark.parametrize(
    "host",
    ["127.1", "2130706433", "0x7f000001", "0.0.0.0", "localhost.", "[::]", "[::ffff:127.0.0.1]"],
)
def test_other_ways_to_write_this_machines_address_are_refused(site: RouteSite, method: str, host: str) -> None:
    authority = f"{host}:{_port(site)}"
    target = authority if method == "CONNECT" else f"http://{authority}/ok"
    with PublicOnlyProxy() as proxy:
        connection, reply = _raw(proxy, f"{method} {target} HTTP/1.1\r\nhost: {authority}\r\n\r\n".encode())
        connection.close()
        assert reply.startswith(b"HTTP/1.1 403 Forbidden")
        assert proxy.refused == 1
    assert site.requests == []


@pytest.mark.parametrize("method", ["GET", "CONNECT"])
def test_a_name_that_answers_differently_after_the_check_is_connected_to_where_it_passed(
    site: RouteSite, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    # DNS rebinding: a public address for the check, then this machine's. Each request looks the name up once, and the
    # connection goes to the address itself, so the second answer is only ever checked.
    public = "93.184.216.34"
    answers = iter([[public], ["127.0.0.1"]])
    connected: list[str] = []
    connect = socket.create_connection

    def record(address: tuple[str, int], timeout: float | None = None) -> socket.socket:
        if address[1] == proxy.port:
            return connect(address, timeout)
        connected.append(address[0])
        raise OSError("nothing leaves this machine in a test")

    authority = f"rebind.test:{_port(site)}"
    target = authority if method == "CONNECT" else f"http://{authority}/ok"
    request = f"{method} {target} HTTP/1.1\r\nhost: {authority}\r\n\r\n".encode()
    with PublicOnlyProxy(public_addresses(lambda host, port: next(answers))) as proxy:
        monkeypatch.setattr(socket, "create_connection", record)
        statuses = []
        for _ in range(2):
            connection, reply = _raw(proxy, request)
            connection.close()
            statuses.append(reply.split(b" ")[1])
    assert statuses == [b"502", b"403"]
    assert connected == [public]
    assert site.requests == []


def test_a_host_is_reached_at_its_next_address_when_one_wont_connect(site: RouteSite) -> None:
    # The site listens on 127.0.0.1 only, so the first address refuses.
    def two_addresses(host: str, port: int) -> Sequence[str]:
        return ["::1", "127.0.0.1"]

    with PublicOnlyProxy(two_addresses) as proxy:
        assert _through(proxy, f"http://{ALLOWED}:{_port(site)}/ok").text == "<p>ok</p>"


def test_an_oversized_head_gets_no_answer() -> None:
    with PublicOnlyProxy(_admit) as proxy:
        connection, reply = _raw(proxy, b"GET http://allowed.test/ HTTP/1.1\r\nx: " + b"a" * 70_000)
        connection.close()
    assert reply == b""


# In Chromium


def test_a_guarded_render_lets_the_browser_reach_public_addresses_only(
    chromium: None, site: RouteSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loupe_scan.render import open_renderer

    # Playwright sends loopback through a proxy by default unless this is set; loupe mustn't depend on that.
    monkeypatch.setenv("PLAYWRIGHT_DISABLE_FORCED_CHROMIUM_PROXIED_LOOPBACK", "1")

    port = _port(site)
    local = f"127.0.0.1:{port}"
    html = f"""<!doctype html><html><head><title>Guarded</title></head><body>
<p>Visible text for the scan to read.</p>
<img src="http://{ALLOWED}:{port}/ok.png" alt="">
<img src="http://{local}/private.png" alt="">
<img src="http://{ALLOWED}:{port}/hop" alt="">
<iframe src="http://localhost:{port}/frame" title="frame"></iframe>
<script>
fetch("http://{local}/api").catch(function () {{}});
try {{ new WebSocket("ws://{local}/socket"); }} catch (error) {{}}
</script>
</body></html>"""
    with open_renderer(None, public_only=True, admit=_admit) as renderer:
        rendered = renderer.render_html(f"http://{ALLOWED}:{port}/page", html)
    requested = set(site.requested())
    # The public image and the public hop were fetched; the hop's redirect to this machine wasn't followed.
    assert {"/ok.png", "/hop"} <= requested
    assert requested.isdisjoint({"/private.png", "/after-hop", "/frame", "/api", "/socket"}), requested
    notes = [note for note in rendered.notes if note.startswith("refused ")]
    assert len(notes) == 1 and "non-public address" in notes[0]


def _stun_packets(public_only: bool) -> int:
    """How many UDP packets a page's WebRTC connection sends to a STUN listener on this machine."""
    from loupe_scan.render import open_renderer

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(0.2)
        port = listener.getsockname()[1]
        html = f"""<p>Visible text for the scan to read.</p><script>
const connection = new RTCPeerConnection({{iceServers: [{{urls: "stun:127.0.0.1:{port}"}}]}});
connection.createDataChannel("probe");
connection.createOffer().then(function (offer) {{ return connection.setLocalDescription(offer); }});
</script>"""
        renderer = open_renderer(None, public_only=True, admit=_admit) if public_only else open_renderer(None)
        with renderer as opened:
            opened.render_html(f"http://{ALLOWED}/page", html)
        packets = 0
        for _ in range(10):
            try:
                listener.recvfrom(2048)
                packets += 1
            except socket.timeout:
                pass
        return packets


def test_a_guarded_page_cant_send_webrtc_packets_around_the_proxy(chromium: None) -> None:
    # WebRTC sends UDP itself, which an HTTP proxy never sees, so a page could probe this machine's network with STUN.
    assert _stun_packets(public_only=False) > 0
    assert _stun_packets(public_only=True) == 0


def test_an_unguarded_render_is_unchanged(chromium: None, site: RouteSite) -> None:
    from loupe_scan.render import open_renderer

    html = f'<p>Visible text for the scan to read.</p><img src="{site.url("/ok.png")}" alt="">'
    with open_renderer(None) as renderer:
        rendered = renderer.render_html(site.url("/page"), html)
    assert "/ok.png" in site.requested()
    assert not any(note.startswith("refused ") for note in rendered.notes)


def test_a_remote_browser_cant_be_guarded() -> None:
    from loupe_scan.render import RenderSetupError, open_renderer

    with pytest.raises(RenderSetupError, match="only local Chromium"):
        with open_renderer("wss://browser.example/", public_only=True):
            pass


def test_loupe_mcp_guards_its_rendered_scans_unless_private_addresses_are_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("mcp")
    from contextlib import contextmanager

    from mcp.server.mcpserver.exceptions import ToolError

    from loupe_scan import mcp_server
    from loupe_scan.errors import SetupError
    from loupe_scan.mcp_server import PageScanner, ServerSettings
    from loupe_scan.render import RenderSettings

    opened: list[dict[str, Any]] = []

    @contextmanager
    def fake_open_renderer(endpoint: str | None, **options: Any) -> Iterator[None]:
        opened.append({"endpoint": endpoint, **options})
        raise SetupError("stop here")
        yield None

    monkeypatch.setattr(mcp_server, "open_renderer", fake_open_renderer)
    monkeypatch.setattr(mcp_server, "fetch_with_address", lambda source, url: FetchedHtml("<p>x</p>", url))

    def note(message: str) -> None:
        return None

    for allow in (False, True):
        scanner = PageScanner(ServerSettings(allow_private_addresses=allow), environment={}, on_note=note)
        with pytest.raises(ToolError):
            scanner.scan("https://example.test/", render=True)
    # The server's notices reach the person running it, a failed sandbox among them.
    assert opened == [
        {"endpoint": None, "settings": RenderSettings(), "public_only": True, "on_note": note},
        {"endpoint": None, "settings": RenderSettings(), "public_only": False, "on_note": note},
    ]


# A proxy in the environment, which the command line's and the Python API's guard sends requests on to.

PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


class _Upstream(socketserver.ThreadingTCPServer):
    """A stand-in for a proxy in the environment: it records each request's head, answers a plain request with "ok",
    and answers a CONNECT with 200 and then echoes what comes through the tunnel."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self) -> None:
        self.heads: list[str] = []
        # What a CONNECT is answered with: 200, or a refusal such as 407.
        self.connect_answer = b"HTTP/1.1 200 Connection Established\r\n\r\n"
        super().__init__(("127.0.0.1", 0), _UpstreamHandler)

    @property
    def url(self) -> str:
        return f"http://user:p%40ss@127.0.0.1:{self.server_address[1]}"


class _UpstreamHandler(socketserver.BaseRequestHandler):
    server: _Upstream

    def handle(self) -> None:
        connection: socket.socket = self.request
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = connection.recv(4096)
            if not chunk:
                return
            data += chunk
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        self.server.heads.append(head)
        if head.startswith("CONNECT "):
            connection.sendall(self.server.connect_answer)
            if not self.server.connect_answer.startswith(b"HTTP/1.1 200"):
                return
            echoed = connection.recv(4096)
            connection.sendall(echoed)
        else:
            connection.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\nok")


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Upstream]:
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    server = _Upstream()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("HTTP_PROXY", server.url)
    monkeypatch.setenv("HTTPS_PROXY", server.url)
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _public_name(host: str, port: int) -> Sequence[str]:
    if host == "bakery.test":
        return ["93.184.216.34"]
    return _admit(host, port)


def test_a_plain_request_goes_on_to_the_proxy_with_its_credentials_once_its_host_passes(upstream: _Upstream) -> None:
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        response = _through(proxy, "http://bakery.test/menu?day=1")
    assert (response.status_code, response.text) == (200, "ok")
    (head,) = upstream.heads
    lines = head.split("\r\n")
    assert lines[0] == "GET http://bakery.test:80/menu?day=1 HTTP/1.1"
    # user:p@ss, as the URL's percent-encoding gives it.
    assert "proxy-authorization: Basic dXNlcjpwQHNz" in lines


def test_a_tunnel_is_asked_of_the_proxy_and_carries_the_browsers_bytes(upstream: _Upstream) -> None:
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=10) as client:
            client.sendall(b"CONNECT bakery.test:443 HTTP/1.1\r\nhost: bakery.test:443\r\n\r\n")
            assert client.recv(4096).startswith(b"HTTP/1.1 200")
            client.sendall(b"hello through the tunnel")
            assert client.recv(4096) == b"hello through the tunnel"
    (head,) = upstream.heads
    assert head.split("\r\n") == [
        "CONNECT bakery.test:443 HTTP/1.1",
        "host: bakery.test:443",
        "proxy-authorization: Basic dXNlcjpwQHNz",
    ]


def test_a_tunnel_with_no_port_asked_for_goes_to_443(upstream: _Upstream) -> None:
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        client, reply = _raw(proxy, b"CONNECT bakery.test HTTP/1.1\r\n\r\n")
        client.close()
    assert reply.startswith(b"HTTP/1.1 200")
    assert upstream.heads[0].startswith("CONNECT bakery.test:443 ")


def test_a_proxy_with_no_credentials_is_sent_none(upstream: _Upstream, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{upstream.server_address[1]}")
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        client, reply = _raw(proxy, b"CONNECT bakery.test:443 HTTP/1.1\r\n\r\n")
        client.close()
    assert reply.startswith(b"HTTP/1.1 200")
    assert upstream.heads == ["CONNECT bakery.test:443 HTTP/1.1\r\nhost: bakery.test:443"]


def test_a_tunnel_to_port_80_goes_by_the_proxy_for_http(upstream: _Upstream, monkeypatch: pytest.MonkeyPatch) -> None:
    # A browser asks for one for a plain websocket. HTTPS_PROXY names a proxy that would refuse it.
    monkeypatch.setenv("HTTPS_PROXY", "socks5://127.0.0.1:1")
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        client, reply = _raw(proxy, b"CONNECT bakery.test:80 HTTP/1.1\r\n\r\n")
        client.close()
    assert reply.startswith(b"HTTP/1.1 200")
    assert upstream.heads[0].startswith("CONNECT bakery.test:80 ")


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(b"HTTP/1.1 407 Proxy Authentication Required\r\ncontent-length: 0\r\n\r\n", id="refused"),
        pytest.param(b"", id="closed without a word"),
        pytest.param(b"HTTP/1.1\r\n\r\n", id="no status"),
        pytest.param(b"HTTP/1.1 200 OK\r\n\r\nbytes the site never sent", id="more than an answer"),
    ],
)
def test_a_tunnel_the_proxy_doesnt_open_fails_and_carries_nothing(upstream: _Upstream, answer: bytes) -> None:
    upstream.connect_answer = answer
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=10) as client:
            client.sendall(b"CONNECT bakery.test:443 HTTP/1.1\r\nhost: bakery.test:443\r\n\r\n")
            received = b""
            while chunk := client.recv(4096):
                received += chunk
    head, _, body = received.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 502") and body == b""


def test_a_private_host_is_refused_before_the_proxy_hears_of_it(upstream: _Upstream, site: RouteSite) -> None:
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        response = _through(proxy, f"http://127.0.0.1:{_port(site)}/ok")
        assert response.status_code == 403 and proxy.refused == 1
    assert upstream.heads == [] and site.requests == []


def test_no_proxy_and_loupe_mcps_guard_go_straight_to_the_checked_address(
    upstream: _Upstream, site: RouteSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"http://{ALLOWED}:{_port(site)}/ok"
    with PublicOnlyProxy(_admit) as proxy:
        assert _through(proxy, url).text == "<p>ok</p>"
    monkeypatch.setenv("NO_PROXY", ALLOWED)
    with PublicOnlyProxy(_admit, use_environment_proxy=True) as proxy:
        assert _through(proxy, url).text == "<p>ok</p>"
    assert upstream.heads == [] and len(site.requests) == 2


def test_a_guarded_render_sends_the_browsers_requests_on_to_the_proxy_after_the_check(
    chromium: None, upstream: _Upstream
) -> None:
    from loupe_scan.render import open_renderer

    html = '<p>Visible text for the scan to read.</p><img src="/loaf.png" alt="">'
    with open_renderer(None, public_only=True, admit=_public_name, use_environment_proxy=True) as renderer:
        renderer.render_html("http://bakery.test/", html)
    assert [head.split("\r\n")[0] for head in upstream.heads] == ["GET http://bakery.test:80/loaf.png HTTP/1.1"]


@pytest.mark.parametrize("scheme", ["https", "socks5"])
def test_a_proxy_that_isnt_plain_http_is_refused(
    upstream: _Upstream, monkeypatch: pytest.MonkeyPatch, scheme: str
) -> None:
    # The stand-in is listening there, so a proxy taken for plain http would reach it.
    monkeypatch.setenv("HTTP_PROXY", f"{scheme}://127.0.0.1:{upstream.server_address[1]}")
    with PublicOnlyProxy(_public_name, use_environment_proxy=True) as proxy:
        assert _through(proxy, "http://bakery.test/menu").status_code == 502
    assert upstream.heads == []


def test_closing_the_proxy_doesnt_keep_a_scan_waiting() -> None:
    # Every guarded render opens one and closes it. The server's own default has it look for a shutdown twice a second.
    started = time.monotonic()
    for _ in range(6):
        with PublicOnlyProxy(_admit):
            pass
    assert time.monotonic() - started < 1.5
