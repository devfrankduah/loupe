"""A public-only fetcher connects to the address that passed its check, and nowhere else.

A name can answer the check with a public address and the connection a
moment later with a private one (DNS rebinding). These tests stand a local
server behind made-up names to show the connection goes where the check
said, with the name kept in the Host header, in SNI and in the certificate
check.
"""

from __future__ import annotations

import shutil
import socket
import ssl
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import io

import pytest
import requests
import urllib3
import urllib3.util.connection

from loupe_scan.local_fetch import (
    CheckedAddresses,
    FetchError,
    FetchLimits,
    LocalFetcher,
    NonPublicAddressError,
    ca_bundle_from_environment,
    checked_session,
)

from .conftest import NetworkAccessError
from .fakes import make_response
from .route_site import Route, html_route, serve_routes

# A public address, which the tests' network guard refuses to connect to.
PUBLIC = "93.184.216.34"


def test_a_request_connects_to_the_checked_address_and_keeps_the_sites_name_in_the_host_header() -> None:
    with serve_routes({"/page": html_route("<p>ok</p>")}) as site:
        port = int(site.base_url.rsplit(":", 1)[1])
        checked = CheckedAddresses()
        checked.remember("rebind.test", port, ["127.0.0.1"])
        response = checked_session(checked).get(f"http://rebind.test:{port}/page", timeout=5)
        assert response.status_code == 200
        assert site.requests[-1][1]["host"] == f"rebind.test:{port}"


def test_a_host_that_wasnt_checked_is_never_connected_to() -> None:
    with serve_routes({"/page": html_route("<p>ok</p>")}) as site:
        with pytest.raises(requests.ConnectionError, match="wasn't checked"):
            checked_session(CheckedAddresses()).get(site.url("/page"), timeout=5)
        assert site.requests == []


def test_each_checked_address_is_tried_in_turn() -> None:
    with serve_routes({"/page": html_route("<p>ok</p>")}) as site:
        port = int(site.base_url.rsplit(":", 1)[1])
        checked = CheckedAddresses()
        # Nothing listens on ::1 at this port, so the second address is the one that answers.
        checked.remember("rebind.test", port, ["::1", "127.0.0.1"])
        assert checked_session(checked).get(f"http://rebind.test:{port}/page", timeout=5).status_code == 200


# Public addresses that never answer: the fake below times out every attempt on them, so nothing is sent anywhere.
SILENT = ("93.184.216.34", "2606:2800:21f:cb07:6820:80da:af6b:8b2c", "93.184.216.35")


def _silent_addresses(monkeypatch: pytest.MonkeyPatch, *, wait: float = 0) -> list[tuple[str, float]]:
    """Make each attempt on a SILENT address time out, after wait times its timeout, and record every attempt's
    address and the time it was given."""
    attempts: list[tuple[str, float]] = []
    real = urllib3.util.connection.create_connection

    def create_connection(address: tuple[str, int], timeout: Any = None, *args: Any, **kwargs: Any) -> socket.socket:
        attempts.append((address[0], timeout))
        if address[0] in SILENT:
            time.sleep(timeout * wait)
            raise TimeoutError("timed out")
        return real(address, timeout, *args, **kwargs)

    monkeypatch.setattr(urllib3.util.connection, "create_connection", create_connection)
    return attempts


def test_an_address_that_times_out_is_followed_by_the_next_checked_one(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = _silent_addresses(monkeypatch)
    with serve_routes({"/page": html_route("<p>ok</p>")}) as site:
        port = int(site.base_url.rsplit(":", 1)[1])
        checked = CheckedAddresses()
        checked.remember("rebind.test", port, [SILENT[0], "127.0.0.1"])
        assert checked_session(checked).get(f"http://rebind.test:{port}/page", timeout=4).status_code == 200
    assert [address for address, _ in attempts] == [SILENT[0], "127.0.0.1"]
    # The first gets half the connect time, and the last whatever remains.
    assert attempts[0][1] == pytest.approx(2, abs=0.1)
    assert attempts[1][1] == pytest.approx(4, abs=0.1)


def test_when_every_address_fails_the_request_gets_one_error_and_no_other_address_is_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = _silent_addresses(monkeypatch)
    checked = CheckedAddresses()
    checked.remember("rebind.test", 80, list(SILENT))
    with pytest.raises(requests.ConnectTimeout, match=r"Connection to rebind\.test timed out"):
        checked_session(checked).get("http://rebind.test/page", timeout=3)
    assert [address for address, _ in attempts] == list(SILENT)


def test_when_every_address_refuses_the_error_says_it_couldnt_connect() -> None:
    with serve_routes({"/page": html_route("<p>ok</p>")}) as site:
        port = int(site.base_url.rsplit(":", 1)[1])
    # The server has stopped, so nothing listens on either address.
    checked = CheckedAddresses()
    checked.remember("rebind.test", port, ["::1", "127.0.0.1"])
    with pytest.raises(requests.ConnectionError, match="Failed to establish a new connection") as caught:
        checked_session(checked).get(f"http://rebind.test:{port}/page", timeout=3)
    assert not isinstance(caught.value, requests.ConnectTimeout)


def test_every_attempt_together_stays_within_the_connect_time(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = _silent_addresses(monkeypatch, wait=1)
    checked = CheckedAddresses()
    checked.remember("rebind.test", 80, list(SILENT))
    started = time.monotonic()
    with pytest.raises(requests.ConnectTimeout):
        checked_session(checked).get("http://rebind.test/page", timeout=0.6)
    # Each of the three given the whole 0.6 s would take 1.8.
    assert time.monotonic() - started < 1.5
    assert [address for address, _ in attempts] == list(SILENT)
    assert sum(given for _, given in attempts) <= 0.61


def test_an_attempt_that_overruns_its_time_leaves_none_for_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    # A system slow to give up on a connection can take longer than it was given.
    attempts = _silent_addresses(monkeypatch, wait=2.5)
    checked = CheckedAddresses()
    checked.remember("rebind.test", 80, list(SILENT))
    with pytest.raises(requests.ConnectTimeout):
        checked_session(checked).get("http://rebind.test/page", timeout=0.4)
    assert [address for address, _ in attempts] == [SILENT[0]]


def test_a_page_whose_addresses_never_answer_fails_within_its_own_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = _silent_addresses(monkeypatch, wait=1)
    fetcher = LocalFetcher(
        respect_robots=False,
        public_only=True,
        resolve=lambda host, port: list(SILENT),
        limits=FetchLimits(connect_timeout_seconds=10, total_seconds=0.6),
    )
    started = time.monotonic()
    with pytest.raises(FetchError, match=r"^Fetching https://bakery\.example/ failed: it took more than 0\.6 s$"):
        fetcher.fetch_html("https://bakery.example/")
    assert time.monotonic() - started < 1.5
    assert [address for address, _ in attempts] == list(SILENT)


def test_a_page_whose_addresses_all_time_out_says_it_couldnt_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    _silent_addresses(monkeypatch)
    fetcher = LocalFetcher(respect_robots=False, public_only=True, resolve=lambda host, port: list(SILENT))
    with pytest.raises(FetchError, match=r"^Fetching https://bakery\.example/ failed: couldn't connect within 10 s$"):
        fetcher.fetch_html("https://bakery.example/")


def test_proxy_settings_in_the_environment_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    with serve_routes({"/page": html_route("<p>ok</p>")}) as site:
        port = int(site.base_url.rsplit(":", 1)[1])
        checked = CheckedAddresses()
        checked.remember("rebind.test", port, ["127.0.0.1"])
        assert checked_session(checked).get(f"http://rebind.test:{port}/page", timeout=5).status_code == 200


def test_a_name_that_rebinds_to_this_machine_after_the_check_cant_reach_it() -> None:
    # The check sees a public address for localhost, as a rebinding name would
    # answer it. Looking localhost up again to connect would reach the server
    # below; connecting to the address the check passed goes out to PUBLIC,
    # which the tests' network guard stops.
    routes = {"/robots.txt": Route(status=404), "/page": html_route("<p>secret</p>")}
    with serve_routes(routes) as site:
        fetcher = LocalFetcher(public_only=True, resolve=lambda host, port: [PUBLIC])
        with pytest.raises(NetworkAccessError, match=PUBLIC):
            fetcher.fetch_html(site.url("/page").replace("127.0.0.1", "localhost"))
        assert site.requests == []


class _Answers:
    """Answers each URL from a table, without connecting anywhere."""

    def __init__(self, answers: dict[str, requests.Response]) -> None:
        self.answers = answers
        # The proxies each request was sent with, in order.
        self.proxies: list[dict[str, str] | None] = []

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str],
        timeout: tuple[float, float],
        stream: bool,
        allow_redirects: bool,
        proxies: dict[str, str] | None = None,
    ) -> requests.Response:
        self.proxies.append(proxies)
        response = self.answers[url]
        if response.raw is None:
            response.raw = io.BytesIO()
        return response


def test_a_robots_txt_redirect_is_checked_and_remembered_like_any_other_address() -> None:
    session = _Answers(
        {
            "http://shop.test/robots.txt": make_response(301, headers={"location": "http://robots.test/robots.txt"}),
            "http://robots.test/robots.txt": make_response(404),
        }
    )
    fetcher = LocalFetcher(public_only=True, resolve=lambda host, port: [PUBLIC], session=session)
    fetcher.admit("http://shop.test/page")
    assert fetcher.checked_addresses.lookup("robots.test", 80) == (PUBLIC,)
    assert fetcher.checked_addresses.lookup("SHOP.test.", 80) == (PUBLIC,)


def test_a_malformed_port_is_a_fetch_error_before_any_connection() -> None:
    with pytest.raises(FetchError, match="couldn't find"):
        LocalFetcher(public_only=True, resolve=lambda host, port: [PUBLIC]).fetch_html("http://rebind.test:99999/")


@contextmanager
def _tls_server(directory: Path, name: str) -> Iterator[tuple[int, Path, list[str]]]:
    """A local HTTPS server with a certificate for name only, recording the server name each client sent."""
    if shutil.which("openssl") is None:
        pytest.skip("openssl isn't installed")
    key, certificate = directory / "key.pem", directory / "certificate.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            f"/CN={name}",
            "-addext",
            f"subjectAltName=DNS:{name}",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
    )
    names: list[str] = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)

    def record(connection: ssl.SSLObject | ssl.SSLSocket, server_name: str | None, _: ssl.SSLContext) -> None:
        names.append(server_name or "")

    context.sni_callback = record

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b"ok"
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], certificate, names
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_https_sends_and_verifies_the_sites_name_while_connecting_to_the_checked_address(tmp_path: Path) -> None:
    with _tls_server(tmp_path, "rebind.test") as (port, certificate, names):
        checked = CheckedAddresses()
        checked.remember("rebind.test", port, ["127.0.0.1"])
        checked.remember("other.test", port, ["127.0.0.1"])
        session = checked_session(checked)
        assert session.get(f"https://rebind.test:{port}/", verify=str(certificate), timeout=5).text == "ok"
        assert names == ["rebind.test"]
        # The certificate is for rebind.test only, so a request for another name fails its check.
        with pytest.raises(requests.exceptions.SSLError):
            session.get(f"https://other.test:{port}/", verify=str(certificate), timeout=5)
        assert names == ["rebind.test", "other.test"]


# Proxies and CA bundles in the environment

PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
CA_BUNDLE_VARIABLES = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE")


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """monkeypatch, with no proxy or CA bundle set in the environment to begin with."""
    for name in (*PROXY_VARIABLES, *CA_BUNDLE_VARIABLES):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    return monkeypatch


def _page(html: str) -> requests.Response:
    response = make_response(200, html)
    response.raw = urllib3.HTTPResponse(body=io.BytesIO(html.encode("utf-8")), preload_content=False)
    return response


def _fetch_through(session: _Answers, url: str, *, address: str = PUBLIC, use_environment_proxy: bool = True) -> str:
    fetcher = LocalFetcher(
        public_only=True,
        respect_robots=False,
        resolve=lambda host, port: [address],
        session=session,
        use_environment_proxy=use_environment_proxy,
    )
    return fetcher.fetch_html(url)


def test_a_proxy_in_the_environment_gets_a_request_once_its_host_passes_the_check(
    environment: pytest.MonkeyPatch,
) -> None:
    environment.setenv("HTTPS_PROXY", "http://proxy.corp.test:3128")
    environment.setenv("HTTP_PROXY", "http://plain.corp.test:8080")
    session = _Answers({url: _page("<p>x</p>") for url in ("https://shop.test/", "http://shop.test/")})
    assert _fetch_through(session, "https://shop.test/") == "<p>x</p>"
    assert _fetch_through(session, "http://shop.test/") == "<p>x</p>"
    assert session.proxies == [{"https": "http://proxy.corp.test:3128"}, {"http": "http://plain.corp.test:8080"}]


def test_a_private_address_is_refused_before_the_proxy_hears_of_it(environment: pytest.MonkeyPatch) -> None:
    environment.setenv("HTTPS_PROXY", "http://proxy.corp.test:3128")
    session = _Answers({})
    with pytest.raises(NonPublicAddressError):
        _fetch_through(session, "https://intranet.test/", address="10.0.0.5")
    assert session.proxies == []


@pytest.mark.parametrize("no_proxy", ["shop.test", ".test", "*"])
def test_no_proxy_sends_its_hosts_straight_to_their_checked_address(
    environment: pytest.MonkeyPatch, no_proxy: str
) -> None:
    environment.setenv("HTTPS_PROXY", "http://proxy.corp.test:3128")
    environment.setenv("NO_PROXY", no_proxy)
    session = _Answers({"https://shop.test/": _page("<p>x</p>")})
    _fetch_through(session, "https://shop.test/")
    assert session.proxies == [None]


def test_loupe_mcps_fetcher_never_uses_a_proxy(environment: pytest.MonkeyPatch) -> None:
    environment.setenv("HTTPS_PROXY", "http://proxy.corp.test:3128")
    session = _Answers({"https://shop.test/": _page("<p>x</p>")})
    _fetch_through(session, "https://shop.test/", use_environment_proxy=False)
    assert session.proxies == [None]


def test_the_ca_bundle_comes_from_the_first_variable_that_names_one(environment: pytest.MonkeyPatch) -> None:
    assert ca_bundle_from_environment() is True
    environment.setenv("SSL_CERT_FILE", "/certs/openssl.pem")
    assert ca_bundle_from_environment() == "/certs/openssl.pem"
    environment.setenv("CURL_CA_BUNDLE", "/certs/curl.pem")
    assert ca_bundle_from_environment() == "/certs/curl.pem"
    environment.setenv("REQUESTS_CA_BUNDLE", " /certs/requests.pem ")
    assert ca_bundle_from_environment() == "/certs/requests.pem"


@pytest.mark.parametrize("variable", ["REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"])
def test_a_checked_connection_trusts_the_ca_bundle_the_environment_names(
    environment: pytest.MonkeyPatch, tmp_path: Path, variable: str
) -> None:
    with _tls_server(tmp_path, "rebind.test") as (port, certificate, _):
        checked = CheckedAddresses()
        checked.remember("rebind.test", port, ["127.0.0.1"])
        with pytest.raises(requests.exceptions.SSLError):
            checked_session(checked).get(f"https://rebind.test:{port}/", timeout=5)
        environment.setenv(variable, str(certificate))
        assert checked_session(checked).get(f"https://rebind.test:{port}/", timeout=5).text == "ok"


def test_a_fetcher_allowed_private_addresses_trusts_ssl_cert_file_too(
    environment: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _tls_server(tmp_path, "localhost") as (port, certificate, _):
        environment.setenv("SSL_CERT_FILE", str(certificate))
        assert LocalFetcher(respect_robots=False).fetch_html(f"https://localhost:{port}/") == "ok"
