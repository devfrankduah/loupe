"""Fetch a page's HTML from this machine, the way a polite crawler does.

This is the local backend's fetch, and it needs no account. Every request:

* names loupe and its repository in the User-Agent, so a site can see who
  is asking;
* gives up after 10 seconds connecting, 30 seconds without data, or about
  60 seconds in all;
* follows at most 5 redirects, checking each new address as it goes;
* stops reading at 10 MB, or 2 MB for a stylesheet, counting what a
  compressed body expands to, and reads only gzip or deflate compression.

Stylesheets, which the markup scan reads to see what they hide, are fetched
under the same rules as pages, from the page's own host only, and only when
they're served as text/css.

robots.txt is read once per site, again after a day, and obeyed unless the
caller turns that off for pages the user owns. As RFC 9309 says, a robots.txt that's missing or
answers 4xx allows everything, while one that can't be read (a 5xx, a 429 or
a network error) disallows everything. A Crawl-delay is waited out between
requests to the same site, up to MAX_CRAWL_DELAY_SECONDS.

A 403 or 429, or a challenge page, raises BlockedError, so the caller can
point to the Bright Data backend.

With public_only, as loupe mcp uses it, every address a request goes to,
redirects included, must resolve to public IP addresses only, so a page an
agent is sent to can't reach this machine or its network. The request then
connects to one of the addresses that passed the check, and to nothing else,
while the Host header and TLS's server name (SNI) and certificate check stay
the site's own name. A name that answers with a public address for the check
and a private one a moment later (DNS rebinding) can't send the request
elsewhere. Such a fetcher connects directly, ignoring proxy settings in the
environment, since a proxy would make its own connection. With
use_environment_proxy too, as the command line and the Python API use it,
a request that HTTPS_PROXY, HTTP_PROXY or ALL_PROXY names a proxy for, and
NO_PROXY doesn't exempt, goes through that proxy once its host has passed
the check here. The proxy looks the name up again itself, so for those
requests the check is best effort.

Every fetcher uses the CA bundle REQUESTS_CA_BUNDLE, CURL_CA_BUNDLE or
SSL_CERT_FILE names, in that order, and certifi's otherwise.
"""

from __future__ import annotations

import codecs
import ipaddress
import os
import re
import socket
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol, TypeVar
from urllib.parse import urljoin, urlsplit

import requests
import requests.adapters
import urllib3
import urllib3.connection
import urllib3.connectionpool
import urllib3.exceptions
import urllib3.util.connection
from bs4.dammit import EncodingDetector
from protego import Protego
from urllib3.response import BaseHTTPResponse

from loupe_scan._version import __version__
from loupe_scan.blocking import blocked_by_answer, blocked_by_content
from loupe_scan.errors import BlockedError, PageFetchError
from loupe_scan.scan import without_echoes
from loupe_scan.urls import DomainPolicy, hosts_in

REPOSITORY_URL: Final[str] = "https://github.com/devfrankduah/loupe"
USER_AGENT: Final[str] = f"loupe/{__version__} (+{REPOSITORY_URL})"
# The product token robots.txt groups are matched against.
ROBOTS_USER_AGENT: Final[str] = "loupe"
MAX_CRAWL_DELAY_SECONDS: Final[float] = 30.0
_CHUNK_BYTES: Final[int] = 65_536
_CHARSET: Final[re.Pattern[str]] = re.compile(r"charset\s*=\s*[\"']?([\w.:-]+)", re.IGNORECASE)
_IGNORE_ROBOTS_HINT: Final[str] = "Use --ignore-robots only for pages you own or have permission to scan."


@dataclass(frozen=True)
class FetchLimits:
    connect_timeout_seconds: float = 10.0
    read_timeout_seconds: float = 30.0
    total_seconds: float = 60.0
    max_redirects: int = 5
    max_page_bytes: int = 10_000_000
    max_stylesheet_bytes: int = 2_000_000
    # RFC 9309 asks parsers to read at least 500 KiB of a robots.txt.
    max_robots_bytes: int = 500 * 1024
    max_crawl_delay_seconds: float = MAX_CRAWL_DELAY_SECONDS
    # RFC 9309 asks crawlers not to keep a robots.txt for more than a day.
    robots_max_age_seconds: float = 86_400.0

    def __post_init__(self) -> None:
        for name in ("connect_timeout_seconds", "read_timeout_seconds", "total_seconds", "robots_max_age_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be more than 0")
        for name in ("max_page_bytes", "max_stylesheet_bytes", "max_robots_bytes"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.max_redirects < 0 or self.max_crawl_delay_seconds < 0:
            raise ValueError("max_redirects and max_crawl_delay_seconds must not be negative")


class FetchError(PageFetchError):
    """A local fetch failed. The message is safe to print."""


class RobotsDisallowedError(FetchError):
    """robots.txt asks loupe to leave the page alone, or couldn't be read."""


class NonPublicAddressError(FetchError):
    """The page is on a private, loopback or other non-public address, and the fetcher only fetches public ones."""


class DomainRefusedError(FetchError):
    """The page, or a page it redirects to, has a host its DomainPolicy refuses."""


Resolver = Callable[[str, int], Sequence[str]]


def resolve_addresses(host: str, port: int) -> list[str]:
    """Every IP address host resolves to."""
    infos: list[tuple[Any, ...]] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


# NAT64's well-known prefix, which DNS64 puts in front of a site's IPv4 address on an IPv6-only network. A NAT64
# gateway connects to the IPv4 address in its last 32 bits, so the address is only as public as that one.
_NAT64: Final[ipaddress.IPv6Network] = ipaddress.IPv6Network("64:ff9b::/96")
# Python calls these global, though none is a public address a site could have: the IPv4-compatible and
# IPv4-translated forms, which a translator may route to the IPv4 address inside, and site-local addresses, private
# ones that were deprecated.
_NEVER_PUBLIC: Final[tuple[ipaddress.IPv6Network, ...]] = (
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("::ffff:0:0:0/96"),
    ipaddress.IPv6Network("fec0::/10"),
)


# Azure's agent service, which every virtual machine there can reach and nothing outside can. It gives out the machine's
# configuration, and its address is in a public range.
_AZURE_AGENT: Final[ipaddress.IPv4Address] = ipaddress.IPv4Address("168.63.129.16")


def _is_public_ipv4(ip: ipaddress.IPv4Address) -> bool:
    # Python calls multicast addresses global. They name a group of machines, most of them on this network.
    return ip.is_global and not ip.is_multicast and ip != _AZURE_AGENT


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv4Address):
        return _is_public_ipv4(ip)
    # Python releases before the fix for gh-113171 call an IPv4-mapped
    # address such as ::ffff:127.0.0.1 global, so it's judged as IPv4.
    if ip.ipv4_mapped is not None:
        return _is_public_ipv4(ip.ipv4_mapped)
    if ip.is_multicast or any(ip in network for network in _NEVER_PUBLIC):
        return False
    if ip in _NAT64:
        return _is_public_ipv4(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if ip.sixtofour is not None and not _is_public_ipv4(ip.sixtofour):
        return False
    return ip.is_global


def require_public_address(url: str, resolve: Resolver = resolve_addresses) -> list[str]:
    """Every address url's host resolves to. Raises NonPublicAddressError unless all of them are public."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = resolve(host, port)
    except (OSError, ValueError, UnicodeError):
        raise FetchError(f"Fetching {url} failed: couldn't find {host}") from None
    if not addresses:
        raise FetchError(f"Fetching {url} failed: couldn't find {host}")
    for address in addresses:
        try:
            public = _is_public(address)
        except ValueError:
            public = False
        if not public:
            raise NonPublicAddressError(
                f"Not fetching {url}: {host} is at {address}, a private, loopback or other non-public address"
            )
    return list(addresses)


def _host_key(host: str, port: int) -> tuple[str, int]:
    # urlsplit and urllib3 differ on brackets, a trailing dot and case.
    return host.strip("[]").rstrip(".").lower(), port


class CheckedAddresses:
    """The addresses each host had when it passed the public-address check, so its requests connect only there."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._addresses: dict[tuple[str, int], tuple[str, ...]] = {}

    def __repr__(self) -> str:
        return f"CheckedAddresses({len(self._addresses)} hosts)"

    def remember(self, host: str, port: int, addresses: Sequence[str]) -> None:
        with self._lock:
            self._addresses[_host_key(host, port)] = tuple(addresses)

    def lookup(self, host: str, port: int) -> tuple[str, ...]:
        with self._lock:
            return self._addresses.get(_host_key(host, port), ())


def _connect_to_checked(connection: urllib3.connection.HTTPConnection, checked: CheckedAddresses) -> socket.socket:
    """A socket to one of the addresses connection's host passed the check with, as urllib3 would open one."""
    addresses = checked.lookup(connection.host, connection.port)
    if not addresses:
        # Fail closed: a host nobody checked is never looked up here.
        raise urllib3.exceptions.NewConnectionError(
            connection, f"Failed to establish a new connection: {connection.host} wasn't checked"
        )
    # The connect timeout covers every address together, and _get has already cut it to the page's time left. As curl
    # does, each attempt but the last gets half of what remains, so one address that never answers, such as an IPv6
    # address on a network whose IPv6 is broken, leaves time for the next.
    budget = connection.timeout if isinstance(connection.timeout, (int, float)) else None
    started = time.monotonic()
    problem: OSError | None = None
    timed_out = False
    for index, address in enumerate(addresses):
        timeout = connection.timeout
        if budget is not None:
            left = budget - (time.monotonic() - started)
            if left <= 0:
                timed_out = True
                break
            timeout = left if index == len(addresses) - 1 else left / 2
        try:
            sock = urllib3.util.connection.create_connection(
                (address, connection.port),
                timeout,
                source_address=connection.source_address,
                socket_options=connection.socket_options,
            )
        except TimeoutError as error:
            timed_out, problem = True, error
            continue
        except OSError as error:
            problem = error
            continue
        sys.audit("http.client.connect", connection, connection.host, connection.port)
        return sock
    if timed_out:
        raise urllib3.exceptions.ConnectTimeoutError(
            connection, f"Connection to {connection.host} timed out. (connect timeout={connection.timeout})"
        ) from problem
    raise urllib3.exceptions.NewConnectionError(connection, f"Failed to establish a new connection: {problem}")


def _checked_pool_classes(checked: CheckedAddresses) -> dict[str, type[urllib3.connectionpool.HTTPConnectionPool]]:
    class CheckedHTTPConnection(urllib3.connection.HTTPConnection):
        def _new_conn(self) -> socket.socket:
            return _connect_to_checked(self, checked)

    class CheckedHTTPSConnection(urllib3.connection.HTTPSConnection):
        # Only the socket's address changes: the TLS handshake still sends
        # and checks the certificate against the site's own name.
        def _new_conn(self) -> socket.socket:
            return _connect_to_checked(self, checked)

    class CheckedHTTPConnectionPool(urllib3.connectionpool.HTTPConnectionPool):
        ConnectionCls = CheckedHTTPConnection

    class CheckedHTTPSConnectionPool(urllib3.connectionpool.HTTPSConnectionPool):
        ConnectionCls = CheckedHTTPSConnection

    return {"http": CheckedHTTPConnectionPool, "https": CheckedHTTPSConnectionPool}


class _CheckedAdapter(requests.adapters.HTTPAdapter):
    def __init__(self, checked: CheckedAddresses) -> None:
        self._checked = checked
        super().__init__()

    def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> None:
        super().init_poolmanager(connections, maxsize, block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = _checked_pool_classes(self._checked)


# Where a CA bundle can be named: requests reads the first two, and OpenSSL the third.
_CA_BUNDLE_VARIABLES: Final[tuple[str, ...]] = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE")


def ca_bundle_from_environment() -> str | bool:
    """The CA bundle the environment names, or True for certifi's."""
    for name in _CA_BUNDLE_VARIABLES:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return True


def environment_proxy(url: str) -> str | None:
    """The proxy HTTPS_PROXY, HTTP_PROXY or ALL_PROXY names for url, or None when none does or NO_PROXY exempts it."""
    proxies = urllib.request.getproxies_environment()
    if not proxies or requests.utils.should_bypass_proxies(url, no_proxy=None):
        return None
    return requests.utils.select_proxy(url, proxies)


def checked_session(checked: CheckedAddresses) -> requests.Session:
    """A session whose direct requests connect only to the addresses checked has for their host."""
    session = requests.Session()
    # Proxies from the environment would make the connection themselves, to wherever they resolve the name, so a
    # proxy is used only when the fetcher passes one for a request.
    session.trust_env = False
    session.verify = ca_bundle_from_environment()
    adapter = _CheckedAdapter(checked)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class ReadProblem(Exception):
    """Why a body couldn't be read in full, worded to follow "failed: "."""


# urllib3 2.6 and later decompress gzip and deflate a chunk at a time, so the size limit counts what a body expands
# to. Every other coding is refused: Brotli and zstd decode through optional libraries loupe doesn't pin, a stack of
# codings multiplies how far a small body expands, and a coding urllib3 doesn't know would reach the scan still
# compressed, read as if it were the page.
ACCEPT_ENCODING: Final[str] = "gzip, deflate"
_READABLE_CODINGS: Final[frozenset[str]] = frozenset({"", "identity", "gzip", "x-gzip", "deflate"})
_UNREADABLE_CODING: Final[str] = "it's compressed in a way loupe doesn't read"


def read_body(
    response: requests.Response,
    limit: int,
    deadline: float,
    *,
    clock: Callable[[], float],
    total_seconds: float,
    truncate: bool = False,
) -> bytes:
    """Up to limit bytes of a streamed response's body, counted as it decodes.

    Past the limit the body is cut short when truncate is set, and a ReadProblem otherwise. A body compressed any way
    but gzip or deflate is a ReadProblem too. So is one still arriving at deadline on clock's time, or one whose
    connection breaks. total_seconds is the time the message says the read had.
    """
    if response.headers.get("content-encoding", "").strip().lower() not in _READABLE_CODINGS:
        raise ReadProblem(_UNREADABLE_CODING)
    too_large = f"it's larger than {limit / 1_000_000:g} MB"
    declared = response.headers.get("content-length", "").strip()
    if not truncate and declared.isdigit() and int(declared) > limit:
        raise ReadProblem(too_large)
    # read1 returns whatever has arrived, where iter_content would wait
    # for a whole chunk, so a page sent a few bytes at a time still
    # meets the deadline. Each read can take up to the read timeout.
    raw: BaseHTTPResponse = response.raw
    chunks: list[bytes] = []
    size = 0
    try:
        while True:
            if clock() > deadline:
                raise ReadProblem(f"it took more than {total_seconds:g} s")
            chunk = raw.read1(_CHUNK_BYTES, decode_content=True)
            if not chunk:
                break
            if size + len(chunk) > limit:
                if truncate:
                    chunks.append(chunk[: limit - size])
                    break
                raise ReadProblem(too_large)
            size += len(chunk)
            chunks.append(chunk)
    except (urllib3.exceptions.HTTPError, OSError):
        raise ReadProblem("the connection broke while reading it") from None
    return b"".join(chunks)


class _UnreadableRedirect(Exception):
    """The site redirected to a Location that isn't a URL at all, such as one with an unclosed bracket."""


_UNREADABLE_REDIRECT: Final[str] = "it redirects to an invalid URL"
# A request is given at least this long, so one started just before its deadline still gets an answer or a timeout.
_SHORTEST_WAIT_SECONDS: Final[float] = 0.05


class GetSession(Protocol):
    """The part of requests.Session the fetcher uses, so tests can pass a fake."""

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str],
        timeout: tuple[float, float],
        stream: bool,
        allow_redirects: bool,
        proxies: dict[str, str] | None = None,
    ) -> requests.Response: ...


@dataclass(frozen=True)
class _RobotsRules:
    # None allows everything: robots.txt was missing or unavailable.
    parser: Protego | None = None
    # Set when robots.txt couldn't be read, which disallows everything.
    unreadable_because: str | None = None


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _redirect_target(url: str, current: str, location: str) -> str:
    """Where a redirect from current to location leads. Raises FetchError, naming url, when it isn't a URL at all,
    such as one with an unclosed bracket, which a site controls and urljoin can't read."""
    try:
        return urljoin(current, location)
    except ValueError:
        raise FetchError(f"Fetching {url} failed: {_UNREADABLE_REDIRECT}") from None


def _require_http_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError(f"not an http(s) URL: {url!r}")
    if len(hosts_in(url)) != 1:
        # requests could connect to another host than the one loupe checks.
        raise FetchError(f"Not fetching {url}: not every client reads its host the same way")


def _codec(name: str | None) -> str | None:
    if not name:
        return None
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def decode_html(body: bytes, content_type: str) -> str:
    """The page's text, using the charset from the header, a byte order mark or the page itself, else UTF-8."""
    header = _CHARSET.search(content_type)
    body_without_mark, marked = EncodingDetector.strip_byte_order_mark(body)
    encoding = (
        _codec(marked)
        or _codec(header.group(1) if header else None)
        or _codec(EncodingDetector.find_declared_encoding(body_without_mark[:4096], is_html=True))
        or "utf-8"
    )
    return body_without_mark.decode(encoding, errors="replace")


_CSS_CHARSET: Final[re.Pattern[bytes]] = re.compile(rb'^@charset "([\w.:-]{1,40})";')


def decode_css(body: bytes, content_type: str) -> str:
    """A stylesheet's text, using a byte order mark, the header's charset or its @charset rule, else UTF-8."""
    body_without_mark, marked = EncodingDetector.strip_byte_order_mark(body)
    header = _CHARSET.search(content_type)
    declared = _CSS_CHARSET.match(body_without_mark)
    encoding = (
        _codec(marked)
        or _codec(header.group(1) if header else None)
        or _codec(declared.group(1).decode("ascii") if declared else None)
        or "utf-8"
    )
    return body_without_mark.decode(encoding, errors="replace")


def _media_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


@dataclass(frozen=True)
class FetchedHtml:
    html: str
    # Where the HTML came from, after any redirects.
    final_url: str
    # The headers the page came with, names and values as the server sent them, but for any that only repeat loupe's
    # own User-Agent.
    headers: tuple[tuple[str, str], ...] = ()


# A page served without a type is read as HTML, as a browser sniffing it would most often decide. Any other type,
# XML ones such as a feed or an SVG included, isn't a page whose hiding the scan understands, and a clean verdict on
# one would say nothing.
_HTML_MEDIA_TYPES: Final[frozenset[str]] = frozenset({"", "text/html", "application/xhtml+xml"})


# The sitemaps protocol allows XML and plain text, one URL a line. A gzip-compressed sitemap file isn't read.
_SITEMAP_MEDIA_TYPES: Final[frozenset[str]] = frozenset({"", "application/xml", "text/xml", "text/plain"})
_Body = TypeVar("_Body", str, bytes)


# The successful answers that leave a browser on the page it was on, whatever comes with them.
_SHOWS_NOTHING: Final[frozenset[int]] = frozenset({204, 205})
_TOKEN: Final[re.Pattern[str]] = re.compile(r"[\w!#$%&'*+.^`|~-]+", re.ASCII)


def _is_download(disposition: str) -> bool:
    """True for a Content-Disposition that has a browser save the page, as it does for a kind it doesn't know."""
    kind = disposition.partition(";")[0].strip()
    return _TOKEN.fullmatch(kind) is not None and kind.lower() != "inline"


def _is_html(content_type: str) -> bool:
    return _media_type(content_type) in _HTML_MEDIA_TYPES


class LocalFetcher:
    """Fetches pages one at a time, keeping each site's robots.txt for the rest of the run."""

    def __init__(
        self,
        *,
        respect_robots: bool = True,
        limits: FetchLimits = FetchLimits(),
        session: GetSession | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        on_wait: Callable[[str], None] = lambda message: None,
        public_only: bool = False,
        resolve: Resolver = resolve_addresses,
        use_environment_proxy: bool = False,
        domains: DomainPolicy = DomainPolicy(),
    ) -> None:
        self._respect_robots = respect_robots
        self._public_only = public_only
        self._domains = domains
        self._use_environment_proxy = use_environment_proxy
        self._resolve = resolve
        self._limits = limits
        self._checked = CheckedAddresses()
        if session is None:
            if public_only:
                session = checked_session(self._checked)
            else:
                session = requests.Session()
                # requests reads the first two variables itself; this adds SSL_CERT_FILE.
                session.verify = ca_bundle_from_environment()
        self._session: GetSession = session
        self._clock = clock
        self._sleep = sleep
        self._on_wait = on_wait
        # Each site's rules, and when they were read.
        self._robots: dict[str, tuple[_RobotsRules, float]] = {}
        self._last_request: dict[str, float] = {}

    def __repr__(self) -> str:
        return f"LocalFetcher(respect_robots={self._respect_robots}, public_only={self._public_only})"

    @property
    def checked_addresses(self) -> CheckedAddresses:
        """Where each host was when it passed the public-address check. With public_only, requests connect only there."""
        return self._checked

    @property
    def _timeout(self) -> tuple[float, float]:
        return (self._limits.connect_timeout_seconds, self._limits.read_timeout_seconds)

    def admit(self, url: str) -> None:
        """Check robots.txt allows url and wait out any Crawl-delay; raise RobotsDisallowedError if it doesn't.

        With public_only, raises NonPublicAddressError first for an address that isn't public, and before that,
        DomainRefusedError for a host the fetcher's DomainPolicy refuses.
        """
        _require_http_url(url)
        refusal = self._domains.refusal(url)
        if refusal is not None:
            raise DomainRefusedError(f"Not fetching {url}: {refusal}")
        if self._public_only:
            self._check_address(url)
        if not self._respect_robots:
            return
        origin = _origin(url)
        rules = self._robots_for(origin)
        if rules.unreadable_because is not None:
            raise RobotsDisallowedError(
                f"Not fetching {url}: its robots.txt couldn't be read ({rules.unreadable_because}), and RFC 9309 "
                f"says to treat that as disallowing everything. {_IGNORE_ROBOTS_HINT}"
            )
        if rules.parser is None:
            return
        if not rules.parser.can_fetch(url, ROBOTS_USER_AGENT):
            raise RobotsDisallowedError(f"Not fetching {url}: its robots.txt asks loupe not to. {_IGNORE_ROBOTS_HINT}")
        delay = rules.parser.crawl_delay(ROBOTS_USER_AGENT) or 0.0
        last = self._last_request.get(origin)
        if delay > 0 and last is not None:
            if delay > self._limits.max_crawl_delay_seconds:
                raise RobotsDisallowedError(
                    f"Not fetching {url}: its robots.txt asks for {delay:g} s between requests, longer than loupe "
                    f"waits ({self._limits.max_crawl_delay_seconds:g} s). Scan one page from this site per run. "
                    f"{_IGNORE_ROBOTS_HINT}"
                )
            wait = last + delay - self._clock()
            if wait > 0:
                self._on_wait(
                    f"waiting {wait:.1f} s before the next request to {urlsplit(url).netloc.rpartition('@')[2]}, as its robots.txt asks"
                )
                self._sleep(wait)
        self._last_request[origin] = self._clock()

    def _check_address(self, url: str) -> None:
        # The check reads the port first, so a malformed one is a FetchError before it's read here.
        addresses = require_public_address(url, self._resolve)
        parts = urlsplit(url)
        self._checked.remember(parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80), addresses)

    def fetch_html(self, url: str) -> str:
        """The page's HTML. Raises FetchError, or BlockedError when the site turns the request away."""
        return self.fetch_page(url).html

    def fetch_page(self, url: str) -> FetchedHtml:
        """The page's HTML and where it came from after redirects. Raises as fetch_html does."""
        current = url
        deadline: float | None = None
        for _ in range(self._limits.max_redirects + 1):
            self.admit(current)
            deadline = self._deadline(deadline, url)
            try:
                response = self._get(current, "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8", deadline)
            except requests.RequestException as error:
                raise FetchError(f"Fetching {url} failed: {self._network_problem(error, deadline)}") from None
            except _UnreadableRedirect:
                raise FetchError(f"Fetching {url} failed: {_UNREADABLE_REDIRECT}") from None
            try:
                location = response.headers.get("location") if response.is_redirect else None
                if location is None:
                    html = self._read_page(url, response, deadline)
                    return FetchedHtml(html, current, without_echoes(response.headers.items(), USER_AGENT))
            finally:
                response.close()
            current = _redirect_target(url, current, location)
            if urlsplit(current).scheme not in ("http", "https"):
                raise FetchError(f"Fetching {url} failed: it redirects to a non-web address")
        raise FetchError(f"Fetching {url} failed: more than {self._limits.max_redirects} redirects")

    def fetch_stylesheet(self, url: str) -> str:
        """A stylesheet's text, under the same rules as a page. Its redirects must stay on its host.

        Raises FetchError when it can't be read, isn't served as text/css or
        is larger than max_stylesheet_bytes.
        """
        return self._fetch_on_host(url, "text/css,*/*;q=0.1", self._read_stylesheet)

    def fetch_sitemap(self, url: str) -> bytes:
        """A sitemap's body, under the same rules as a page: robots.txt, Crawl-delay, the address check and the size
        and time limits. Its redirects must stay on its host.

        Raises FetchError when it can't be read or isn't served as XML or plain text, and BlockedError when the site
        turns the request away.
        """
        return self._fetch_on_host(url, "application/xml,text/xml;q=0.9,text/plain;q=0.5,*/*;q=0.1", self._read_sitemap)

    def _fetch_on_host(self, url: str, accept: str, read: Callable[[str, requests.Response, float], _Body]) -> _Body:
        """What read makes of url's response, following redirects only on url's host. Raises FetchError."""
        host = urlsplit(url).hostname
        current = url
        deadline: float | None = None
        for _ in range(self._limits.max_redirects + 1):
            self.admit(current)
            deadline = self._deadline(deadline, url)
            try:
                response = self._get(current, accept, deadline)
            except requests.RequestException as error:
                raise FetchError(f"Fetching {url} failed: {self._network_problem(error, deadline)}") from None
            except _UnreadableRedirect:
                raise FetchError(f"Fetching {url} failed: {_UNREADABLE_REDIRECT}") from None
            try:
                location = response.headers.get("location") if response.is_redirect else None
                if location is None:
                    return read(url, response, deadline)
            finally:
                response.close()
            current = _redirect_target(url, current, location)
            parts = urlsplit(current)
            if parts.scheme not in ("http", "https") or parts.hostname != host:
                raise FetchError(f"Fetching {url} failed: it redirects to another host")
        raise FetchError(f"Fetching {url} failed: more than {self._limits.max_redirects} redirects")

    def _too_long(self) -> str:
        return f"it took more than {self._limits.total_seconds:g} s"

    def _deadline(self, deadline: float | None, url: str) -> float:
        """When fetching url has to be done by: total_seconds from its first request, shared by every redirect after
        it, so a site that answers each hop slowly can't hold one page for longer. Raises FetchError once it's past.

        It starts after the first request's robots.txt check and Crawl-delay, and covers every later one's.
        """
        now = self._clock()
        if deadline is None:
            return now + self._limits.total_seconds
        if now >= deadline:
            raise FetchError(f"Fetching {url} failed: {self._too_long()}")
        return deadline

    def _get(self, url: str, accept: str, deadline: float) -> requests.Response:
        """The response for url, its redirects not followed, waiting no longer than deadline allows. Raises requests'
        own errors, and _UnreadableRedirect."""
        left = max(deadline - self._clock(), _SHORTEST_WAIT_SECONDS)
        connect, read = self._timeout
        # Only after admit has checked url's host: the proxy looks the name up again itself.
        proxy = environment_proxy(url) if self._public_only and self._use_environment_proxy else None
        try:
            return self._session.get(
                url,
                headers={"user-agent": USER_AGENT, "accept": accept, "accept-encoding": ACCEPT_ENCODING},
                timeout=(min(connect, left), min(read, left)),
                stream=True,
                allow_redirects=False,
                proxies=None if proxy is None else {urlsplit(url).scheme: proxy},
            )
        except requests.RequestException:
            raise
        except ValueError:
            # requests reads a redirect's Location even when it isn't following it, and a Location it can't parse
            # raises a plain ValueError, which a site chooses.
            raise _UnreadableRedirect from None

    def _network_problem(self, error: requests.RequestException, deadline: float) -> str:
        if isinstance(error, requests.Timeout) and self._clock() >= deadline - _SHORTEST_WAIT_SECONDS:
            return self._too_long()
        if isinstance(error, requests.ConnectTimeout):
            return f"couldn't connect within {self._limits.connect_timeout_seconds:g} s"
        if isinstance(error, requests.ReadTimeout):
            return f"the site sent nothing for {self._limits.read_timeout_seconds:g} s"
        if isinstance(error, requests.exceptions.SSLError):
            return "the TLS connection failed"
        if isinstance(error, requests.ConnectionError):
            return "couldn't connect"
        return type(error).__name__

    def _read_page(self, url: str, response: requests.Response, deadline: float) -> str:
        blocked = blocked_by_answer(response.status_code, response.headers)
        if blocked is not None:
            raise BlockedError(f"Fetching {url} failed: the site turned loupe away ({blocked})")
        if response.status_code >= 300:
            raise FetchError(f"Fetching {url} failed: HTTP {response.status_code}")
        if response.status_code in _SHOWS_NOTHING:
            raise FetchError(f"Fetching {url} failed: HTTP {response.status_code}, for which a browser shows nothing")
        if _is_download(response.headers.get("content-disposition", "")):
            raise FetchError(f"Fetching {url} failed: it's sent as a file to save, not a page to show")
        content_type = response.headers.get("content-type", "")
        if not _is_html(content_type):
            media_type = content_type.split(";", 1)[0].strip()
            raise FetchError(f"Fetching {url} failed: it's {media_type}, not an HTML page")
        try:
            body = read_body(
                response,
                self._limits.max_page_bytes,
                deadline,
                clock=self._clock,
                total_seconds=self._limits.total_seconds,
            )
        except ReadProblem as problem:
            raise FetchError(f"Fetching {url} failed: {problem}") from None
        html = decode_html(body, content_type)
        challenge = blocked_by_content(html)
        if challenge is not None:
            raise BlockedError(f"Fetching {url} failed: the site turned loupe away ({challenge})")
        if not html.strip():
            raise FetchError(f"Fetching {url} failed: the page is empty")
        return html

    def _read_stylesheet(self, url: str, response: requests.Response, deadline: float) -> str:
        if response.status_code >= 300:
            raise FetchError(f"Fetching {url} failed: HTTP {response.status_code}")
        content_type = response.headers.get("content-type", "")
        # Browsers apply a stylesheet only when it's served as text/css.
        if _media_type(content_type) != "text/css":
            raise FetchError(f"Fetching {url} failed: it isn't served as text/css")
        try:
            body = read_body(
                response,
                self._limits.max_stylesheet_bytes,
                deadline,
                clock=self._clock,
                total_seconds=self._limits.total_seconds,
            )
        except ReadProblem as problem:
            raise FetchError(f"Fetching {url} failed: {problem}") from None
        return decode_css(body, content_type)

    def _read_sitemap(self, url: str, response: requests.Response, deadline: float) -> bytes:
        blocked = blocked_by_answer(response.status_code, response.headers)
        if blocked is not None:
            raise BlockedError(f"Fetching {url} failed: the site turned loupe away ({blocked})")
        if response.status_code >= 300:
            raise FetchError(f"Fetching {url} failed: HTTP {response.status_code}")
        media_type = _media_type(response.headers.get("content-type", ""))
        if media_type not in _SITEMAP_MEDIA_TYPES:
            raise FetchError(f"Fetching {url} failed: it's {media_type}, not a sitemap in XML or plain text")
        try:
            return read_body(
                response,
                self._limits.max_page_bytes,
                deadline,
                clock=self._clock,
                total_seconds=self._limits.total_seconds,
            )
        except ReadProblem as problem:
            raise FetchError(f"Fetching {url} failed: {problem}") from None

    def _robots_for(self, origin: str) -> _RobotsRules:
        cached = self._robots.get(origin)
        if cached is not None and self._clock() - cached[1] <= self._limits.robots_max_age_seconds:
            return cached[0]
        rules = self._load_robots(origin)
        self._robots[origin] = (rules, self._clock())
        return rules

    def _load_robots(self, origin: str) -> _RobotsRules:
        current = f"{origin}/robots.txt"
        # One deadline for robots.txt and its redirects: each request gets only the time left, and one started past
        # it times out as soon as the site is slow.
        deadline = self._clock() + self._limits.total_seconds
        # RFC 9309: follow at least five redirects, then treat robots.txt as unavailable.
        for _ in range(max(self._limits.max_redirects, 5) + 1):
            try:
                response = self._get(current, "text/plain,*/*;q=0.5", deadline)
            except requests.RequestException as error:
                return _RobotsRules(unreadable_because=self._network_problem(error, deadline))
            except _UnreadableRedirect:
                # As RFC 9309 treats a robots.txt that redirects too often: unavailable, which allows everything.
                return _RobotsRules()
            try:
                status = response.status_code
                location = response.headers.get("location") if response.is_redirect else None
                if location is None:
                    if 200 <= status < 300:
                        body = read_body(
                            response,
                            self._limits.max_robots_bytes,
                            deadline,
                            clock=self._clock,
                            total_seconds=self._limits.total_seconds,
                            truncate=True,
                        )
                        return _RobotsRules(parser=Protego.parse(body.decode("utf-8", errors="replace")))
                    if status == 429 or status >= 500:
                        return _RobotsRules(unreadable_because=f"HTTP {status}")
                    return _RobotsRules()
            except ReadProblem as problem:
                return _RobotsRules(unreadable_because=str(problem))
            finally:
                response.close()
            try:
                current = _redirect_target(current, current, location)
            except FetchError:
                # As RFC 9309 treats a robots.txt that redirects too often: unavailable, which allows everything.
                return _RobotsRules()
            if urlsplit(current).scheme not in ("http", "https"):
                return _RobotsRules()
            if self._public_only:
                try:
                    self._check_address(current)
                except FetchError:
                    return _RobotsRules(unreadable_because="it redirects to an address loupe won't fetch")
        return _RobotsRules()
