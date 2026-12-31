"""Scan a page as a browser draws it, so stylesheet and script hiding is caught.

The static scan reads markup only. It misses text hidden by a CSS class, and
it flags text that starts invisible and fades in as the reader scrolls. Here
a real Chromium loads the page instead:

1. Load it, wait for the network to go quiet and for opening animations to
   finish, then record whether each element's own text is visible (S0).
2. Scroll from the top to the bottom one viewport at a time, pausing at each
   step and checking again whatever hasn't been seen yet.
3. Scroll each element that is still hidden only in ways a scroll animation
   uses (opacity, position, clipping) into the middle of the viewport, pause
   and check again, for reveals tied to one position.
4. Wait for transitions to settle and check one last time (S1).

Text never seen visible is a hidden finding. Text hidden at S0 but seen at a
later step was revealed on scroll and is reported separately. Checking at
every step, rather than only at S0 and S1, matters for content that fades
out again once scrolled past and for content-visibility:auto sections, which
a browser only draws near the viewport; both are invisible at S1.

Each element the static scan flagged for its inline style is also traced:
right after S0, and again at the end, it is paired with every live element of
the same tag and text, and reported as visible at load, revealed on scroll,
still hidden, or not matched, taking the most visible copy. Matching twice
covers both a node a framework replaces with a hidden one and a hidden node
it replaces with a visible one.

The checks run in visibility.js, inside an isolated JavaScript world, so the
page's own scripts can't tamper with them.

The browser is local Chromium unless open_renderer is given a CDP websocket
endpoint, which the command line reads from BRIGHTDATA_BROWSER_WSS for the
Bright Data backend only. That value carries credentials: it is never printed,
logged or saved, and errors from connecting to it say only that it failed.
A remote browser gets two-minute timeouts, skips images, media and fonts
(never stylesheets, which decide what shows), and has its transfer counted;
a page whose count is zero, or whose images weren't blocked, fails.
"""

from __future__ import annotations

import base64
import bisect
import ctypes
import dataclasses
import functools
import importlib.resources
import importlib.util
import itertools
import json
import multiprocessing
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from enum import Enum
from multiprocessing.connection import Connection
from multiprocessing.context import SpawnProcess
from typing import TYPE_CHECKING, Final, Generic, Literal, Protocol, TypeVar
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, Tag

from loupe_scan.blocking import blocked_by_answer, blocked_by_content
from loupe_scan.errors import BlockedError, PageTooLargeError, SetupError
from loupe_scan.fetch import MAX_BODY_BYTES
from loupe_scan.marks import DrawnText, Seen
from loupe_scan.page_encoding import UTF_8, UnclearEncodingError, decode_loaded_page
from loupe_scan.page_headers import NOTHING_SENT, PageHeaders, Sent
from loupe_scan.phrases import phrase_places
from loupe_scan.public_proxy import REFUSED_MESSAGE, Admit, PublicOnlyProxy
from loupe_scan.scan import (
    MAX_ELEMENTS,
    OUTSIDE_CHOICES,
    TEXT_TYPES,
    ChoiceText,
    Finding,
    Kind,
    ScanMode,
    apart_kind,
    choice_readings,
    doubted_choices,
    drawn_strings_in,
    make_finding,
    normalize_whitespace,
    scan_html,
    time_limit,
    unseen_choices,
    why_choice_unseen,
    without_echoes,
)
from loupe_scan.survival import MIN_COMPARABLE_CHARACTERS, WordsLeft, normalize_words
from loupe_scan.urls import url_problem

if TYPE_CHECKING:
    from playwright.sync_api import Browser, CDPSession, FloatRect, Page, Playwright, ProxySettings, Request, Route

BROWSER_ENDPOINT_VARIABLE: Final[str] = "BRIGHTDATA_BROWSER_WSS"

# A browser decides directly whether these show, whatever hid them, so a
# rendered scan drops the static guesses about them and keeps its own result.
SUPERSEDED_BY_RENDERING: Final[frozenset[Kind]] = frozenset({Kind.HIDDEN_ATTRIBUTE, Kind.INLINE_STYLE, Kind.STYLESHEET})

# "loupe" on PyPI is a different package, so the hint names loupe-scan.
PLAYWRIGHT_INSTALL_HINT: Final[str] = "run pip install 'loupe-scan[render]' && playwright install chromium"
CHROMIUM_INSTALL_HINT: Final[str] = "playwright install chromium"
# A page can't open a window, as a person's browser stops one from doing until they click something. Playwright turns
# that off, and each window is another page to load and hold in memory.
NO_WINDOWS_ARGUMENT: Final[str] = "--block-new-web-contents"
# Chromium behind the public-only proxy is started with these. WebRTC sends UDP itself, which an HTTP proxy never
# sees, so a page could otherwise send STUN to an address on this machine's network and learn from the answer what's
# there. With this policy WebRTC uses UDP only through a proxy, which this one can't carry, so it sends none.
PROXIED_ONLY_ARGUMENTS: Final[tuple[str, ...]] = ("--force-webrtc-ip-handling-policy=disable_non_proxied_udp",)
# Each page rendered in local Chromium without its sandbox gets this note, and the first such page this notice.
UNSANDBOXED_NOTE: Final[str] = (
    "rendered without Chromium's sandbox, which didn't start here, so a page exploiting a bug in Chromium could reach "
    "this machine"
)
SANDBOX_FAILED_NOTICE: Final[str] = (
    "Chromium's sandbox didn't start here, so pages are rendered without it. docs/threat-model.md says what that "
    "risks and how to let it start"
)
ENDPOINT_PLACEHOLDER: Final[str] = "[endpoint]"
# Bright Data's browser usernames read brd-customer-<id>-zone-<zone>, and the
# customer id or zone name can turn up on its own in an error.
_LABELLED_USERNAME_PART: Final[re.Pattern[str]] = re.compile(r"(?:^|-)(?:customer|zone)-([^-]+)")
# Pieces shorter than this are replaced only as whole tokens, so that a short
# zone name doesn't eat parts of ordinary words.
_WHOLE_TOKEN_BELOW: Final[int] = 8
_ERROR_MESSAGE_LIMIT: Final[int] = 300
_SCANNER: Final[str] = "loupeScanner"
# How often to check a given page's readyState while waiting for it to load.
_READY_POLL_MS: Final[float] = 100
# A choice a drop-down's own box, a box it's in or something over it leaves out of sight, or a part of it.
CUT_OFF_CHOICE: Final[str] = "a choice its <select> doesn't show whole"
# The most of a page's final text read back to check for text its scripts removed.
PAGE_TEXT_LIMIT: Final[int] = 5_000_000
REMOVED_BY_SCRIPT: Final[str] = "removed by a script"
# Parts of the served HTML that are never page text, along with those apart_kind names. The markup checks report the
# text of a template, which a browser keeps but never shows.
_NOT_PAGE_TEXT: Final[frozenset[str]] = frozenset({"head", "script", "style", "template"})

# Playwright resource types a remote run may skip to save bandwidth. They never
# change whether text shows. Stylesheets do, so they can never be blocked.
BLOCKABLE_RESOURCE_TYPES: Final[frozenset[str]] = frozenset({"image", "media", "font"})
# The least time one screenshot gets, and the part of the time all of a page's looks get that it can have instead, which
# is more once someone gives a slow machine longer.
_SCREENSHOT_TIMEOUT_MS: Final[float] = 2_000
_SCREENSHOT_SHARE: Final[float] = 1 / 15


class RenderError(RuntimeError):
    """Rendering one page failed. The message is safe to print and to save."""


class PageBlockedError(RenderError, BlockedError):
    """The site turned the browser away: a 403, a 429 or a challenge page."""


class RenderSetupError(SetupError):
    """Rendering can't run at all here: Playwright or Chromium is missing, or the endpoint is malformed."""


class BrowserMissingError(RenderSetupError):
    """Playwright or its Chromium isn't installed, so there was never a browser here for a page to fail in."""


class BrowserSource(str, Enum):
    LOCAL = "local-chromium"
    REMOTE = "remote-cdp"

    @property
    def description(self) -> str:
        return "local Chromium" if self is BrowserSource.LOCAL else f"the browser at {BROWSER_ENDPOINT_VARIABLE}"


@dataclass(frozen=True)
class RenderSettings:
    viewport_width: int = 1280
    viewport_height: int = 800
    connect_timeout_ms: float = 60_000
    navigation_timeout_ms: float = 60_000
    load_timeout_ms: float = 15_000
    network_idle_timeout_ms: float = 10_000
    # After the last step, how long to let lazily loaded content arrive
    # before deciding the page really ends there.
    growth_timeout_ms: float = 3_000
    scroll_pause_ms: float = 250
    settle_timeout_ms: float = 3_000
    max_scroll_steps: int = 60
    # How many still-hidden elements to centre in the viewport after the
    # scroll pass, and how long it may take in all. 0 steps turns it off.
    max_centre_steps: int = 200
    centre_budget_ms: float = 60_000
    # Text every check found under a fixed or sticky element, a dialog or a popover is tried at several scroll
    # positions for whether it shows at any: at most this many elements a document, all within this much time. A
    # screen-sized scroll step can stop with any line under a sticky header, so most pages have some to try.
    max_overlay_checks: int = 200
    overlay_budget_ms: float = 3_000
    # How long loupe may take, in the page and in each frame, to judge whether text that comes and goes shows long
    # enough to read.
    flash_budget_ms: float = 10_000
    # How long loupe may take, in the page itself, to judge text on or under a picture from screenshots of it.
    pixel_budget_ms: float = 15_000
    # And to judge, a word at a time, the text in sight that's worded like an instruction to an AI.
    order_budget_ms: float = 8_000
    # Experimental: also prove, from screenshots, which of the page's words a person can see, within this much time.
    prove_visible: bool = False
    proof_budget_ms: float = 30_000
    # Playwright resource types to refuse, from BLOCKABLE_RESOURCE_TYPES.
    blocked_resource_types: frozenset[str] = frozenset()
    # Add up the bytes received over the network for each page.
    measure_transfer: bool = False
    # Stop at a challenge page, and at a challenge header whatever the
    # status, as a block. Off for the Browser API, which solves challenges.
    stop_at_challenges: bool = False
    # Frames are checked after the page itself: at most this many, within
    # this much time in all, each scrolled through at most this many steps.
    # 0 frames turns it off.
    max_frames: int = 20
    frame_budget_ms: float = 30_000
    max_frame_scroll_steps: int = 10
    # The most memory, in MB, each page's scripts in local Chromium may hold in V8's heap, under a third of the 3,586 MB
    # Chromium gives them by default. A page that needs more crashes its tab. Memory outside the heap, such as an
    # ArrayBuffer's, isn't counted, which open_renderer's memory limit covers.
    js_heap_limit_mb: int = 1024

    def __post_init__(self) -> None:
        unknown = self.blocked_resource_types - BLOCKABLE_RESOURCE_TYPES
        if unknown:
            raise ValueError(f"can't block {sorted(unknown)}; only {sorted(BLOCKABLE_RESOURCE_TYPES)} may be blocked")
        for name in (
            "viewport_width",
            "viewport_height",
            "max_scroll_steps",
            "max_frame_scroll_steps",
            "js_heap_limit_mb",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        for name in ("max_centre_steps", "max_overlay_checks", "max_frames"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")
        for name in (
            "connect_timeout_ms",
            "navigation_timeout_ms",
            "load_timeout_ms",
            "network_idle_timeout_ms",
            "growth_timeout_ms",
            "scroll_pause_ms",
            "settle_timeout_ms",
            "centre_budget_ms",
            "overlay_budget_ms",
            "flash_budget_ms",
            "pixel_budget_ms",
            "order_budget_ms",
            "proof_budget_ms",
            "frame_budget_ms",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")


LOCAL_SETTINGS: Final[RenderSettings] = RenderSettings(stop_at_challenges=True)

# A remote browser is billed by the byte and sits further away: Bright Data
# allows up to two minutes for a navigation, images, media and fonts are
# skipped, and every page's transfer is counted.
REMOTE_SETTINGS: Final[RenderSettings] = RenderSettings(
    connect_timeout_ms=120_000,
    navigation_timeout_ms=120_000,
    blocked_resource_types=BLOCKABLE_RESOURCE_TYPES,
    measure_transfer=True,
)


def settings_for(endpoint: str | None) -> RenderSettings:
    return LOCAL_SETTINGS if endpoint is None else REMOTE_SETTINGS


class Where(str, Enum):
    """Where in the rendered page a piece of text is, when that's anywhere but the page's own document."""

    PAGE = ""
    SHADOW_ROOT = "a shadow root"
    FRAME = "a frame"
    SHADOW_ROOT_IN_FRAME = "a shadow root in a frame"
    # A frame whose own box a reader can't see, so none of its text shows.
    HIDDEN_FRAME = "a hidden frame"


@dataclass(frozen=True)
class RenderedText:
    tag: str
    text: str
    # Why it couldn't be seen, such as "opacity:0" or "clipped". Empty for revealed text.
    reasons: tuple[str, ...] = ()
    where: Where = Where.PAGE

    @property
    def detail(self) -> str:
        """The reasons, and where the text is when that isn't the page's own document."""
        reasons = ", ".join(self.reasons)
        return reasons if self.where is Where.PAGE else f"{reasons} (in {self.where.value})"


class Landing(str, Enum):
    """Where an element the static scan flagged for its inline style ended up once rendered."""

    VISIBLE_AT_LOAD = "visible at load"
    REVEALED_ON_SCROLL = "revealed on scroll"
    STILL_HIDDEN = "still hidden"
    NOT_MATCHED = "not matched"


# Most visible first. A page can carry several copies of one text, such as an
# invisible duplicate kept for layout, and a reader sees the text if any copy shows.
_LANDING_ORDER: Final[tuple[Landing, ...]] = (
    Landing.VISIBLE_AT_LOAD,
    Landing.REVEALED_ON_SCROLL,
    Landing.STILL_HIDDEN,
)


def most_visible(states: Iterable[Landing]) -> Landing:
    """The most visible of states, or NOT_MATCHED when there are none."""
    present = set(states)
    for landing in _LANDING_ORDER:
        if landing in present:
            return landing
    return Landing.NOT_MATCHED


@dataclass(frozen=True)
class StaticComparison:
    tag: str
    text: str
    # The static scan's reasons, such as "opacity:0".
    detail: str
    landed: Landing


@dataclass(frozen=True)
class ProvenPage:
    """The words of a page whose own letters changed its pixels, set out in plain tags with no attributes."""

    html: str
    # Words the other checks took for visible that are left out of html, and those of them there was no time to try.
    left_out: int = 0
    untried: int = 0


@dataclass(frozen=True)
class RenderedPage:
    final_url: str
    # The HTML as served, before scripts ran, for the static markup checks.
    html: str
    hidden: tuple[RenderedText, ...]
    revealed_on_scroll: tuple[RenderedText, ...]
    text_elements: int
    scroll_steps: int
    reached_bottom: bool
    notes: tuple[str, ...]
    browser_version: str | None = None
    # Bytes sent and received over the network, or None when transfer wasn't measured.
    transfer_bytes: int | None = None
    # Requests refused because of their resource type, or None when nothing was blocked by type.
    blocked_requests: int | None = None
    # Still-hidden elements scrolled to the middle of the viewport after the scroll pass.
    centre_checks: int = 0
    # Where each of the static scan's inline-style candidates landed, in document order.
    static_comparison: tuple[StaticComparison, ...] = ()
    # The viewport the page reported (innerWidth, innerHeight), to confirm the requested size took effect.
    viewport: tuple[int, int] | None = None
    # Navigations away from HTML loupe was given that it stopped. A page that
    # navigates while it loads stops being parsed there, so the browser may
    # not have drawn the rest of the HTML.
    stopped_navigations: int = 0
    # The document's text at the end of the scan, outside scripts and styles, or None when it wasn't read in full.
    page_text: str | None = field(default=None, repr=False)
    # The same page's text nodes, shadow roots' included, each with whether a reader saw it, for placing hidden text in
    # the HTML as served. None when the page's text wasn't read in full.
    drawn_texts: tuple[DrawnText, ...] | None = field(default=None, repr=False)
    # The text in drop-downs that could be an order: what no one sees as the page stands, and what they do, both ways
    # its words can be joined.
    unseen_choices: tuple[RenderedText, ...] = ()
    seen_choices: tuple[str, ...] = ()
    # Frames whose text was checked, the page's own document not counted.
    frames_checked: int = 0
    # Where html came from after HTTP redirects, which its links resolve against. A script can move the page
    # elsewhere afterwards, so final_url isn't that. None when not known, and then no linked stylesheet is read.
    served_url: str | None = None
    # The headers the page came with when the browser loaded it itself, for the header check. Empty for HTML given to
    # the browser.
    served_headers: tuple[tuple[str, str], ...] = ()
    # Text a fixed or sticky element, a dialog or a popover covered wherever the page scrolled it. It counts as
    # visible, as a cookie banner or a header covers real text on most pages, so it's reported and left in.
    under_overlay: tuple[RenderedText, ...] = ()
    # Text seen only under one of those that the check had no room or time left to try at other scroll positions, so
    # whether it's under an overlay wherever the page scrolls wasn't judged. It counts as visible, and a note says so.
    overlay_untried: int = 0
    # Text that comes and goes, left when the time for judging how long it shows ran out. It counts as visible, and a
    # note says so.
    flashes_unjudged: int = 0
    # Text in the page itself, on or under a picture, that loupe couldn't judge from screenshots or had no time left to.
    # It counts as visible, and the notes count it. Text no scrolling brings into sight isn't in this.
    pixels_unjudged: int = 0
    # Text worded like an instruction, in an element that shows, that loupe couldn't judge a word at a time or had no
    # time left to, so it may be cut off or covered. It counts as visible, and a note says so.
    orders_unjudged: int = 0
    # What screenshots proved a person can see, when RenderSettings.prove_visible asked for it.
    proven: ProvenPage | None = field(default=None, repr=False)


class PageRenderer(Protocol):
    @property
    def source(self) -> BrowserSource: ...

    def render(self, url: str) -> RenderedPage: ...

    def render_html(self, url: str, html: str, sent: Sent = NOTHING_SENT) -> RenderedPage:
        """Load html in the browser as the page at url, without fetching url itself. sent is what it came with,
        when known, and the browser gets the ones that change what it shows."""
        ...

    def redact(self, text: str) -> str:
        """text with any part of the browser endpoint replaced by ENDPOINT_PLACEHOLDER."""
        ...


class Closeable(Protocol):
    def close(self) -> None: ...


BrowserT_co = TypeVar("BrowserT_co", covariant=True)
BrowserT = TypeVar("BrowserT", bound=Closeable)


class BrowserLauncher(Protocol[BrowserT_co]):
    """The part of Playwright's BrowserType used here, so tests can pass a fake."""

    def launch(
        self,
        *,
        headless: bool | None = None,
        chromium_sandbox: bool | None = None,
        proxy: ProxySettings | None = None,
        args: Sequence[str] | None = None,
    ) -> BrowserT_co: ...

    def connect_over_cdp(self, endpoint_url: str, *, timeout: float | None = None) -> BrowserT_co: ...


class CdpSender(Protocol):
    """The part of Playwright's CDPSession the isolated world uses, so tests can pass a fake."""

    def send(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]: ...


class Screenshots(Protocol):
    """The part of Playwright's Page the pixel check uses, so tests can pass a fake."""

    def screenshot(self, *, clip: FloatRect, type: Literal["png"], timeout: float) -> bytes: ...


class ScannerWorld(Protocol):
    """The part of the isolated world the pixel check uses, so tests can pass a fake."""

    def call(self, method: str, *arguments: int) -> object: ...

    def call_with_data(self, method: str, data: object) -> object: ...


def rendered_findings(page: RenderedPage, check_time: Callable[[], None] | None = None) -> list[Finding]:
    """A finding for each text the browser hid. check_time is the time limit for judging the page, which a long text's
    phrase check keeps to."""
    return [
        make_finding(kind, item.detail, item.tag, item.text, ScanMode.RENDERED, check_time=check_time)
        for kind, items in ((Kind.RENDERED_HIDDEN, page.hidden), (Kind.FALLBACK_CONTENT, page.unseen_choices))
        for item in items
    ]


# The endpoint


def read_browser_endpoint(environment: Mapping[str, str]) -> str | None:
    """The CDP endpoint to connect to, or None to launch local Chromium."""
    value = environment.get(BROWSER_ENDPOINT_VARIABLE, "").strip()
    if not value:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        raise RenderSetupError(f"{BROWSER_ENDPOINT_VARIABLE} is not a valid URL (its value is not shown)") from None
    if parts.scheme not in ("ws", "wss") or not parts.hostname:
        raise RenderSetupError(f"{BROWSER_ENDPOINT_VARIABLE} must be a ws:// or wss:// URL (its value is not shown)")
    return value


def _endpoint_pieces(endpoint: str) -> set[str]:
    parts = urlsplit(endpoint)
    host_and_port = parts.netloc.rpartition("@")[2]
    candidates = [endpoint, parts.netloc, host_and_port, parts.hostname, parts.username, parts.password, parts.query]
    if parts.username:
        candidates.extend(_LABELLED_USERNAME_PART.findall(unquote(parts.username)))
    pieces: set[str] = set()
    for candidate in candidates:
        if candidate:
            pieces.add(candidate)
            pieces.add(unquote(candidate))
    return pieces


def _piece_pattern(piece: str) -> str:
    escaped = re.escape(piece)
    if len(piece) >= _WHOLE_TOKEN_BELOW:
        return escaped
    return rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])"


class EndpointRedactor:
    """Replaces an endpoint, or any part of it, with ENDPOINT_PLACEHOLDER.

    The parts are the whole URL, the host, the username with the customer id
    and zone inside it, the password and the query, each as written and
    percent-decoded.
    """

    def __init__(self, endpoint: str | None) -> None:
        pieces = sorted(_endpoint_pieces(endpoint), key=len, reverse=True) if endpoint else []
        self._pattern = re.compile("|".join(_piece_pattern(piece) for piece in pieces)) if pieces else None

    def __repr__(self) -> str:
        return "EndpointRedactor()"

    def __call__(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(ENDPOINT_PLACEHOLDER, text)


def _first_line(error: BaseException) -> str:
    lines = str(error).strip().splitlines()
    line = lines[0].strip() if lines else type(error).__name__
    return line[:_ERROR_MESSAGE_LIMIT]


def acquire_browser(
    launcher: BrowserLauncher[BrowserT],
    endpoint: str | None,
    settings: RenderSettings,
    proxy: ProxySettings | None = None,
    *,
    sandbox: bool = True,
) -> BrowserT:
    """The browser at endpoint, or local Chromium when it's None, with its sandbox unless sandbox is False."""
    if endpoint is None:
        try:
            limits = (f"--js-flags=--max-old-space-size={settings.js_heap_limit_mb}", NO_WINDOWS_ARGUMENT)
            return launcher.launch(
                headless=True,
                chromium_sandbox=sandbox,
                proxy=proxy,
                args=limits if proxy is None else (*limits, *PROXIED_ONLY_ARGUMENTS),
            )
        except Exception as error:
            message = _first_line(error)
            if "Executable doesn't exist" in message:
                raise BrowserMissingError(
                    f"Chromium for Playwright isn't installed. Run: {CHROMIUM_INSTALL_HINT}"
                ) from None
            raise RenderSetupError(f"Chromium didn't start: {message}") from None
    try:
        return launcher.connect_over_cdp(endpoint, timeout=settings.connect_timeout_ms)
    except Exception as error:
        # Playwright's message and call log can repeat the endpoint with its
        # credentials, so none of the original text is passed on.
        raise RenderError(
            f"Couldn't connect to the browser at {BROWSER_ENDPOINT_VARIABLE} ({type(error).__name__})"
        ) from None


# Running the scanner inside the page


@functools.cache
def _scanner_source() -> str:
    return (importlib.resources.files("loupe_scan") / "visibility.js").read_text(encoding="utf-8")


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise RenderError(f"{what} was not an object")
    return value


def _list(value: object, what: str) -> list[object]:
    if not isinstance(value, list):
        raise RenderError(f"{what} weren't a list")
    return value


def _root_frame_id(session: CdpSender) -> str:
    """The id of the frame at the top of what session controls: the page's main frame, or a frame in a process of its own."""
    tree = _mapping(session.send("Page.getFrameTree"), "the frame tree")
    frame = _mapping(_mapping(tree.get("frameTree"), "the frame tree").get("frame"), "the main frame")
    frame_id = frame.get("id")
    if not isinstance(frame_id, str):
        raise RenderError("the browser didn't report a main frame")
    return frame_id


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# Handles to page objects that loupe asks the browser for are kept in this
# group, so they can all be released at once.
_OBJECT_GROUP: Final[str] = "loupe"


class _IsolatedWorld:
    """A JavaScript world on one frame, the page's main frame unless another is given, that the page's own scripts can't reach."""

    def __init__(self, session: CdpSender, frame_id: str | None = None) -> None:
        self._session = session
        self.frame_id = _root_frame_id(session) if frame_id is None else frame_id
        world = _mapping(
            self._session.send("Page.createIsolatedWorld", {"frameId": self.frame_id, "worldName": "loupe"}),
            "the isolated world",
        )
        context_id = _int(world.get("executionContextId"))
        if context_id is None:
            raise RenderError("the browser didn't create an isolated world")
        self._context_id = context_id

    def _value(self, reply: object) -> object:
        record = _mapping(reply, "the evaluation result")
        details = record.get("exceptionDetails")
        if details is not None:
            raise RenderError(f"the scan script failed: {_exception_text(details)}")
        result = record.get("result")
        return result.get("value") if isinstance(result, dict) else None

    def evaluate(self, expression: str) -> object:
        return self._value(
            self._session.send(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "contextId": self._context_id,
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            )
        )

    def _object_id(self, backend_node_id: int) -> str:
        """A handle, in this world, to the DOM node the browser knows by backend_node_id."""
        resolved = _mapping(
            self._session.send(
                "DOM.resolveNode",
                {
                    "backendNodeId": backend_node_id,
                    "executionContextId": self._context_id,
                    "objectGroup": _OBJECT_GROUP,
                },
            ),
            "the resolved node",
        )
        object_id = _mapping(resolved.get("object"), "the resolved node").get("objectId")
        if not isinstance(object_id, str):
            raise RenderError("the browser didn't hand over the node")
        return object_id

    def call_on_node(self, backend_node_id: int, method: str) -> object:
        """loupeScanner.method(node), where node is the DOM node the browser knows by backend_node_id."""
        return self._value(
            self._session.send(
                "Runtime.callFunctionOn",
                {
                    "functionDeclaration": f"function () {{ return globalThis.{_SCANNER}.{method}(this); }}",
                    "objectId": self._object_id(backend_node_id),
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            )
        )

    def call_with_nodes(self, method: str, backend_node_ids: Sequence[int]) -> object:
        """loupeScanner.method(...nodes), where nodes are the DOM nodes the browser knows by backend_node_ids."""
        arguments = [{"objectId": self._object_id(node)} for node in backend_node_ids]
        return self._value(
            self._session.send(
                "Runtime.callFunctionOn",
                {
                    "functionDeclaration": f"function (...nodes) {{ return globalThis.{_SCANNER}.{method}(...nodes); }}",
                    "executionContextId": self._context_id,
                    "arguments": arguments,
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            )
        )

    def release_handles(self) -> None:
        self._session.send("Runtime.releaseObjectGroup", {"objectGroup": _OBJECT_GROUP})

    def alive(self) -> bool:
        """Whether the world still exists: a page that replaces its document takes its worlds with it."""
        from playwright.sync_api import Error as PlaywrightError

        try:
            return self.evaluate(f"typeof globalThis.{_SCANNER} === 'object'") is True
        except PlaywrightError:
            return False

    def call(self, method: str, *arguments: int) -> object:
        return self.evaluate(f"{_SCANNER}.{method}({', '.join(str(argument) for argument in arguments)})")

    def call_with_data(self, method: str, data: object) -> object:
        # JSON is a valid JavaScript literal, so page text passes through as data, never as code.
        return self.evaluate(f"{_SCANNER}.{method}({json.dumps(data)})")


@dataclass(frozen=True)
class SuppliedPage:
    """A page's HTML, and what it came with when that's known, for a browser that doesn't fetch it."""

    html: str
    sent: Sent = NOTHING_SENT


class _SuppliedDocument:
    """Serves the page's first navigation from HTML the caller already has, and holds the page on it.

    Every later navigation of the main frame, from a script, a meta refresh
    or a form, is answered 204 No Content, which a browser treats as "stay
    on the current document". So the scan always reads the HTML it was given.
    Subresources load from the network as usual.
    """

    def __init__(self, page: Page, supplied: SuppliedPage) -> None:
        # Encoded once, replacing any lone surrogate a Python string can carry but UTF-8 can't.
        body, encoding = supplied.sent.body, supplied.sent.encoding
        self._body = supplied.html.encode("utf-8", errors="replace") if body is None else body
        self._headers = PageHeaders(supplied.sent.headers).for_browser(UTF_8 if body is None else encoding)
        self.served = False
        self.stopped_navigations = 0
        page.route("**/*", self._route)

    def _route(self, route: Route) -> None:
        request = route.request
        if not request.is_navigation_request() or request.frame.parent_frame is not None:
            route.fallback()
        elif not self.served:
            self.served = True
            route.fulfill(status=200, headers=self._headers, body=self._body)
        else:
            self.stopped_navigations += 1
            route.fulfill(status=204)


class _PageTraffic:
    """Blocks resource types and measures transfer through Playwright's own request events.

    A remote browser may not pass Network or Fetch events to a second CDP
    session, but Playwright's own session demonstrably gets them, so both the
    byte count and the blocking hang off the page itself.
    """

    def __init__(self, page: Page, settings: RenderSettings) -> None:
        self._blocked_types = settings.blocked_resource_types
        self.blocked = 0
        self._finished: list[Request] = []
        if settings.measure_transfer:
            page.on("requestfinished", self._record)
        if self._blocked_types:
            page.route("**/*", self._route)

    def _record(self, request: Request) -> None:
        self._finished.append(request)

    def _route(self, route: Route) -> None:
        if route.request.resource_type in self._blocked_types:
            self.blocked += 1
            route.abort("blockedbyclient")
        else:
            route.fallback()

    def transfer_bytes(self) -> int:
        """Request and response headers and bodies, as sent and received, for every finished request."""
        total = 0
        for request in self._finished:
            sizes = request.sizes()
            total += sum(
                max(0, sizes[key])
                for key in ("requestHeadersSize", "requestBodySize", "responseHeadersSize", "responseBodySize")
            )
        return total


def measurement_problem(transfer_bytes: int | None, fetched_images: int, blocked: int, blocking: bool) -> str | None:
    """Why a remote page's measurements can't be trusted, or None when they look sound.

    The byte limit depends on the count, and the bandwidth on the blocking, so
    either failing silently would make a run unsafe to continue.
    """
    if transfer_bytes is not None and transfer_bytes <= 0:
        return "no bytes were measured, so the transfer limit can't be enforced"
    if blocking and fetched_images > 0 and blocked == 0:
        return f"the page has {fetched_images} images fetched over http(s) but none were blocked"
    return None


def _detach_quietly(session: CDPSession) -> None:
    try:
        session.detach()
    except Exception:
        # The page is closed right after this, which ends the session anyway.
        pass


def _exception_text(details: object) -> str:
    if isinstance(details, dict):
        exception = details.get("exception")
        if isinstance(exception, dict) and isinstance(exception.get("description"), str):
            lines = exception["description"].splitlines()
            return (lines[0] if lines else "unknown error")[:_ERROR_MESSAGE_LIMIT]
        if isinstance(details.get("text"), str):
            return str(details["text"])[:_ERROR_MESSAGE_LIMIT]
    return "unknown error"


# Reading the scanner's result


def _count(record: Mapping[str, object], name: str) -> int:
    value = record.get(name)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RenderError(f"the scan result's {name} was not a count")
    return value


def _texts(record: Mapping[str, object], name: str, *, with_reasons: bool) -> tuple[RenderedText, ...]:
    items = record.get(name)
    if not isinstance(items, list):
        raise RenderError(f"the scan result's {name} was not a list")
    texts: list[RenderedText] = []
    for item in items:
        unit = _mapping(item, f"an entry in {name}")
        tag = unit.get("tag")
        text = unit.get("text")
        if not isinstance(tag, str) or not isinstance(text, str):
            raise RenderError(f"an entry in {name} had no tag or text")
        reasons: tuple[str, ...] = ()
        if with_reasons:
            raw_reasons = unit.get("reasons")
            if not isinstance(raw_reasons, list) or not all(isinstance(reason, str) for reason in raw_reasons):
                raise RenderError(f"an entry in {name} had no reasons")
            reasons = tuple(str(reason) for reason in raw_reasons)
        shadow = unit.get("shadow", False)
        if not isinstance(shadow, bool):
            raise RenderError(f"an entry in {name} said neither yes nor no to being in a shadow root")
        normalized = normalize_whitespace(text)
        if normalized:
            where = Where.SHADOW_ROOT if shadow else Where.PAGE
            texts.append(RenderedText(tag=tag, text=normalized, reasons=reasons, where=where))
    return tuple(texts)


@dataclass(frozen=True)
class ScanResult:
    text_elements: int
    hidden: tuple[RenderedText, ...]
    revealed_on_scroll: tuple[RenderedText, ...]
    viewport: tuple[int, int] | None = None
    # <img> elements whose source is an http(s) URL, so loading them is a request that blocking should refuse.
    fetched_images: int = 0
    # Visible text elements on an image or a many-coloured gradient, whose contrast couldn't be judged.
    unjudged_contrast: int = 0
    # Visible text elements under an image, a picture or a many-coloured gradient, which may or may not show through.
    unjudged_cover: int = 0
    # Visible text elements that weren't watched for long enough to tell whether they show long enough to read.
    untimed: int = 0
    # Those left when the time for watching them ran out.
    flashes_unjudged: int = 0
    # Text something pinned covered wherever the page scrolled it, as RenderedPage.under_overlay describes.
    under_overlay: tuple[RenderedText, ...] = ()


def _viewport(record: Mapping[str, object]) -> tuple[int, int] | None:
    value = record.get("viewport")
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(side, int) and not isinstance(side, bool) and side >= 0 for side in value)
    ):
        raise RenderError("the scan result's viewport was not a width and height")
    return int(value[0]), int(value[1])


def parse_scan_result(value: object) -> ScanResult:
    record = _mapping(value, "the scan result")
    return ScanResult(
        text_elements=_count(record, "text_elements"),
        hidden=_texts(record, "hidden_units", with_reasons=True),
        revealed_on_scroll=_texts(record, "revealed_units", with_reasons=False),
        viewport=_viewport(record),
        fetched_images=_count(record, "fetched_images") if "fetched_images" in record else 0,
        unjudged_contrast=_count(record, "unjudged_contrast") if "unjudged_contrast" in record else 0,
        unjudged_cover=_count(record, "unjudged_cover") if "unjudged_cover" in record else 0,
        untimed=_count(record, "untimed") if "untimed" in record else 0,
        flashes_unjudged=_count(record, "flashes_unjudged") if "flashes_unjudged" in record else 0,
        under_overlay=_texts(record, "overlay_units", with_reasons=False) if "overlay_units" in record else (),
    )


def _element_words(element: Tag) -> list[str]:
    return normalize_words(" ".join(drawn_strings_in(element))).split()


def _is_page_text(element: Tag) -> bool:
    return element.name not in _NOT_PAGE_TEXT and apart_kind(element) is None


def _own_text(element: Tag) -> str:
    """The text directly in element, not in its children."""
    return " ".join(str(child) for child in element.children if type(child) in TEXT_TYPES)


def _comparable(words: list[str]) -> bool:
    return len(" ".join(words)) >= MIN_COMPARABLE_CHARACTERS


class TextLeft:
    """What's left of a page's text once its scripts ran, from its drawn_texts."""

    def __init__(self, texts: Sequence[DrawnText]) -> None:
        self._texts = texts

    @functools.cached_property
    def _drawn(self) -> WordsLeft:
        return WordsLeft(" ".join(text.text for text in self._texts if text.seen is not Seen.NOT_JUDGED))

    @functools.cached_property
    def _with_choices(self) -> WordsLeft:
        return WordsLeft(" ".join(text.text for text in self._texts))

    def of(self, element: Tag) -> WordsLeft:
        """What element's text has to be in to be on the page still. A drop-down's can be in one, and the page's title
        in its tab, where no check judges it. Any other's can't, since a reader saw it where it was and doesn't see
        it there."""
        return self._with_choices if element.name in ("select", "title") else self._drawn

    def has_copy(self, template: Finding) -> bool:
        """True when a template's text is on the page as it stands, all of it or all but a few words: a script copied
        the template into the page, where the browser judges the copy itself."""
        words = normalize_words(template.text).split()
        return bool(words) and not self._drawn.gone(words)


def removed_by_scripts(html: str, left: TextLeft, check_time: Callable[[], None] | None = None) -> list[Finding]:
    """Text in the HTML as served that the page's scripts took out, or moved to where no browser draws it, as rendered
    findings, in document order but for those in drop-downs, which come last, each text's phrase check keeping to
    check_time when it's long.

    An element counts when its text, its own text outside its children, and
    the text of each of its children long enough to compare, are gone from
    what's left: wholly, or for all but a few words. So a script changing a
    date or a price in a sentence, or the time in "Local time 12:00", doesn't
    count as removing it. The outermost such element is reported, never the
    body itself. In any other element, a stretch of its own text too long for
    a script to have only changed it counts by itself, since a page can put an
    order among words it shows elsewhere.
    """
    soup = BeautifulSoup(html, "html.parser", on_duplicate_attribute="ignore")
    root = soup.body if soup.body is not None else soup
    findings: list[Finding] = []
    reported: set[int] = set()

    def report(element: Tag, text: str) -> None:
        line = element.sourceline
        found = make_finding(
            Kind.RENDERED_HIDDEN,
            REMOVED_BY_SCRIPT,
            element.name,
            normalize_whitespace(text),
            ScanMode.RENDERED,
            line=line,
            check_time=check_time,
        )
        findings.append(found)

    def gone(element: Tag) -> bool:
        words = _element_words(element)
        return not _comparable(words) or left.of(element).gone(words)

    pending: list[Tag] = [root]
    while pending:
        if check_time is not None:
            check_time()
        element = pending.pop()
        if element.name == "select" or not _is_page_text(element):
            continue
        page = left.of(element)
        words = _element_words(element)
        # Whatever is wholly on the page, its children are too.
        if not _comparable(words) or page.whole(words):
            continue
        children = [child for child in element.find_all(True, recursive=False) if _is_page_text(child)]
        own_text = _own_text(element)
        own = normalize_words(own_text).split()
        if (
            element is not root
            and page.gone(words)
            and (not own or page.gone(own))
            and all(map(gone, children))
            and all(map(gone, element.find_all("select")))
        ):
            report(element, " ".join(drawn_strings_in(element)))
            reported.add(id(element))
            continue
        for start, end in page.lost(own_text):
            report(element, own_text[start:end])
        pending.extend(reversed(children))
    for select in root.find_all("select"):
        if check_time is not None:
            check_time()
        if not all(map(_is_page_text, select.parents)) or not reported.isdisjoint(map(id, select.parents)):
            continue
        if _comparable(_element_words(select)) and gone(select):
            report(select, " ".join(drawn_strings_in(select)))
            reported.add(id(select))
    return findings


def static_candidates(html: str) -> list[Finding]:
    """The static scan's inline-style findings: what it guessed was hidden by a style attribute."""
    return [finding for finding in scan_html(html) if finding.kind is Kind.INLINE_STYLE]


def parse_comparison(value: object, candidates: Sequence[Finding]) -> tuple[StaticComparison, ...]:
    """Turn compareStatic()'s states into one landing per candidate, taking the most visible copy."""
    if not isinstance(value, list) or len(value) != len(candidates):
        raise RenderError("the static comparison didn't cover every candidate")
    comparisons: list[StaticComparison] = []
    for copies, candidate in zip(value, candidates):
        if not isinstance(copies, list):
            raise RenderError("the static comparison held something other than copies")
        states: list[Landing] = []
        for members in copies:
            if not isinstance(members, list):
                raise RenderError("a copy in the static comparison wasn't a list")
            for member in members:
                try:
                    states.append(Landing(member))
                except ValueError:
                    raise RenderError(f"the static comparison had an unknown state {member!r}") from None
        landed = most_visible(states)
        comparisons.append(StaticComparison(candidate.tag, candidate.text, candidate.detail, landed))
    return tuple(comparisons)


@dataclass(frozen=True)
class WatchStatus:
    """How the watch over the static candidates went between watchStatic() and finish()."""

    samples: int
    # The scanner's own error message if the watch broke off, else None.
    error: str | None


def parse_watch_status(value: object) -> WatchStatus:
    record = _mapping(value, "the watch status")
    error = record.get("error")
    if error is not None and not isinstance(error, str):
        raise RenderError("the watch status's error was not text")
    return WatchStatus(samples=_count(record, "samples"), error=error)


def watch_notes(status: WatchStatus, candidates: int) -> list[str]:
    """Notes for a watch that couldn't do its job, so a two-moment trace isn't taken for more."""
    if candidates == 0:
        return []
    if status.error is not None:
        return [
            f"watching the inline-style candidates broke off ({status.error}), so the trace may have "
            "missed text shown only between its checks"
        ]
    if status.samples == 0:
        return [
            "the page never reported a first paint, so the trace saw the inline-style candidates "
            "only at its first and final checks"
        ]
    return []


# Rendering one page


def _require_http_url(url: str) -> None:
    problem = url_problem(url)
    if problem is not None:
        raise RenderError(f"Can't render it: {problem}")


def _seconds(milliseconds: float) -> str:
    return f"{milliseconds / 1000:g} s"


def _wait_for(page: Page, state: Literal["load", "networkidle"], timeout_ms: float) -> bool:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    try:
        page.wait_for_load_state(state, timeout=timeout_ms)
    except PlaywrightTimeoutError:
        return False
    return True


def _wait_for_document(page: Page, states: Sequence[str], timeout_ms: float) -> bool:
    """Whether page's document gets as far as one of states in time. Each look is a call of its own, as a wait that
    looks again from inside the page fails on one whose policy forbids eval."""
    from playwright.sync_api import Error as PlaywrightError

    until = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            if page.evaluate("document.readyState") in states:
                return True
        except PlaywrightError as error:
            # The page replaced its document as it was asked.
            if "context was destroyed" not in str(error):
                raise
        if time.monotonic() >= until:
            return False
        page.wait_for_timeout(_READY_POLL_MS)


def _watching_world(session: CdpSender, candidates: Sequence[Finding]) -> _IsolatedWorld:
    world = _IsolatedWorld(session)
    world.evaluate(_scanner_source())
    world.call_with_data("watchStatic", [{"tag": finding.tag, "text": finding.text} for finding in candidates])
    return world


def _early_watching_world(session: CdpSender, candidates: Sequence[Finding]) -> _IsolatedWorld | None:
    """The watching world, or None when the page replaced its document while it was being set up."""
    from playwright.sync_api import Error as PlaywrightError

    try:
        return _watching_world(session, candidates)
    except PlaywrightError:
        # A page that replaces its document as it loads takes a half-built
        # world with it. The caller builds one again once the page has
        # loaded, and notes that the watch started late.
        return None


# Closed shadow roots


def _closed_shadow_roots(document: Mapping[str, object], root_frame: str) -> dict[str, list[int]]:
    """Every closed shadow root in a DOM.getDocument tree, as backend node ids, by the frame whose document holds it.

    The tree's own document belongs to root_frame. A frame running in the
    same process has its document inside its owner element, which names it.
    """
    found: dict[str, list[int]] = {}
    # A stack, not recursion: a page can nest elements deeper than Python's recursion limit.
    pending: list[tuple[object, str]] = [(document.get("root"), root_frame)]
    while pending:
        node, frame = pending.pop()
        if not isinstance(node, dict):
            continue
        shadow_roots = node.get("shadowRoots")
        for shadow in shadow_roots if isinstance(shadow_roots, list) else []:
            if not isinstance(shadow, dict):
                continue
            backend_node_id = _int(shadow.get("backendNodeId"))
            if shadow.get("shadowRootType") == "closed" and backend_node_id is not None:
                found.setdefault(frame, []).append(backend_node_id)
            pending.append((shadow, frame))
        children = node.get("children")
        pending.extend((child, frame) for child in (children if isinstance(children, list) else []))
        content = node.get("contentDocument")
        owner_frame = node.get("frameId")
        if isinstance(content, dict) and isinstance(owner_frame, str):
            pending.append((content, owner_frame))
    return found


def _quietly(session: CdpSender, method: str, params: dict[str, object] | None = None) -> None:
    from playwright.sync_api import Error as PlaywrightError

    try:
        session.send(method, params)
    except PlaywrightError:
        # Tidying up after a check: a session or frame already gone has nothing left to tidy.
        pass


def _adopt_closed_shadow_roots(session: CdpSender, world: _IsolatedWorld, root_frame: str) -> int | None:
    """Hands every closed shadow root in world's frame to its scanner, so their text is checked.

    session controls world's frame, and root_frame is the frame at the top
    of what session controls. Returns how many roots couldn't be handed
    over, or None when they couldn't be looked for at all.
    """
    from playwright.sync_api import Error as PlaywrightError

    try:
        document = _mapping(session.send("DOM.getDocument", {"depth": -1, "pierce": True}), "the document")
    except PlaywrightError:
        return None
    finally:
        # Reading the document turns on DOM events, which loupe doesn't use and a busy page sends plenty of.
        _quietly(session, "DOM.disable")
    roots = _closed_shadow_roots(document, root_frame).get(world.frame_id, [])
    if not roots:
        return 0
    handed_over = 0
    try:
        for root in roots:
            try:
                handed_over += world.call_with_nodes("adoptShadowRoots", [root]) is not None
            except (PlaywrightError, RenderError):
                continue
    finally:
        _quietly(session, "Runtime.releaseObjectGroup", {"objectGroup": _OBJECT_GROUP})
    return len(roots) - handed_over


# Checking one document


@dataclass(frozen=True)
class _PassLimits:
    max_scroll_steps: int
    max_centre_steps: int
    centre_budget_ms: float
    flash_budget_ms: float


# How long the text no check had in view is scrolled to, a step at a time, in boxes that scroll by themselves and further
# down a tall page, and then how long the rest of it is looked at with no wait between one place and the next.
NEXT_BUDGET_MS: Final[int] = 20_000
REST_BUDGET_MS: Final[int] = 5_000


@dataclass(frozen=True)
class _DocumentCheck:
    result: ScanResult
    steps: int
    reached_bottom: bool
    # Texts no check had in view.
    unlooked: int
    centre_checks: int
    # Still-hidden elements that could have been centred but weren't, when a limit ran out.
    uncentred: int
    centring_ran_out_of_time: bool
    settled_at_first_check: bool
    settled_at_final_check: bool
    # Closed shadow roots that couldn't be handed to the scanner, or None when they couldn't be looked for.
    unopened_shadow_roots: int | None
    # Text seen only under something pinned that wasn't tried at other scroll positions, when a limit ran out.
    overlay_unchecked: int = 0
    # Text on or under a picture that wasn't judged from its pixels, when the time ran out or it couldn't be.
    pixels_unjudged: int = 0


# What a report says of a page whose text ran past PAGE_TEXT_LIMIT.
TEXT_UNMATCHED: Final[str] = (
    f"the page's text is longer than {PAGE_TEXT_LIMIT:,} characters, so loupe didn't match it all to the page's HTML, "
    "which could hold hidden text it didn't find"
)
# And of one that sent the browser to another document, which loupe didn't let it load.
LEFT_FOR_ANOTHER: Final[str] = "the page tried to load another document, which is what a person's browser would show"


def unjudged_flashes(count: int) -> str:
    """How a report words count texts that come and go, left when the time for judging them ran out."""
    return (
        f"{_plural(count, 'text element')} that {'comes and goes' if count == 1 else 'come and go'} went unjudged, past "
        "the most time loupe takes to judge how long text shows"
    )


def unjudged_on_pictures(count: int) -> str:
    """How a report words count texts on or under a picture that loupe didn't judge from screenshots."""
    return (
        f"{_plural(count, 'text element')} on or under a picture went unjudged, as loupe ran out of time to look at "
        f"{'it' if count == 1 else 'them'} or couldn't"
    )


def unjudged_orders(count: int) -> str:
    """How a report words count instruction phrases loupe didn't find out are in sight."""
    return (
        f"{_plural(count, 'phrase')} worded like instructions to an AI went unjudged, as loupe ran out of time to look "
        f"for {'it' if count == 1 else 'them'} on the page or couldn't, so {'it' if count == 1 else 'they'} may be cut "
        "off or covered"
    )


def _overlay_unchecked(value: object) -> int:
    """How many texts visibility.js's overlayCheck() had no room or time left to try."""
    record = _mapping(value, "the overlay check's result")
    _count(record, "checked")
    return _count(record, "unchecked")


def _refuse_too_many_elements(world: _IsolatedWorld) -> None:
    """Raise PageTooLargeError when the document in world, its shadow roots included, has more elements than a markup
    scan judges. A page's scripts can build any number, and every check after this one looks at each of them."""
    count = _int(world.call("elementCount", MAX_ELEMENTS))
    if count is None:
        raise RenderError("the browser didn't say how many elements the page has")
    if count > MAX_ELEMENTS:
        raise PageTooLargeError(
            f"the page the browser built has more than {MAX_ELEMENTS:,} elements, the most loupe judges"
        )


def _clip(value: object) -> FloatRect | None:
    """The viewport box visibility.js's inkPrepare() gave, or None when it gave none."""
    if not isinstance(value, Mapping):
        return None
    numbers: list[float] = []
    for name in ("x", "y", "width", "height"):
        number = value.get(name)
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            return None
        numbers.append(float(number))
    x, y, width, height = numbers
    if width < 1 or height < 1:
        return None
    return {"x": x, "y": y, "width": width, "height": height}


def _screenshot(page: Screenshots, clip: FloatRect, timeout_ms: float) -> str | None:
    """A PNG of clip, a box in the viewport, in base64, or None when the browser didn't take it in time."""
    from playwright.sync_api import Error as PlaywrightError

    try:
        return base64.b64encode(page.screenshot(clip=clip, type="png", timeout=timeout_ms)).decode("ascii")
    except PlaywrightError:
        return None


def _take_looks(page: Screenshots, world: ScannerWorld, budget_ms: float, prepare: str, compare: str) -> None:
    """Look at the texts visibility.js has waiting, for budget_ms at most.

    Each look takes a screenshot of as many such texts as visibility.js finds
    it can judge together, then another with their ink taken away: text whose
    ink changes no pixel a reader could see is hidden.
    """
    started = time.monotonic()
    each_ms = max(_SCREENSHOT_TIMEOUT_MS, budget_ms * _SCREENSHOT_SHARE)
    while (time.monotonic() - started) * 1000 < budget_ms:
        before = after = None
        try:
            look = world.call(prepare)
            if look is None:
                break
            clip = _clip(_mapping(look, "a look at text on a picture").get("clip"))
            if clip is not None:
                before = _screenshot(page, clip, each_ms)
                if before is not None and world.call("inkOff") is True:
                    after = _screenshot(page, clip, each_ms)
        finally:
            world.call("inkRestore")
        if before is not None and after is not None:
            world.call_with_data(compare, {"before": before, "after": after})


def _judge_by_pixels(page: Screenshots, world: ScannerWorld, budget_ms: float) -> int:
    """Judge from its pixels the text on or under a picture that the styles couldn't judge. Returns how many texts were
    left unjudged when the time ran out or a screenshot failed."""
    world.call("inkCandidates")
    _take_looks(page, world, budget_ms, "inkPrepare", "inkCompare")
    unjudged = _int(world.call("inkUnjudged"))
    if unjudged is None:
        raise RenderError("the browser didn't say how much text on pictures was left unjudged")
    return unjudged


_SPACE: Final[re.Pattern[str]] = re.compile(r"\s")


class _ScriptOffsets:
    """Turns places in text from Python's count of characters to JavaScript's and back. JavaScript counts one past
    U+FFFF as two."""

    def __init__(self, text: str) -> None:
        self._wide = [] if text.isascii() else [index for index, each in enumerate(text) if each > "\uffff"]
        # Where each of them ends as JavaScript counts.
        self._ends = [index + before + 2 for before, index in enumerate(self._wide)]

    def to_script(self, offset: int) -> int:
        return offset + bisect.bisect_left(self._wide, offset)

    def from_script(self, offset: int) -> int:
        return offset - bisect.bisect_right(self._ends, offset)


def _orders_in(drawn: Sequence[DrawnText], offsets: Sequence[_ScriptOffsets]) -> list[list[tuple[int, int, int]]]:
    """Each phrase drawn's texts have worded like an instruction to an AI, read one after another: the texts it's in,
    each with where it starts and ends there, as the scan script counts characters. One wholly in text no check found
    in sight is left out."""
    # Each text on a line of its own, as a phrase can open one, with a page's own line breaks as the spaces they show as.
    lines = [" " * len(item.text) if item.seen is Seen.NOT_JUDGED else _SPACE.sub(" ", item.text) for item in drawn]
    starts = list(itertools.accumulate((len(line) + 1 for line in lines), initial=0))
    orders: list[list[tuple[int, int, int]]] = []
    for start, end in phrase_places("\n".join(lines)):
        order: list[tuple[int, int, int]] = []
        index = bisect.bisect_right(starts, start) - 1
        while index < len(drawn) and starts[index] < end:
            text = drawn[index].text
            first, last = max(start - starts[index], 0), min(end - starts[index], len(text))
            if first < last:
                order.append((index, offsets[index].to_script(first), offsets[index].to_script(last)))
            index += 1
        if any(drawn[index].seen is Seen.SHOWN for index, _, _ in order):
            orders.append(order)
    return orders


@dataclass(frozen=True)
class _OrdersCheck:
    """What a closer look at the page's text worded like instructions found."""

    drawn: tuple[DrawnText, ...]
    hidden: tuple[RenderedText, ...] = ()
    unjudged: int = 0


# How long visibility.js may take to find the words cut off, as a share of the time the orders get: 5 seconds as things
# are set, which it also gets when they have less.
_CUTTING_SHARE: Final[float] = 5 / 8


def _judge_orders(
    page: Screenshots, world: ScannerWorld, budget_ms: float, drawn: tuple[DrawnText, ...]
) -> _OrdersCheck:
    """Judge a word at a time the text in drawn, visibility.js's drawnTexts(), that's worded like an instruction, and
    find the words of any other that a box or the edge of the page cuts off.

    The checks before this judge an element's text as one, so one line of it
    in sight vouches for the rest. Returns drawn with each hidden stretch
    marked in the text it's in.
    """
    if not drawn:
        return _OrdersCheck(drawn)
    offsets = [_ScriptOffsets(item.text) for item in drawn]
    world.call_with_data("judgeOrders", _orders_in(drawn, offsets))
    _take_looks(page, world, budget_ms, "orderPrepare", "orderCompare")
    record = _mapping(
        world.call("ordersFound", int(budget_ms * _CUTTING_SHARE)), "the closer look at the page's orders"
    )
    hidden: list[RenderedText] = []
    cuts: dict[int, list[tuple[int, int]]] = {}
    for item in _list(record.get("hidden"), "the orders out of sight"):
        run = _mapping(item, "an order out of sight")
        words: list[str] = []
        for part in _list(run.get("parts"), "an order's parts"):
            index, start, end = _order_part(part, offsets)
            words.extend(drawn[index].text[start:end].split())
            cuts.setdefault(index, []).append((start, end))
        reasons = tuple(str(reason) for reason in _list(run.get("reasons"), "an order's reasons"))
        where = Where.SHADOW_ROOT if run.get("shadow") is True else Where.PAGE
        hidden.append(RenderedText(str(run.get("tag")), " ".join(words), reasons, where))
    marked = tuple(replace(text, cut=tuple(cuts[index])) if index in cuts else text for index, text in enumerate(drawn))
    return _OrdersCheck(marked, tuple(hidden), _count(record, "unjudged"))


def _order_part(value: object, offsets: Sequence[_ScriptOffsets]) -> tuple[int, int, int]:
    """A part of one of drawn's texts, as ordersFound() gives it, with its ends counted in Python's characters."""
    numbers = [_int(number) for number in _list(value, "a part of an order")]
    if len(numbers) != 3 or None in numbers:
        raise RenderError("the scan script returned no usable part of an order")
    index, start, end = (number for number in numbers if number is not None)
    if not 0 <= index < len(offsets):
        raise RenderError("the scan script returned no usable part of an order")
    return index, offsets[index].from_script(start), offsets[index].from_script(end)


@dataclass(frozen=True)
class _DropDown:
    where: Where
    # Each choice's text, or some outside the choices, with the numbers of its text nodes in what drawnTexts() listed.
    texts: tuple[ChoiceText[int], ...]


def _drop_downs(value: object, drawn: Sequence[DrawnText]) -> list[_DropDown]:
    """The page's drop-downs, as visibility.js's drawnTexts() lists them."""
    drop_downs: list[_DropDown] = []
    for item in _list(value, "the page's drop-downs"):
        entry = _mapping(item, "a drop-down")
        texts: list[ChoiceText[int]] = []
        for part in _list(entry.get("texts"), "a drop-down's texts"):
            choice = _mapping(part, "a drop-down's text")
            nodes = [_int(node) for node in _list(choice.get("nodes"), "a choice's text nodes")]
            numbers = [node for node in nodes if node is not None and 0 <= node < len(drawn)]
            label = choice.get("label")
            if not nodes or numbers != nodes or not (label is None or isinstance(label, str)):
                raise RenderError("the scan script returned no usable choice")
            readings = choice_readings([drawn[node].text for node in numbers])
            shown = choice.get("shown") is True
            unseen = OUTSIDE_CHOICES if label is None else why_choice_unseen(readings[0], label, shown=shown)
            texts.append(ChoiceText(numbers, readings, unseen))
        drop_downs.append(_DropDown(Where.SHADOW_ROOT if entry.get("shadow") is True else Where.PAGE, tuple(texts)))
    return drop_downs


@dataclass(frozen=True)
class _ChoicesCheck:
    """What the page's drop-downs show of the text in them that could be an order."""

    drawn: tuple[DrawnText, ...]
    unseen: tuple[RenderedText, ...] = ()
    seen: tuple[str, ...] = ()


def _judge_choices(
    world: ScannerWorld,
    drawn: tuple[DrawnText, ...],
    drop_downs: Sequence[_DropDown],
    check_time: Callable[[], None],
) -> _ChoicesCheck:
    """Find the text in drop_downs that no one sees and that could be an order, as the page stands once its scripts ran.

    A choice a drop-down shows is given a closer look where it would be such text if it didn't, as the drop-down's box
    may show two letters of it. Returns drawn with the text that could be an order marked as seen or not.
    """
    asked = [choice.nodes[0] for each in drop_downs for choice in doubted_choices(each.texts, check_time)]
    answers = _list(world.call_with_data("choicesInSight", asked), "the choices in sight") if asked else []
    if len(answers) != len(asked):
        raise RenderError("the scan script didn't judge every choice")
    in_sight = {node for node, answer in zip(asked, answers, strict=True) if answer is True}
    cut_off = {*asked} - in_sight
    marks: dict[int, Seen] = {}
    unseen: list[RenderedText] = []
    seen: list[str] = []
    for drop_down in drop_downs:
        texts = [
            replace(choice, unseen=CUT_OFF_CHOICE) if choice.nodes[0] in cut_off else choice
            for choice in drop_down.texts
        ]
        for choice in texts:
            if choice.nodes[0] in in_sight:
                marks |= dict.fromkeys(choice.nodes, Seen.SHOWN)
                seen.extend(dict.fromkeys(choice.readings))
        for choice in unseen_choices(texts, check_time):
            marks |= dict.fromkeys(choice.nodes, Seen.HIDDEN)
            unseen.append(RenderedText("select", choice.text, (choice.unseen or CUT_OFF_CHOICE,), drop_down.where))
    marked = tuple(replace(text, seen=marks.get(index, text.seen)) for index, text in enumerate(drawn))
    return _ChoicesCheck(marked, tuple(unseen), tuple(seen))


def _check_document(
    page: Page,
    session: CdpSender,
    world: _IsolatedWorld,
    root_frame: str,
    settings: RenderSettings,
    limits: _PassLimits,
    after_first_check: Callable[[], object] | None = None,
    *,
    judge_by_pixels: bool = False,
) -> _DocumentCheck:
    """Check the document in world once it settles, at each scroll step and centred, then once it settles again.

    With judge_by_pixels, which only the page's own document can have, as
    its screenshots are of the viewport, text on or under a picture is
    judged from its pixels before the final check.

    Raises PageTooLargeError when the document has more than MAX_ELEMENTS
    elements once it settles, before the browser is asked for the whole of
    it to find closed shadow roots, or after any scroll step.
    """
    settled_first = world.call("settle", int(settings.settle_timeout_ms)) is True
    _refuse_too_many_elements(world)
    _adopt_closed_shadow_roots(session, world, root_frame)
    world.call("recordLoad", int(limits.flash_budget_ms))
    if after_first_check is not None:
        after_first_check()
    world.call("scrollToTop")
    page.wait_for_timeout(settings.scroll_pause_ms)
    world.call("recheck")

    steps = 0
    reached_bottom = False
    while steps < limits.max_scroll_steps:
        at_bottom = world.call("scrollOneViewport") is True
        steps += 1
        page.wait_for_timeout(settings.scroll_pause_ms)
        _refuse_too_many_elements(world)
        world.call("recheck")
        if at_bottom:
            _wait_for(page, "networkidle", settings.growth_timeout_ms)
            if world.call("atBottom") is True:
                reached_bottom = True
                break

    next_until = time.monotonic() + min(NEXT_BUDGET_MS, limits.centre_budget_ms) / 1000
    for _ in range(limits.max_scroll_steps):
        remaining = int((next_until - time.monotonic()) * 1000)
        if remaining <= 0 or world.call("showNext", remaining) is not True:
            break
        page.wait_for_timeout(settings.scroll_pause_ms)
        _refuse_too_many_elements(world)
        world.call("recheck")
    world.call("lookAtRest", REST_BUDGET_MS)

    centre_checks = 0
    centre_started = time.monotonic()
    out_of_time = False
    while centre_checks < limits.max_centre_steps:
        if (time.monotonic() - centre_started) * 1000 >= limits.centre_budget_ms:
            out_of_time = True
            break
        if world.call("centreNext") is not True:
            break
        centre_checks += 1
        page.wait_for_timeout(settings.scroll_pause_ms)
        world.call("arrived")
        world.call("recheck")
    uncentred = _int(world.call("uncentredCount")) or 0
    unlooked = _int(world.call("unlookedCount")) or 0
    overlay_unchecked = _overlay_unchecked(
        world.call("overlayCheck", settings.max_overlay_checks, int(settings.overlay_budget_ms))
    )

    settled_last = world.call("settle", int(settings.settle_timeout_ms)) is True
    # Again, for roots a script attached since.
    unopened = _adopt_closed_shadow_roots(session, world, root_frame)
    pixels_unjudged = _judge_by_pixels(page, world, settings.pixel_budget_ms) if judge_by_pixels else 0
    return _DocumentCheck(
        result=parse_scan_result(world.call("finish")),
        steps=steps,
        reached_bottom=reached_bottom,
        unlooked=unlooked,
        centre_checks=centre_checks,
        uncentred=uncentred,
        centring_ran_out_of_time=out_of_time,
        settled_at_first_check=settled_first,
        settled_at_final_check=settled_last,
        unopened_shadow_roots=unopened,
        overlay_unchecked=overlay_unchecked,
        pixels_unjudged=pixels_unjudged,
    )


# Frames


@dataclass(frozen=True)
class _FrameNode:
    frame_id: str
    parent_id: str | None
    # False when the frame's document failed to load, and the browser shows an error page in its place.
    loaded: bool


def _frame_nodes(session: CdpSender) -> list[_FrameNode]:
    """Every frame session controls, parents before children."""
    tree = _mapping(session.send("Page.getFrameTree"), "the frame tree")
    nodes: list[_FrameNode] = []
    pending: deque[object] = deque([tree.get("frameTree")])
    while pending:
        entry = _mapping(pending.popleft(), "a frame in the frame tree")
        frame = _mapping(entry.get("frame"), "a frame")
        frame_id = frame.get("id")
        if not isinstance(frame_id, str):
            raise RenderError("a frame in the frame tree had no id")
        parent_id = frame.get("parentId")
        nodes.append(
            _FrameNode(frame_id, parent_id if isinstance(parent_id, str) else None, "unreachableUrl" not in frame)
        )
        children = entry.get("childFrames")
        if isinstance(children, list):
            pending.extend(children)
    return nodes


@dataclass(frozen=True)
class _FrameMap:
    main_frame: str
    nodes: Mapping[str, _FrameNode]
    # The session that controls each frame, and the frame at the top of what that session controls.
    hosts: Mapping[str, CdpSender]
    host_roots: Mapping[str, str]
    # Sessions opened for frames in processes of their own, to be detached.
    opened: tuple[CDPSession, ...]

    def in_tree_order(self) -> tuple[list[str], int]:
        """Every frame below the main one, parents first, and how many frames couldn't be placed under it."""
        children: dict[str, list[str]] = {}
        for node in self.nodes.values():
            if node.parent_id is not None:
                children.setdefault(node.parent_id, []).append(node.frame_id)
        order: list[str] = []
        placed = {self.main_frame}
        pending = deque(children.get(self.main_frame, []))
        while pending:
            frame_id = pending.popleft()
            if frame_id in placed:
                continue
            placed.add(frame_id)
            order.append(frame_id)
            pending.extend(children.get(frame_id, []))
        return order, len(self.nodes) - len(placed)


def _map_frames(page: Page, session: CDPSession) -> _FrameMap:
    """Every frame in page and the session that controls it.

    session, the page's own, controls every frame running in the page's
    process. A frame running in a process of its own, as a cross-site frame
    does when the browser isolates sites, needs a session of its own.
    """
    from playwright.sync_api import Error as PlaywrightError

    own_nodes = _frame_nodes(session)
    main_frame = own_nodes[0].frame_id
    nodes: dict[str, _FrameNode] = {node.frame_id: node for node in own_nodes}
    hosts: dict[str, CdpSender] = {node.frame_id: session for node in own_nodes}
    host_roots: dict[str, str] = {node.frame_id: main_frame for node in own_nodes}
    opened: list[CDPSession] = []
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        try:
            frame_session = page.context.new_cdp_session(frame)
        except PlaywrightError:
            # It runs in its parent's process, so a session already controls it.
            continue
        opened.append(frame_session)
        try:
            frame_nodes = _frame_nodes(frame_session)
        except (PlaywrightError, RenderError):
            continue
        for node in frame_nodes:
            known = nodes.get(node.frame_id)
            parent_id = node.parent_id if node.parent_id is not None or known is None else known.parent_id
            nodes[node.frame_id] = _FrameNode(node.frame_id, parent_id, node.loaded)
            hosts[node.frame_id] = frame_session
            host_roots[node.frame_id] = frame_nodes[0].frame_id
    return _FrameMap(main_frame, nodes, hosts, host_roots, tuple(opened))


# A hidden frame's text is reported whole, up to this many characters.
_FRAME_TEXT_LIMIT: Final[int] = 100_000


@dataclass
class _FramesCheck:
    hidden: list[RenderedText] = field(default_factory=list)
    revealed: list[RenderedText] = field(default_factory=list)
    under_overlay: list[RenderedText] = field(default_factory=list)
    text_elements: int = 0
    unjudged_contrast: int = 0
    unjudged_cover: int = 0
    untimed: int = 0
    flashes_unjudged: int = 0
    checked: int = 0
    # Frames that didn't load, that loupe refused, or that the browser wouldn't run the checks in.
    unreached: int = 0
    over_limit: int = 0
    # Frames whose scroll or centring stopped at a limit.
    cut_short: int = 0
    # Text seen only under something pinned in a frame that wasn't tried at other scroll positions.
    overlay_unchecked: int = 0
    unopened_shadow_roots: int = 0
    shadow_roots_unsearched: bool = False
    listed: bool = True


@dataclass(frozen=True)
class _FrameOwner:
    backend_node_id: int
    tag: str
    # Why a reader can't see the owner's box; empty when they can.
    reasons: tuple[str, ...]


def _frame_owner(parent_session: CdpSender, parent_world: _IsolatedWorld, frame_id: str) -> _FrameOwner:
    """The element in the parent frame that holds frame_id, such as an <iframe>, and whether a reader can see it."""
    owner = _mapping(parent_session.send("DOM.getFrameOwner", {"frameId": frame_id}), "the frame's owner")
    backend_node_id = _int(owner.get("backendNodeId"))
    if backend_node_id is None:
        raise RenderError("the browser didn't say which element holds a frame")
    try:
        record = _mapping(parent_world.call_on_node(backend_node_id, "frameOwnerReasons"), "the frame owner's state")
    finally:
        _quietly(parent_session, "Runtime.releaseObjectGroup", {"objectGroup": _OBJECT_GROUP})
    tag = record.get("tag")
    reasons = record.get("reasons")
    if (
        not isinstance(tag, str)
        or not isinstance(reasons, list)
        or not all(isinstance(reason, str) for reason in reasons)
    ):
        raise RenderError("the frame owner's state had no tag or reasons")
    return _FrameOwner(backend_node_id, tag, tuple(str(reason) for reason in reasons))


def _refused_by_loupe(world: _IsolatedWorld) -> bool:
    """True when the frame shows nothing but the refusal loupe's address check sends."""
    kind = _mapping(world.call("documentKind", len(REFUSED_MESSAGE) + 16), "the frame's document")
    text = kind.get("text")
    return kind.get("contentType") == "text/plain" and isinstance(text, str) and text.strip() == REFUSED_MESSAGE


_IN_FRAME: Final[Mapping[Where, Where]] = {Where.PAGE: Where.FRAME, Where.SHADOW_ROOT: Where.SHADOW_ROOT_IN_FRAME}


def _check_frame(
    page: Page,
    frames: _FrameMap,
    frame_id: str,
    parent_world: _IsolatedWorld,
    inherited: tuple[str, ...] | None,
    settings: RenderSettings,
    deadline: float,
    check: _FramesCheck,
) -> tuple[_IsolatedWorld, tuple[str, ...]] | None:
    """Check one frame, adding what it finds to check.

    inherited holds the reasons a reader can't see an ancestor frame, when
    they can't. Returns the frame's world and why a reader can't see the
    frame (nothing when they can), or None when loupe refused the frame.
    """
    session = frames.hosts[frame_id]
    host_root = frames.host_roots[frame_id]
    world = _IsolatedWorld(session, frame_id)
    world.evaluate(_scanner_source())
    if _refused_by_loupe(world):
        return None
    parent_id = frames.nodes[frame_id].parent_id
    if parent_id is None:
        raise RenderError("a frame below the main one had no parent")
    owner = _frame_owner(frames.hosts[parent_id], parent_world, frame_id)
    hidden_by = inherited if inherited else owner.reasons
    if hidden_by:
        unopened = _adopt_closed_shadow_roots(session, world, host_root)
        record = _mapping(world.call("frameText", _FRAME_TEXT_LIMIT), "the frame's text")
        text = record.get("text")
        elements = _int(record.get("elements"))
        if not isinstance(text, str) or elements is None:
            raise RenderError("the frame's text was not text")
        normalized = normalize_whitespace(text)
        if normalized:
            check.hidden.append(RenderedText(owner.tag, normalized, hidden_by, Where.HIDDEN_FRAME))
        check.text_elements += elements
        check.unopened_shadow_roots += unopened or 0
        check.shadow_roots_unsearched |= unopened is None
        return world, hidden_by

    # The frame's own scroll animations can wait for it to come into view.
    parent_world.call_on_node(owner.backend_node_id, "showFrameOwner")
    _quietly(frames.hosts[parent_id], "Runtime.releaseObjectGroup", {"objectGroup": _OBJECT_GROUP})
    page.wait_for_timeout(settings.scroll_pause_ms)
    remaining_ms = max(0.0, (deadline - time.monotonic()) * 1000)
    limits = _PassLimits(
        settings.max_frame_scroll_steps,
        settings.max_centre_steps,
        min(settings.centre_budget_ms, remaining_ms),
        min(settings.flash_budget_ms, remaining_ms),
    )
    document = _check_document(page, session, world, host_root, settings, limits)
    result = document.result
    check.hidden.extend(
        dataclasses.replace(item, where=_IN_FRAME.get(item.where, item.where)) for item in result.hidden
    )
    check.revealed.extend(
        dataclasses.replace(item, where=_IN_FRAME.get(item.where, item.where)) for item in result.revealed_on_scroll
    )
    check.under_overlay.extend(
        dataclasses.replace(item, where=_IN_FRAME.get(item.where, item.where)) for item in result.under_overlay
    )
    check.overlay_unchecked += document.overlay_unchecked
    check.text_elements += result.text_elements
    check.unjudged_contrast += result.unjudged_contrast
    check.unjudged_cover += result.unjudged_cover
    check.untimed += result.untimed
    check.flashes_unjudged += result.flashes_unjudged
    check.unopened_shadow_roots += document.unopened_shadow_roots or 0
    check.shadow_roots_unsearched |= document.unopened_shadow_roots is None
    if not document.reached_bottom or document.uncentred > 0 or document.unlooked > 0:
        check.cut_short += 1
    return world, ()


def _check_frames(
    page: Page, session: CDPSession, main_world: _IsolatedWorld, settings: RenderSettings
) -> _FramesCheck:
    """Check the text of every frame in page the checks can run in, after the page's own document.

    A frame whose owner, such as an <iframe>, a reader can't see shows none
    of its text, so all of it is reported, as one piece, with the owner's
    reasons. Any other frame is scrolled through and checked like the page.
    """
    from playwright.sync_api import Error as PlaywrightError

    check = _FramesCheck()
    try:
        frames = _map_frames(page, session)
    except (PlaywrightError, RenderError):
        check.listed = False
        return check
    deadline = time.monotonic() + settings.frame_budget_ms / 1000
    try:
        order, unplaced = frames.in_tree_order()
        check.unreached += unplaced
        worlds: dict[str, _IsolatedWorld] = {frames.main_frame: main_world}
        hidden_frames: dict[str, tuple[str, ...]] = {}
        for frame_id in order:
            node = frames.nodes[frame_id]
            # Once a limit is reached it stays reached, and parents come first, so a skipped frame's own frames are skipped too.
            if check.checked >= settings.max_frames or time.monotonic() >= deadline:
                check.over_limit += 1
                continue
            parent_world = None if node.parent_id is None else worlds.get(node.parent_id)
            if parent_world is None or not node.loaded:
                check.unreached += 1
                continue
            inherited = None if node.parent_id is None else hidden_frames.get(node.parent_id)
            try:
                checked = _check_frame(page, frames, frame_id, parent_world, inherited, settings, deadline, check)
            except (PlaywrightError, RenderError):
                # A frame can go away, or navigate, while it's being checked.
                check.unreached += 1
                continue
            if checked is None:
                check.unreached += 1
                continue
            world, hidden_by = checked
            worlds[frame_id] = world
            if hidden_by:
                hidden_frames[frame_id] = hidden_by
            check.checked += 1
    finally:
        for opened in frames.opened:
            _detach_quietly(opened)
    return check


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _frame_notes(check: _FramesCheck, settings: RenderSettings) -> list[str]:
    notes: list[str] = []
    if not check.listed:
        notes.append("the page's frames couldn't be listed, so the text in them wasn't checked")
    if check.unreached:
        them = "it" if check.unreached == 1 else "them"
        notes.append(
            f"{_plural(check.unreached, 'frame')} couldn't be checked, such as one that didn't load or that loupe "
            f"refused, so whether the text in {them} shows wasn't judged"
        )
    if check.over_limit:
        notes.append(
            f"{_plural(check.over_limit, 'frame')} past the limit of {_plural(settings.max_frames, 'frame')} or "
            f"{_seconds(settings.frame_budget_ms)} weren't checked"
        )
    if check.cut_short:
        notes.append(
            f"the check of {_plural(check.cut_short, 'frame')} stopped at a scroll or centring limit, so text there "
            "that shows only further in counts as hidden"
        )
    return notes


def _shadow_root_notes(unopened: int, unsearched: bool) -> list[str]:
    notes: list[str] = []
    if unsearched:
        notes.append("closed shadow roots couldn't be looked for, so text in any of them wasn't checked")
    if unopened:
        them = "it" if unopened == 1 else "them"
        notes.append(
            f"{_plural(unopened, 'closed shadow root')} couldn't be opened, so the text in {them} wasn't checked"
        )
    return notes


def _scan_loaded_page(
    page: Page,
    url: str,
    settings: RenderSettings,
    browser_version: str,
    given: SuppliedPage | None,
    crashed: Sequence[Page] = (),
) -> RenderedPage:
    """Scan page, which has loaded nothing yet. crashed holds the page once its tab has crashed."""
    # One CDP session, opened before navigation so that blocking and the
    # transfer count cover every request, also hosts the isolated world.
    session = page.context.new_cdp_session(page)
    try:
        return _scan_with_session(page, session, url, settings, browser_version, given)
    finally:
        # Detaching from a tab that crashed never returns, and nothing is left attached to it.
        if not crashed:
            _detach_quietly(session)


def _require_checks_run(headers: Iterable[tuple[str, str]]) -> None:
    """Raise RenderError for a page whose headers keep loupe's checks from running, which would only time out."""
    if PageHeaders(headers).runs_no_scripts:
        raise RenderError(
            "the site's Content-Security-Policy is a sandbox that runs no scripts, loupe's own checks included"
        )


def _served_html(page: Page, url: str, settings: RenderSettings) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    """Load url and return the HTML the site served, its address after HTTP redirects and the headers it came with, but
    for any that only repeat the browser's User-Agent, raising PageBlockedError when it turned the browser away."""
    response = page.goto(url, wait_until="domcontentloaded", timeout=settings.navigation_timeout_ms)
    if response is None:
        raise RenderError("the browser got no response")
    if response.status >= 400 or settings.stop_at_challenges:
        blocked = blocked_by_answer(response.status, response.headers)
        if blocked is not None:
            raise PageBlockedError(f"the site turned loupe away ({blocked})")
    if response.status >= 400:
        raise RenderError(f"HTTP {response.status}")
    # The browser reads a document of any size. loupe holds what it reads of one to the limit of its own fetch.
    body = response.body()
    if len(body) > MAX_BODY_BYTES:
        raise RenderError(f"it's larger than {MAX_BODY_BYTES / 1_000_000:g} MB")
    encoding = str(page.evaluate("document.characterSet"))
    try:
        html = decode_loaded_page(body, response.headers.get("content-type", ""), encoding)
    except UnclearEncodingError as problem:
        raise RenderError(str(problem)) from None
    challenge = blocked_by_content(html) if settings.stop_at_challenges else None
    if challenge is not None:
        raise PageBlockedError(f"the site turned loupe away ({challenge})")
    sent = response.request.headers.get("user-agent", "")
    return html, response.url, without_echoes(response.headers.items(), sent)


def _scan_with_session(
    page: Page,
    session: CDPSession,
    url: str,
    settings: RenderSettings,
    browser_version: str,
    given: SuppliedPage | None,
) -> RenderedPage:
    traffic = _PageTraffic(page, settings)
    if given is not None:
        _require_checks_run(given.sent.headers)
    # Registered after the traffic route, so it sees each request first.
    supplied = None if given is None else _SuppliedDocument(page, given)

    notes: list[str] = []
    served_headers: tuple[tuple[str, str], ...] = ()
    if given is None:
        html, served_url, served_headers = _served_html(page, url, settings)
        _require_checks_run(served_headers)
    else:
        # A page that starts another navigation while it loads never fires
        # its load event, even once that navigation is stopped, and Playwright
        # then never reports the page as loaded. So a given page is waited on
        # through its document's own readyState.
        page.goto(url, wait_until="commit", timeout=settings.navigation_timeout_ms)
        if not _wait_for_document(page, ("interactive", "complete"), settings.navigation_timeout_ms):
            raise RenderError(f"the page was still loading after {_seconds(settings.navigation_timeout_ms)}")
        # The markup checks read exactly the HTML given, and it isn't checked
        # for a challenge page, just as a markup-only scan of it isn't.
        html = given.html
        served_url = url
    candidates = static_candidates(html)
    # Watching starts before the page has finished loading, because text a
    # carousel shows and takes away again may be gone by the first check.
    early_world = _early_watching_world(session, candidates)
    if supplied is not None:
        if not _wait_for_document(page, ("complete",), settings.load_timeout_ms):
            notes.append(f"the page hadn't finished loading after {_seconds(settings.load_timeout_ms)}")
    elif not _wait_for(page, "load", settings.load_timeout_ms):
        notes.append(f"the load event hadn't fired after {_seconds(settings.load_timeout_ms)}")
    if not _wait_for(page, "networkidle", settings.network_idle_timeout_ms):
        notes.append(
            f"the network was still busy after {_seconds(settings.network_idle_timeout_ms)}, "
            "so the first check ran with requests open"
        )
    if early_world is not None and early_world.alive():
        world = early_world
    else:
        notes.append(
            "the page replaced its document while it loaded, so the inline-style candidates were "
            "watched only from then on"
        )
        world = _watching_world(session, candidates)

    limits = _PassLimits(
        settings.max_scroll_steps, settings.max_centre_steps, settings.centre_budget_ms, settings.flash_budget_ms
    )
    checked = _check_document(
        page,
        session,
        world,
        world.frame_id,
        settings,
        limits,
        after_first_check=lambda: world.call("matchStatic"),
        judge_by_pixels=True,
    )
    if not checked.settled_at_first_check:
        notes.append("animations were still running when the page was first checked")
    if not checked.reached_bottom:
        notes.append(
            f"stopped after {checked.steps} scroll steps without reaching the bottom, so text further down "
            "was looked at an element at a time, for a limited time"
        )
    if checked.unlooked:
        notes.append(
            f"couldn't bring {_plural(checked.unlooked, 'text element')} into view, so whether something covers "
            f"{'it' if checked.unlooked == 1 else 'them'} wasn't judged"
        )
    if checked.uncentred > 0:
        if checked.centring_ran_out_of_time:
            limit = f"the {_seconds(settings.centre_budget_ms)} budget"
        else:
            limit = f"the limit of {settings.max_centre_steps}"
        notes.append(
            f"centred {checked.centre_checks} still-hidden elements and stopped at {limit} with {checked.uncentred} "
            "left, so any of those revealed only at one scroll position counts as hidden"
        )
    if not checked.settled_at_final_check:
        notes.append("animations were still running at the final check")
    result = checked.result
    comparison = parse_comparison(world.call("compareStatic"), candidates)
    frames = _check_frames(page, session, world, settings)
    notes.extend(_frame_notes(frames, settings))
    notes.extend(
        _shadow_root_notes(
            (checked.unopened_shadow_roots or 0) + frames.unopened_shadow_roots,
            checked.unopened_shadow_roots is None or frames.shadow_roots_unsearched,
        )
    )
    unjudged = result.unjudged_contrast + frames.unjudged_contrast
    if unjudged:
        notes.append(
            f"{_plural(unjudged, 'text element')} {'sits' if unjudged == 1 else 'sit'} on an image, a gradient of "
            "several colours or a box beside what it's in, so whether the text stands out from it wasn't judged"
        )
    overlay_unchecked = checked.overlay_unchecked + frames.overlay_unchecked
    if overlay_unchecked:
        verb, them = ("was", "it") if overlay_unchecked == 1 else ("were", "them")
        notes.append(
            f"{_plural(overlay_unchecked, 'text element')} seen only under an overlay, or covered in a box that "
            f"scrolls, {verb} past the limit of {settings.max_overlay_checks} or {_seconds(settings.overlay_budget_ms)} "
            f"for trying other scroll positions, so whether something always covers {them} wasn't judged"
        )
    cover_unjudged = result.unjudged_cover + frames.unjudged_cover
    if cover_unjudged:
        notes.append(
            f"{_plural(cover_unjudged, 'text element')} {'is' if cover_unjudged == 1 else 'are'} under an image, a "
            "picture, a gradient of several colours or a box loupe couldn't place, so whether the text shows "
            "through wasn't judged"
        )
    untimed = result.untimed + frames.untimed
    if untimed:
        notes.append(
            f"{_plural(untimed, 'text element')} {'was' if untimed == 1 else 'were'} in sight at one check and gone "
            f"soon after, so whether {'it shows' if untimed == 1 else 'they show'} long enough to read wasn't judged"
        )
    flashes_unjudged = result.flashes_unjudged + frames.flashes_unjudged
    if flashes_unjudged:
        notes.append(unjudged_flashes(flashes_unjudged))
    page_text = _page_text(world.call("pageText", PAGE_TEXT_LIMIT))
    listed = None if page_text is None else _mapping(world.call("drawnTexts", PAGE_TEXT_LIMIT), "the page's text nodes")
    drawn_texts = None if listed is None else _drawn_texts(listed)
    # The second is longer than the first by the text in shadow roots.
    if page_text is None or drawn_texts is None:
        notes.append(TEXT_UNMATCHED)
    orders = _judge_orders(page, world, settings.order_budget_ms, drawn_texts or ())
    if orders.unjudged:
        notes.append(unjudged_orders(orders.unjudged))
    drop_downs = [] if listed is None or drawn_texts is None else _drop_downs(listed.get("dropDowns"), drawn_texts)
    choices = _judge_choices(world, orders.drawn, drop_downs, time_limit())
    proven = (
        _prove_visible(page, world, settings.proof_budget_ms)
        if settings.prove_visible and drawn_texts is not None
        else None
    )
    notes.extend(watch_notes(parse_watch_status(world.call("watchStatus")), len(candidates)))

    transfer = traffic.transfer_bytes() if settings.measure_transfer else None
    problem = measurement_problem(
        transfer, result.fetched_images, traffic.blocked, blocking=bool(settings.blocked_resource_types)
    )
    if problem is not None:
        raise RenderError(problem)
    if supplied is not None and supplied.stopped_navigations:
        times = "once" if supplied.stopped_navigations == 1 else f"{supplied.stopped_navigations} times"
        notes.append(
            f"the page tried to load another document {times}, and loupe kept it on the HTML it was given. "
            "The browser may have stopped reading the HTML there, so the markup checks' findings are kept "
            "where the browser didn't report the same text"
        )

    return RenderedPage(
        final_url=page.url,
        served_url=served_url,
        served_headers=served_headers,
        html=html,
        hidden=result.hidden + orders.hidden + tuple(frames.hidden),
        revealed_on_scroll=result.revealed_on_scroll + tuple(frames.revealed),
        under_overlay=result.under_overlay + tuple(frames.under_overlay),
        text_elements=result.text_elements + frames.text_elements,
        scroll_steps=checked.steps,
        reached_bottom=checked.reached_bottom,
        notes=tuple(notes),
        browser_version=browser_version,
        transfer_bytes=transfer,
        blocked_requests=traffic.blocked if settings.blocked_resource_types else None,
        centre_checks=checked.centre_checks,
        static_comparison=comparison,
        viewport=result.viewport,
        stopped_navigations=0 if supplied is None else supplied.stopped_navigations,
        page_text=page_text,
        drawn_texts=None if drawn_texts is None else choices.drawn,
        unseen_choices=choices.unseen,
        seen_choices=choices.seen,
        frames_checked=frames.checked,
        overlay_untried=overlay_unchecked,
        flashes_unjudged=flashes_unjudged,
        pixels_unjudged=checked.pixels_unjudged,
        orders_unjudged=orders.unjudged,
        proven=proven,
    )


def _prove_visible(page: Screenshots, world: ScannerWorld, budget_ms: float) -> ProvenPage:
    """Find which of the words drawnTexts() listed change the page's pixels, and set the page out with no others."""
    _take_looks(page, world, budget_ms, "proofPrepare", "proofCompare")
    record = _mapping(world.call("provenPage"), "the page's proven words")
    html, left_out, untried = record.get("html"), _int(record.get("left_out")), _int(record.get("untried"))
    if not isinstance(html, str) or left_out is None or untried is None:
        raise RenderError("the browser didn't say which of the page's words show")
    return ProvenPage(html, left_out, untried)


def _page_text(value: object) -> str | None:
    record = _mapping(value, "the page's text")
    text = record.get("text")
    if record.get("complete") is not True or not isinstance(text, str):
        return None
    return text


_SEEN: Final[Mapping[str, Seen]] = {"1": Seen.SHOWN, "0": Seen.HIDDEN, "2": Seen.NOT_JUDGED}


def _drawn_texts(record: Mapping[str, object]) -> tuple[DrawnText, ...] | None:
    texts, seen = record.get("texts"), record.get("seen")
    if record.get("complete") is not True or not isinstance(texts, list) or not isinstance(seen, str):
        return None
    if len(texts) != len(seen) or not all(isinstance(text, str) for text in texts) or set(seen) - set(_SEEN):
        raise RenderError("the scan script returned no usable text")
    return tuple(DrawnText(text, _SEEN[state]) for text, state in zip(texts, seen, strict=True))


def _close_quietly(closeable: Closeable) -> None:
    try:
        closeable.close()
    except Exception:
        # Cleanup is best effort: a tab or browser that is already closed or
        # disconnected has nothing left to release, and an error here must
        # not replace the page's own result or error.
        pass


def render_page(
    browser: Browser,
    url: str,
    settings: RenderSettings,
    redact: Callable[[str], str] = EndpointRedactor(None),
    given: SuppliedPage | None = None,
) -> RenderedPage:
    """Load url in a new tab and scan it. With given, the tab gets that HTML as the page at url instead."""
    from playwright.sync_api import Error as PlaywrightError

    _require_http_url(url)
    try:
        # A file the page saves would fill this machine's disk, and nothing reads it.
        page = browser.new_page(
            viewport={"width": settings.viewport_width, "height": settings.viewport_height}, accept_downloads=False
        )
    except PlaywrightError as error:
        raise RenderError(redact(f"Rendering {url} failed: couldn't open a tab: {_first_line(error)}")) from None
    crashed: list[Page] = []

    def on_crash(tab: Page) -> None:
        # A function of its own: Playwright marks each handler, which a builtin such as list.append can't take.
        crashed.append(tab)

    page.on("crash", on_crash)
    try:
        return _scan_loaded_page(page, url, settings, browser.version, given, crashed)
    except PageBlockedError as error:
        raise PageBlockedError(redact(f"Rendering {url} failed: {_first_line(error)}")) from None
    except (PlaywrightError, RenderError) as error:
        if crashed:
            raise RenderError(
                redact(
                    f"Rendering {url} failed: the page's tab crashed, as it does when the page's scripts hold more "
                    f"than the {settings.js_heap_limit_mb:,} MB loupe gives them"
                )
            ) from None
        raise RenderError(redact(f"Rendering {url} failed: {_first_line(error)}")) from None
    finally:
        _close_quietly(page)


class Renderer(Generic[BrowserT]):
    """Renders pages one at a time, each in a browser of its own.

    With a guard, local Chromium sends every request through it, loopback
    included, and each page's notes say how many requests it refused.

    Local Chromium starts with its sandbox. When it can't, as on Linux without
    unprivileged user namespaces or when running as root, it starts without
    one: on_note gets SANDBOX_FAILED_NOTICE once, and each page rendered that
    way gets UNSANDBOXED_NOTE.
    """

    def __init__(
        self,
        launcher: BrowserLauncher[BrowserT],
        endpoint: str | None,
        settings: RenderSettings,
        render_in: Callable[[BrowserT, str, RenderSettings, Callable[[str], str], SuppliedPage | None], RenderedPage],
        guard: PublicOnlyProxy | None = None,
        on_note: Callable[[str], None] = lambda message: None,
        *,
        try_sandbox: bool = True,
    ) -> None:
        if guard is not None and endpoint is not None:
            raise RenderSetupError("only local Chromium can be kept to public addresses")
        self._launcher = launcher
        self._endpoint = endpoint
        self._settings = settings
        self._render_in = render_in
        self._redact = EndpointRedactor(endpoint)
        self._guard = guard
        self._on_note = on_note
        self._try_sandbox = endpoint is None and try_sandbox

    def __repr__(self) -> str:
        return f"Renderer(source={self.source.value!r})"

    @property
    def source(self) -> BrowserSource:
        return BrowserSource.LOCAL if self._endpoint is None else BrowserSource.REMOTE

    def redact(self, text: str) -> str:
        return self._redact(text)

    def render(self, url: str) -> RenderedPage:
        return self._render(url, None)

    def render_html(self, url: str, html: str, sent: Sent = NOTHING_SENT) -> RenderedPage:
        if self._endpoint is not None:
            # Serving a page from here needs request interception, which
            # hasn't been tried against a remote browser.
            raise RenderSetupError("HTML loupe is given renders in local Chromium only")
        return self._render(url, SuppliedPage(html, sent))

    def _render(self, url: str, given: SuppliedPage | None) -> RenderedPage:
        _require_http_url(url)
        # A fresh browser per page keeps one site's state from reaching the
        # next, and doesn't rely on a remote session allowing more than one
        # navigation.
        proxy: ProxySettings | None = None
        refused_before = 0
        if self._guard is not None:
            # Chromium skips its proxy for loopback unless told otherwise.
            proxy = {"server": self._guard.url, "bypass": "<-loopback>"}
            refused_before = self._guard.refused
        browser, notes = self._browser(proxy)
        try:
            rendered = self._render_in(browser, url, self._settings, self._redact, given)
        finally:
            _close_quietly(browser)
        if self._guard is not None and self._guard.refused != refused_before:
            refused = self._guard.refused - refused_before
            notes.append(
                f"refused {refused} request{'' if refused == 1 else 's'} the page made to a private, loopback or "
                "other non-public address"
            )
        return dataclasses.replace(rendered, notes=(*rendered.notes, *notes)) if notes else rendered

    def _browser(self, proxy: ProxySettings | None) -> tuple[BrowserT, list[str]]:
        """A browser for one page, and the notes it leaves on the page."""
        if self._try_sandbox:
            try:
                return acquire_browser(self._launcher, None, self._settings, proxy), []
            except BrowserMissingError:
                raise
            except RenderSetupError:
                pass
        browser = acquire_browser(self._launcher, self._endpoint, self._settings, proxy, sandbox=False)
        if self._endpoint is not None:
            return browser, []
        if self._try_sandbox:
            # One failure is enough to know, so the next page starts without trying.
            self._try_sandbox = False
            self._on_note(SANDBOX_FAILED_NOTICE)
        return browser, [UNSANDBOXED_NOTE]


def _start_playwright() -> Playwright:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise BrowserMissingError(f"Rendered scans need Playwright: {PLAYWRIGHT_INSTALL_HINT}") from None
    try:
        return sync_playwright().start()
    except Exception as error:
        raise RenderSetupError(f"Playwright didn't start: {_first_line(error)}") from None


class LocalChromium(str, Enum):
    """Whether local Chromium starts here, as a render starts it."""

    SANDBOXED = "sandboxed"
    # It starts only without its sandbox, as on Linux without unprivileged user namespaces, or as root.
    UNSANDBOXED = "unsandboxed"
    NO_PLAYWRIGHT = "no-playwright"
    NOT_INSTALLED = "not-installed"
    WONT_START = "won't-start"


def probe_local_chromium() -> tuple[LocalChromium, str | None]:
    """Whether local Chromium starts here, with its sandbox, only without it, or not at all, and loupe's own words
    for what stopped it or its sandbox. It starts Chromium as a render does, opens no page, and closes it again."""
    if importlib.util.find_spec("playwright") is None:
        return LocalChromium.NO_PLAYWRIGHT, f"Rendered scans need Playwright: {PLAYWRIGHT_INSTALL_HINT}"
    try:
        playwright = _start_playwright()
    except RenderSetupError as error:
        return LocalChromium.WONT_START, str(error)
    settings = RenderSettings()
    try:
        try:
            browser = acquire_browser(playwright.chromium, None, settings)
            state, why = LocalChromium.SANDBOXED, None
        except BrowserMissingError as error:
            return LocalChromium.NOT_INSTALLED, str(error)
        except RenderSetupError as error:
            try:
                browser = acquire_browser(playwright.chromium, None, settings, sandbox=False)
            except RenderSetupError as second:
                return LocalChromium.WONT_START, str(second)
            state, why = LocalChromium.UNSANDBOXED, str(error)
        _close_quietly(browser)
        return state, why
    finally:
        try:
            playwright.stop()
        except Exception:
            # Stopping is best effort: the driver may already be gone, and the answer above stands either way.
            pass


# The longest one page's render may take, its scan included. A page's script can keep the browser's main thread busy
# for good, and the browser then answers none of loupe's checks, which no timeout of Playwright's covers. So the
# renderer runs in a process of its own, stopped with its browser once this has passed. RenderSettings' own budgets
# end each step well before it.
RENDER_DEADLINE_SECONDS: Final[float] = 300.0
# The most memory, in MB, a render's processes may hold together: the renderer's own process, its browser and every
# process under them, counted as process_tree_memory counts them, every _MEMORY_CHECK_SECONDS on Linux and macOS,
# where loupe can read it. Read that way on an Apple M5, a blank page's render held 185 MB, and the largest of 92
# public pages saved in December 865 MB at most.
RENDER_MEMORY_LIMIT_MB: Final[int] = 4096
_MEMORY_CHECK_SECONDS: Final[float] = 0.5
# How long the renderer's process may take to start Playwright.
_START_SECONDS: Final[float] = 120.0


@contextmanager
def _renderer_here(
    endpoint: str | None,
    settings: RenderSettings | None,
    *,
    public_only: bool,
    admit: Admit | None,
    on_note: Callable[[str], None],
    use_environment_proxy: bool,
    try_sandbox: bool,
) -> Iterator[Renderer[Browser]]:
    """open_renderer's renderer, in this process."""
    playwright = _start_playwright()
    try:
        with ExitStack() as guards:
            guard = (
                guards.enter_context(PublicOnlyProxy(admit, use_environment_proxy=use_environment_proxy))
                if public_only
                else None
            )
            yield Renderer(
                playwright.chromium,
                endpoint,
                settings or settings_for(endpoint),
                render_page,
                guard,
                on_note,
                try_sandbox=try_sandbox,
            )
    finally:
        playwright.stop()


@dataclass(frozen=True)
class _RendererOptions:
    endpoint: str | None
    settings: RenderSettings | None
    public_only: bool
    admit: Admit | None
    use_environment_proxy: bool
    try_sandbox: bool


def _without_core_dumps() -> None:
    """Keep this process, and the Playwright driver and browser it starts, which take its limits, from dumping core.

    A page that runs its tab out of heap crashes the renderer. Where the system hands crashes to systemd-coredump with
    no size limit, as GitHub's Ubuntu runners do, the crash never reached loupe, so the render waited out its
    deadline, and a core would keep the page's memory on disk. systemd-coredump keeps no core of a process whose
    limit is 0, and the kernel writes no core file for one. Windows has no such limit.
    """
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _serve_renders(connection: Connection, options: _RendererOptions) -> None:
    """The renderer's process: renders each page the parent asks for, sending back any notes, then the page or the
    error. Its standard output goes nowhere, so nothing in it can reach loupe mcp's protocol there, and it dumps no
    core, nor does anything it starts."""
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.close(null)
    _without_core_dumps()

    def fail(error: Exception) -> None:
        try:
            connection.send(("error", error))
        except Exception:
            # An error that can't cross to the parent is sent as its first line.
            connection.send(("error", RenderError(_first_line(error))))

    try:
        with _renderer_here(
            options.endpoint,
            options.settings,
            public_only=options.public_only,
            admit=options.admit,
            on_note=lambda note: connection.send(("note", note)),
            use_environment_proxy=options.use_environment_proxy,
            try_sandbox=options.try_sandbox,
        ) as renderer:
            connection.send(("ready", None))
            while True:
                request: object = connection.recv()
                if not isinstance(request, tuple) or len(request) != 2:
                    return
                url, given = request
                if not isinstance(url, str) or not (given is None or isinstance(given, SuppliedPage)):
                    return
                try:
                    page = renderer.render(url) if given is None else renderer.render_html(url, given.html, given.sent)
                except Exception as error:
                    fail(error)
                else:
                    connection.send(("page", page))
    except (EOFError, OSError):
        # The parent closed its end, or stopped this process's work: there's no one left to answer.
        return
    except Exception as error:
        fail(error)


def _linux_processes() -> dict[int, tuple[int, int]]:
    """Each process's parent and the bytes it holds in memory and in swap, from /proc."""
    processes: dict[int, tuple[int, int]] = {}
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/status", encoding="utf-8", errors="replace") as handle:
                status = handle.read()
        except OSError:
            # It ended while the list was read.
            continue
        processes[int(entry.name)] = parse_proc_status(status)
    return processes


def parse_proc_status(status: str) -> tuple[int, int]:
    """A process's parent and the bytes it holds in memory and in swap, from /proc/PID/status. Swap counts, since
    memory a page pushed out to it is still the page's. A kernel thread holds none."""
    fields: dict[str, list[str]] = {}
    for line in status.splitlines():
        # The kernel escapes a newline in the process's name, so a name can't start a line of its own.
        name, _, value = line.partition(":")
        fields.setdefault(name, value.split())

    def number(name: str) -> int:
        values = fields.get(name, [])
        return int(values[0]) if values and values[0].isdigit() else 0

    return number("PPid"), (number("VmRSS") + number("VmSwap")) * 1024


class _RusageInfo(ctypes.Structure):
    """rusage_info_v0, from macOS's <sys/resource.h>."""

    _fields_ = [
        ("uuid", ctypes.c_uint8 * 16),
        ("user_time", ctypes.c_uint64),
        ("system_time", ctypes.c_uint64),
        ("pkg_idle_wkups", ctypes.c_uint64),
        ("interrupt_wkups", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("wired_size", ctypes.c_uint64),
        ("resident_size", ctypes.c_uint64),
        ("phys_footprint", ctypes.c_uint64),
        ("proc_start_abstime", ctypes.c_uint64),
        ("proc_exit_abstime", ctypes.c_uint64),
    ]


@functools.cache
def _libsystem() -> ctypes.CDLL:
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    library.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(_RusageInfo)]
    library.proc_pid_rusage.restype = ctypes.c_int
    return library


def _footprint(pid: int) -> int | None:
    """pid's physical footprint on macOS, which counts memory the system compressed, as resident memory doesn't, or
    None when it can't be read, as for another user's process."""
    info = _RusageInfo()
    try:
        failed = _libsystem().proc_pid_rusage(pid, 0, ctypes.byref(info))
    except OSError:
        return None
    return None if failed else int(info.phys_footprint)


def _ps_processes() -> dict[int, tuple[int, int]] | None:
    """Each process's parent and resident bytes, from ps, or None when it can't be run."""
    try:
        listing = subprocess.run(
            ["/bin/ps", "-A", "-o", "pid=,ppid=,rss="], capture_output=True, text=True, timeout=10, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    processes: dict[int, tuple[int, int]] = {}
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) == 3 and all(field.isdigit() for field in fields):
            # ps gives resident memory in KiB.
            processes[int(fields[0])] = (int(fields[1]), int(fields[2]) * 1024)
    return processes


def process_tree_memory(root: int) -> int | None:
    """The bytes root and every process under it hold, or None where loupe can't read them.

    On Linux that's each process's resident and swapped memory, from /proc.
    On macOS it's each one's physical footprint, read with proc_pid_rusage,
    which counts memory the system compressed, or its resident memory from ps
    where the footprint can't be read. Windows has neither, so there it's
    None, as it is when ps can't be run.
    """
    if sys.platform.startswith("linux"):
        processes: dict[int, tuple[int, int]] | None = _linux_processes()
    elif sys.platform == "darwin":
        processes = _ps_processes()
    else:
        return None
    if processes is None or root not in processes:
        return None
    children: dict[int, list[int]] = {}
    for pid, (parent, _) in processes.items():
        children.setdefault(parent, []).append(pid)
    total = 0
    pending, seen = [root], set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        footprint = _footprint(pid) if sys.platform == "darwin" else None
        total += processes[pid][1] if footprint is None else footprint
        pending.extend(children.get(pid, ()))
    return total


_STARTING_A_PROCESS: Final[threading.Lock] = threading.Lock()


@contextmanager
def _without_the_callers_script() -> Iterator[None]:
    """Keep a process started inside this from running the script this process runs.

    multiprocessing has a spawned process import the script that started it. A script that calls scan(url,
    render=True) with no `if __name__ == "__main__":` around it would do so again there, which multiprocessing
    refuses, and anything the script did before that call would be done twice. The renderer's process needs nothing
    from the script. multiprocessing finds it from these two names alone.
    """
    script: dict[str, object] = vars(sys.modules["__main__"])
    with _STARTING_A_PROCESS:
        kept: dict[str, object] = {name: script.pop(name) for name in ("__spec__", "__file__") if name in script}
        script["__spec__"] = None
        try:
            yield
        finally:
            del script["__spec__"]
            script.update(kept)


class IsolatedRenderer:
    """Renders pages one at a time, each in a browser of its own, as Renderer does, in a process of its own.

    A render that passes deadline_seconds, or whose processes together hold more than memory_limit_mb where
    process_tree_memory can read it, stops the process, its browser with it, and raises RenderError, and the next
    render starts another process. Notes from the process reach on_note as they come.
    """

    def __init__(
        self,
        options: _RendererOptions,
        on_note: Callable[[str], None],
        deadline_seconds: float,
        memory_limit_mb: int = RENDER_MEMORY_LIMIT_MB,
    ) -> None:
        self._options = options
        self._on_note = on_note
        self._deadline_seconds = deadline_seconds
        self._memory_limit_mb = memory_limit_mb
        self._redact = EndpointRedactor(options.endpoint)
        self._process: SpawnProcess | None = None
        self._connection: Connection | None = None

    def __repr__(self) -> str:
        return f"IsolatedRenderer(source={self.source.value!r})"

    @property
    def source(self) -> BrowserSource:
        return BrowserSource.LOCAL if self._options.endpoint is None else BrowserSource.REMOTE

    def redact(self, text: str) -> str:
        return self._redact(text)

    def render(self, url: str) -> RenderedPage:
        return self._render(url, None)

    def render_html(self, url: str, html: str, sent: Sent = NOTHING_SENT) -> RenderedPage:
        return self._render(url, SuppliedPage(html, sent))

    def start(self) -> None:
        """Start the renderer's process and wait for it to be ready. Raises its RenderSetupError, if it has one."""
        context = multiprocessing.get_context("spawn")
        connection, child = context.Pipe()
        process = context.Process(target=_serve_renders, args=(child, self._options), daemon=True)
        with _without_the_callers_script():
            process.start()
        child.close()
        self._process, self._connection = process, connection
        kind, value = self._receive(connection, _START_SECONDS, "start")
        if kind != "ready":
            self._stop()
            raise value if isinstance(value, BaseException) else RenderError("the renderer's process didn't start")

    def close(self) -> None:
        """Ask the process to stop, and stop it if it doesn't."""
        process, connection = self._process, self._connection
        if process is None or connection is None:
            return
        try:
            connection.send(None)
        except (OSError, ValueError):
            pass
        process.join(timeout=10)
        self._stop()

    def _render(self, url: str, given: SuppliedPage | None) -> RenderedPage:
        if self._connection is None:
            self.start()
        connection = self._connection
        if connection is None:
            raise RenderError("the renderer's process didn't start")
        try:
            connection.send((url, given))
        except (OSError, ValueError):
            self._stop()
            raise RenderError("the renderer's process had stopped") from None
        kind, value = self._receive(connection, self._deadline_seconds, "render")
        if kind == "page" and isinstance(value, RenderedPage):
            return value
        if isinstance(value, BaseException):
            raise value
        self._stop()
        raise RenderError("the renderer's process answered with something other than a page")

    def _receive(self, connection: Connection, seconds: float, what: str) -> tuple[str, object]:
        """The process's next answer that isn't a note, passing each note on. Stops the process and raises
        RenderError when no answer comes within seconds, or when the process stops."""
        deadline = time.monotonic() + seconds
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                self._stop()
                if what == "start":
                    raise RenderError(f"the renderer's process didn't start within {seconds:g} s")
                raise RenderError(f"the page kept the browser busy for more than {seconds:g} s, so loupe stopped it")
            if not connection.poll(min(left, _MEMORY_CHECK_SECONDS)):
                if what == "render":
                    self._check_memory()
                continue
            try:
                message: object = connection.recv()
            except (EOFError, OSError):
                self._stop()
                raise RenderError("the renderer's process stopped before it answered") from None
            except Exception:
                # An answer this process can't rebuild, such as an error whose class takes other arguments.
                self._stop()
                raise RenderError("the renderer's process sent something loupe doesn't read") from None
            if not isinstance(message, tuple) or len(message) != 2 or not isinstance(message[0], str):
                self._stop()
                raise RenderError("the renderer's process sent something loupe doesn't read")
            kind, value = message
            if kind == "note" and isinstance(value, str):
                if value == SANDBOX_FAILED_NOTICE:
                    # A process started after this one doesn't try the sandbox again.
                    self._options = dataclasses.replace(self._options, try_sandbox=False)
                self._on_note(value)
                continue
            return kind, value

    def _check_memory(self) -> None:
        """Stop the process and raise RenderError when it and the processes under it hold more than the limit."""
        process = self._process
        if process is None or process.pid is None:
            return
        held = process_tree_memory(process.pid)
        if held is not None and held > self._memory_limit_mb * 1024 * 1024:
            self._stop()
            raise RenderError(
                f"the page took more than the {self._memory_limit_mb:,} MB of memory loupe gives a render, so loupe "
                "stopped the browser"
            )

    def _stop(self) -> None:
        process, connection = self._process, self._connection
        self._process = self._connection = None
        if process is not None and process.is_alive():
            # Its Playwright driver reads the end of its input as the signal to close its browsers and stop.
            process.kill()
            process.join(timeout=10)
        if connection is not None:
            connection.close()


@contextmanager
def open_renderer(
    endpoint: str | None,
    settings: RenderSettings | None = None,
    *,
    public_only: bool = False,
    admit: Admit | None = None,
    on_note: Callable[[str], None] = lambda message: None,
    use_environment_proxy: bool = False,
    deadline_seconds: float = RENDER_DEADLINE_SECONDS,
    memory_limit_mb: int = RENDER_MEMORY_LIMIT_MB,
) -> Iterator[IsolatedRenderer]:
    """A renderer that connects to endpoint, a CDP websocket URL, or launches local Chromium when it's None.

    With public_only, local Chromium reaches public addresses only, as loupe
    mcp's fetches do: every request it makes goes through a PublicOnlyProxy,
    which checks each one with admit (public addresses, unless given). With
    use_environment_proxy too, a request a proxy in the environment applies
    to goes through it once it passes, as PublicOnlyProxy describes. on_note
    hears when local Chromium has to run without its sandbox. Each render
    runs in a process of the renderer's own, stopped when it takes longer
    than deadline_seconds, or when its processes hold more than
    memory_limit_mb together where loupe can read that, as
    process_tree_memory says. admit must be a function a new process can
    import, so not one of the script being run.
    """
    if public_only and endpoint is not None:
        raise RenderSetupError("only local Chromium can be kept to public addresses")
    # Checked here as well, so a missing Playwright is said at once, without starting a process to find out.
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        raise BrowserMissingError(f"Rendered scans need Playwright: {PLAYWRIGHT_INSTALL_HINT}") from None
    renderer = IsolatedRenderer(
        _RendererOptions(endpoint, settings, public_only, admit, use_environment_proxy, True),
        on_note,
        deadline_seconds,
        memory_limit_mb,
    )
    renderer.start()
    try:
        yield renderer
    finally:
        renderer.close()
