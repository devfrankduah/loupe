"""Every way a page can have Chromium make a request, each kept from this machine by the guard a rendered scan's browser
runs behind.

One page tries them all. Each way asks for a name of its own, such as fetch.loopback.test, which resolves to this
machine, so what the guard was asked for says which ways went through it, and a listener here says whether anything got
past it. The same page without the guard shows that each way does make a request.
"""

from __future__ import annotations

import os
import re
import socket
import socketserver
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from loupe_scan.local_fetch import resolve_addresses
from loupe_scan.public_proxy import public_addresses
from loupe_scan.render import RenderedPage, open_renderer

from .route_site import Route, html_route, serve_routes

# The page's own site, which the guard lets through to this machine as if it were public. Chromium takes a name under
# localhost for a secure context, as it does an https site, and a service worker needs one.
SITE = "bakery.localhost"
# The guard is told this name is at a public address the first time it asks, and at this machine's after that.
REBINDS = "rebinds.test"
LOG = "LOUPE_TEST_ADDRESS_LOG"
# Every STUN message has these four bytes, and TURN's are STUN messages.
STUN_COOKIE = b"\x21\x12\xa4\x42"
# What the names under each of these resolve to.
NOT_PUBLIC = {
    # Chromium takes any name under localhost to this machine by itself, so the same page works with no guard.
    "private.localhost": ["127.0.0.1"],
    "loopback.test": ["127.0.0.1"],
    "loopback6.test": ["::1"],
    "mapped.test": ["::ffff:127.0.0.1"],
    "mapped-metadata.test": ["::ffff:169.254.169.254"],
    "nat64.test": ["64:ff9b::7f00:1"],
    "metadata.test": ["169.254.169.254"],
    "metadata6.test": ["fd00:ec2::254"],
    "ten.test": ["10.0.0.1"],
    "office.test": ["172.16.0.1"],
    "home.test": ["192.168.1.1"],
    "carrier.test": ["100.64.0.1"],
    "link-local.test": ["fe80::1"],
    "unspecified.test": ["0.0.0.0"],
    # One public address doesn't make the other one safe.
    "mixed.test": ["93.184.216.34", "127.0.0.1"],
}


def _resolve(host: str, port: int) -> list[str]:
    if host == REBINDS:
        return ["127.0.0.1"]
    for name, addresses in NOT_PUBLIC.items():
        if host == name or host.endswith(f".{name}"):
            return addresses
    return resolve_addresses(host, port)


def _admit(host: str, port: int) -> Sequence[str]:
    """The guard's check with the names above, noting each host it's asked for. It runs in the renderer's process."""
    with open(os.environ[LOG], "a", encoding="utf-8") as log:
        log.write(f"{host}\n")
        log.flush()
        first_time = Path(log.name).read_text(encoding="utf-8").split().count(host) == 1
    if host == SITE or (host == REBINDS and first_time):
        return ["127.0.0.1"]
    return public_addresses(_resolve)(host, port)


class _Heard(list[str]):
    """The Host of each HTTP request that reached this machine, and the way for whatever else did, which names no host."""


class _TcpHandler(socketserver.BaseRequestHandler):
    server: _TcpServer

    def handle(self) -> None:
        connection: socket.socket = self.request
        connection.settimeout(5)
        try:
            data = connection.recv(65_536)
            host = re.search(rb"\r\nhost: ([^\r:]+)", data, re.IGNORECASE)
            if host is not None:
                self.server.heard.append(host[1].decode("latin-1"))
                connection.sendall(b"HTTP/1.1 204 No Content\r\nconnection: close\r\n\r\n")
            elif data:
                self.server.heard.append("turn" if STUN_COOKIE in data else "something else over TCP")
        except OSError:
            pass


class _TcpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], heard: _Heard) -> None:
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.heard = heard
        super().__init__(address, _TcpHandler)


class _UdpHandler(socketserver.BaseRequestHandler):
    server: _UdpServer

    def handle(self) -> None:
        self.server.heard.append("stun" if STUN_COOKIE in self.request[0][:8] else "webtransport")


class _UdpServer(socketserver.UDPServer):
    def __init__(self, address: tuple[str, int], heard: _Heard) -> None:
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.heard = heard
        super().__init__(address, _UdpHandler)


@contextmanager
def _listener() -> Iterator[tuple[int, _Heard]]:
    """A port of this machine's, over TCP and UDP, IPv4 and IPv6, and what reaches it."""
    heard = _Heard()
    first = _TcpServer(("127.0.0.1", 0), heard)
    port = int(first.server_address[1])
    servers: list[socketserver.BaseServer] = [
        first,
        _TcpServer(("::1", port), heard),
        _UdpServer(("127.0.0.1", port), heard),
        _UdpServer(("::1", port), heard),
    ]
    threads = [threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    try:
        yield port, heard
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


# Each way of making a request, as HTML with TO for the address. The ones only a script has are in SCRIPTED.
IN_HTML = {
    "img": '<img src="TO" alt="">',
    "script": '<script src="TO"></script>',
    "stylesheet": '<link rel="stylesheet" href="TO">',
    "import": '<style>@import "TO";</style>',
    "background": '<p style="background: url(TO)">Bread.</p>',
    "font": '<style>@font-face { font-family: f; src: url(TO); }</style><p style="font-family: f">Bread.</p>',
    "iframe": '<iframe src="TO"></iframe>',
    "object": '<object data="TO"></object>',
    "embed": '<embed src="TO">',
    "video": '<video src="TO" autoplay></video>',
    "audio": '<audio src="TO" autoplay></audio>',
    "preload": '<link rel="preload" as="fetch" href="TO" crossorigin>',
    "prefetch": '<link rel="prefetch" href="TO">',
    "modulepreload": '<link rel="modulepreload" href="TO">',
    "preconnect": '<link rel="preconnect" href="TO">',
    "framed-refresh": """<iframe srcdoc='<meta http-equiv="refresh" content="0; url=TO">'></iframe>""",
    "redirect": '<img src="/to?TO" alt="">',
    "framed-redirect": '<iframe src="/to?TO"></iframe>',
}
SCRIPTED = {
    "fetch": 'fetch("TO").catch(() => {})',
    "fetch-no-cors": 'fetch("TO", { mode: "no-cors", method: "POST", body: "x" }).catch(() => {})',
    "fetch-redirect": 'fetch("/to?TO", { mode: "no-cors" }).catch(() => {})',
    "xhr": 'const x = new XMLHttpRequest(); x.open("GET", "TO"); x.send()',
    "beacon": 'navigator.sendBeacon("TO", "x")',
    "event-source": 'new EventSource("TO")',
    "websocket": 'new WebSocket("TO".replace("http", "ws"))',
    "dynamic-import": 'import("TO").catch(() => {})',
    "worker": 'new Worker(URL.createObjectURL(new Blob([`fetch("TO").catch(() => {})`])))',
    "worker-import": 'new Worker(URL.createObjectURL(new Blob([`importScripts("TO")`])))',
    "form": """const f = document.createElement("form"); f.action = "TO"; f.method = "post"; f.target = "post";
        document.body.append(Object.assign(document.createElement("iframe"), { name: "post" }), f); f.submit()""",
    "ping": """const a = document.createElement("a"); a.href = "#here"; a.ping = "TO"; document.body.append(a);
        a.click()""",
    "service-worker": 'navigator.serviceWorker.register("/worker.js?TO")',
    # These three don't speak HTTP, so an HTTP proxy only sees them if the browser hands them over.
    "stun": """const s = new RTCPeerConnection({ iceServers: [{ urls: "stun:HOST" }] }); s.createDataChannel("x");
        s.createOffer().then((offer) => s.setLocalDescription(offer))""",
    "turn": """const t = new RTCPeerConnection({ iceServers: [
        { urls: "turn:HOST?transport=tcp", username: "u", credential: "p" }] }); t.createDataChannel("x");
        t.createOffer().then((offer) => t.setLocalDescription(offer))""",
    "webtransport": 'new WebTransport("https://HOST/").ready.catch(() => {})',
}


@pytest.fixture(scope="module")
def chromium() -> None:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


def _page(targets: dict[str, str]) -> str:
    """A page that makes a request in each way to its target, a URL."""

    def fill(way: str, code: str) -> str:
        return code.replace("TO", targets[way]).replace("HOST", urlsplit(targets[way]).netloc)

    tags = "".join(fill(way, html) for way, html in IN_HTML.items())
    scripts = "\n".join(f"try {{ {fill(way, code)} }} catch {{}}" for way, code in SCRIPTED.items())
    return f"<!doctype html><title>Bakery</title><p>Bread.</p>{tags}<script>fetch('/last');\n{scripts}</script>"


WAYS = (*IN_HTML, *SCRIPTED)
# preconnect opens a connection and sends nothing over it.
SAYS_NOTHING = {"preconnect"}
# These go over UDP, which no HTTP proxy carries, so with one the browser has to give them up.
OVER_UDP = {"stun", "webtransport"}


@contextmanager
def _bakery(targets: dict[str, str], done: Callable[[], bool]) -> Iterator[str]:
    """The page's own site, which redirects to its targets and serves the service worker. One request of
    the page's stays open until done, since a busy machine can take longer over the rest than a render waits for the
    network to go quiet."""
    with serve_routes({"/": html_route(_page(targets)), "/last": Route(status=404, until=done)}) as site:
        for target in targets.values():
            site.routes[f"/to?{target}"] = Route(status=302, headers={"location": target})
        site.routes[f"/worker.js?{targets['service-worker']}"] = Route(
            body=b"""self.addEventListener("install", (event) => event.waitUntil(
                fetch(new URL(location).search.slice(1), { mode: "no-cors" }).catch(() => {})))""",
            headers={"content-type": "text/javascript"},
        )
        yield f"http://{SITE}:{site.base_url.rsplit(':', 1)[1]}/"


def _asked(log: Path) -> set[str]:
    return set(log.read_text(encoding="utf-8").split())


@pytest.fixture
def asked_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    expected = set(WAYS) - SAYS_NOTHING
    log = tmp_path / "asked.txt"
    log.touch()
    monkeypatch.setenv(LOG, str(log))
    return log


def _refused(page: RenderedPage) -> int:
    """How many requests the page's note says the guard refused."""
    counts = [int(note.split(" ")[1]) for note in page.notes if note.startswith("refused ")]
    return sum(counts)


    through_the_guard = set(WAYS) - SAYS_NOTHING - OVER_UDP

    def asked() -> set[str]:
        return {name.removesuffix(".private.localhost") for name in _asked(asked_log)} - {SITE}

def test_without_the_guard_each_way_reaches_this_machine(chromium: None) -> None:
    with _listener() as (port, heard):

        def reached() -> set[str]:
            return {name.removesuffix(".private.localhost") for name in heard}

        targets = {way: f"http://{way}.private.localhost:{port}/" for way in WAYS}
        with _bakery(targets, lambda: expected <= reached()) as url, open_renderer(None) as renderer:
            renderer.render(url)
    assert reached() == expected


def test_with_the_guard_no_way_reaches_this_machine(chromium: None, asked_log: Path) -> None:
    with _listener() as (port, heard):
        targets = {way: f"http://{way}.private.localhost:{port}/" for way in WAYS}
        with _bakery(targets, lambda: through_the_guard <= asked()) as url:
            with open_renderer(None, public_only=True, admit=_admit) as renderer:
                page = renderer.render(url)
    assert heard == []
    assert asked() == through_the_guard
    assert _refused(page) >= len(through_the_guard)


def test_no_address_that_isnt_public_is_reached_however_its_written(chromium: None, asked_log: Path) -> None:
    written = ["127.0.0.1", "127.1", "2130706433", "0x7f.1", "localhost", "[::1]", "[::ffff:127.0.0.1]", "0.0.0.0"]
    with _listener() as (port, heard):
        images = "".join(
            f'<img src="http://{host}:{port}/{n}" alt="">' for n, host in enumerate([*NOT_PUBLIC, *written])
        )
        with open_renderer(None, public_only=True, admit=_admit) as renderer:
            page = renderer.render_html(f"http://{SITE}/", f"<!doctype html><p>Bread.</p>{images}")
    assert heard == []
    assert _asked(asked_log) == {*NOT_PUBLIC, "127.0.0.1", "localhost", "::1", "::ffff:7f00:1", "0.0.0.0"}
    assert _refused(page) == len(NOT_PUBLIC) + len(written)


def test_a_name_is_checked_again_for_every_request(chromium: None, asked_log: Path) -> None:
    # DNS rebinding: the first answer stands in for a public address, and the second is this machine's.
    with serve_routes({"/first": html_route("<p>first</p>"), "/second": html_route("<p>second</p>")}) as site:
        base = f"http://{REBINDS}:{site.base_url.rsplit(':', 1)[1]}"
        get = '(path) => fetch(path, { mode: "no-cors" })'
        site.routes["/"] = html_route(
            f"<!doctype html><p>Bread.</p><script>const get = {get}; "
            f'get("{base}/first").then(() => get("{base}/second")).catch(() => {{}})</script>'
        )
        with open_renderer(None, public_only=True, admit=_admit) as renderer:
            page = renderer.render(site.base_url.replace("127.0.0.1", SITE) + "/")
        assert [path for path in site.requested() if path != "/favicon.ico"] == ["/", "/first"]
    assert _refused(page) == 1


@pytest.mark.parametrize(
    "leave",
    ['<script>location = "TO"</script>', '<meta http-equiv="refresh" content="0; url=TO">'],
    ids=["script", "refresh"],
)
def test_a_page_cant_take_the_browser_to_this_machine(chromium: None, asked_log: Path, leave: str) -> None:
    with _listener() as (port, heard):
        html = f"<!doctype html><p>Bread.</p>{leave.replace('TO', f'http://leave.private.localhost:{port}/')}"
        with open_renderer(None, public_only=True, admit=_admit) as renderer:
            page = renderer.render_html(f"http://{SITE}/", html)
    assert heard == []
    assert page.stopped_navigations == 1
