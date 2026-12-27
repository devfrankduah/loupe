"""Load and scan pages with one backend, for the command line and the Python API alike.

A ScanSession holds what scanning several pages shares: the backend, the
Bright Data client, the browser when rendering, and the local fetcher, whose
robots.txt cache and Crawl-delay clock are per site for the whole session.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Final, Protocol

from loupe_scan.page_headers import NOTHING_SENT, Sent
from loupe_scan.backend import Backend, choose_backend
from loupe_scan.convert import (
    BRIGHT_DATA_MARKDOWN,
    MarkdownSource,
    html_to_markdown,
    local_markdown_source,
    tree_to_markdown,
)
from loupe_scan.errors import BlockedError, PageFetchError, PageTooLargeError, SetupError
from loupe_scan.fetch import (
    DEFAULT_UNLOCKER_ZONE,
    MAX_BODY_BYTES,
    TOKEN_ENVIRONMENT_VARIABLE,
    BrightDataClient,
    MissingTokenError,
    read_token_from_environment,
)
from loupe_scan.local_fetch import (
    REPOSITORY_URL,
    FetchedHtml,
    LocalFetcher,
    NonPublicAddressError,
    RobotsDisallowedError,
)
from loupe_scan.marks import PageTree, letters_of, marked_letters
from loupe_scan.render import (
    BROWSER_ENDPOINT_VARIABLE,
    ENDPOINT_PLACEHOLDER,
    SUPERSEDED_BY_RENDERING,
    EndpointRedactor,
    PageRenderer,
    RenderedPage,
    RenderError,
    Where,
    TextLeft,
    open_renderer,
    read_browser_endpoint,
    removed_by_scripts,
    rendered_findings,
)
from loupe_scan.report import FailureKind, PageReport, check_findings, overlaid_texts
from loupe_scan.scan import Finding, Kind, ScanMode, header_findings, scan_markup, time_limit
from loupe_scan.sitemap import SitemapPages, sitemap_pages
from loupe_scan.stylesheets import TIMED_OUT_MATCHING, StylesheetSource, unjudged_generated_rules
from loupe_scan.survival import OnPage, PageWords, normalize_words
from loupe_scan.urls import redact_urls, url_problem

# The README section on the Bright Data backend, for sites that turn loupe away.
BRIGHT_DATA_SECTION: Final[str] = "sites-that-block-bots-and-scanning-at-scale"
BLOCKED_HINT: Final[str] = (
    "Sites that block automated visitors can be scanned through the Bright Data backend: "
    f"{REPOSITORY_URL}#{BRIGHT_DATA_SECTION}"
)
PRIVATE_HINT: Final[str] = (
    "To scan a page on this machine or your network, run loupe with --allow-private-addresses, or pass "
    "allow_private=True in Python"
)


@dataclass(frozen=True)
class MarkdownMaker:
    """Gets a page's markdown, from its URL or its HTML, and says where it came from."""

    source: MarkdownSource
    make: Callable[[str, str], str]


def bright_data_markdown(client: BrightDataClient) -> MarkdownMaker:
    return MarkdownMaker(BRIGHT_DATA_MARKDOWN, lambda url, html: client.fetch_markdown(url))


def local_markdown() -> MarkdownMaker:
    return MarkdownMaker(local_markdown_source(), html_to_markdown)


def _markdown_for(
    maker: MarkdownMaker | None, url: str, html: str, page: PageReport, *, keep: bool = False, made: str | None = None
) -> str | None:
    """maker's markdown for html, recorded on page, or made, when maker already made it from this same html."""
    if maker is None:
        return None
    try:
        markdown = maker.make(url, html) if made is None else made
    except PageFetchError as error:
        page.markdown_error = str(error)
        return None
    page.markdown_characters = len(markdown)
    page.markdown_source = maker.source
    if keep:
        page.markdown = markdown
    return markdown


def _mark_hidden(page: PageReport, url: str, tree: PageTree, hidden: Callable[[], Sequence[bool]]) -> None:
    """Keep page's markdown again with its hidden text marked by place, for strip mode, when loupe made that markdown
    from tree's own HTML and kept it. hidden says which of tree's places are, asked only then."""
    if page.markdown is None or page.markdown_source is None or not page.markdown_source.approximation:
        return
    texts = [(item.finding.text, item.finding.is_instruction_like) for item in page.findings]
    if not tree.mark(hidden(), texts):
        return
    try:
        page.marked_markdown = tree_to_markdown(url, tree.soup)
    except PageFetchError as error:
        # The same page converted a moment ago, so this is one built to fail here. Without its marks, some of its
        # hidden text could stay in, so nobody gets its markdown.
        page.markdown, page.markdown_error = None, str(error)
        return
    marked = marked_letters(page.marked_markdown)
    page.findings = [
        replace(item, in_markdown=True)
        if item.in_markdown is False and letters_of(item.finding.text) in marked
        else item
        for item in page.findings
    ]


class HtmlSource(Protocol):
    def fetch_html(self, url: str) -> str: ...


def fetch_with_address(source: HtmlSource, url: str) -> FetchedHtml:
    """url's HTML from source, where it came from, after redirects when the local fetcher followed them, and the
    headers it came with, which only the local fetcher keeps."""
    if isinstance(source, LocalFetcher):
        return source.fetch_page(url)
    return FetchedHtml(source.fetch_html(url), url)


def record_failure(
    page: PageReport, error: PageFetchError | RenderError | PageTooLargeError, *, otherwise: FailureKind
) -> None:
    """Record why page wasn't scanned, pointing to Bright Data when a site blocked the local backend."""
    page.html_error = str(error)
    if isinstance(error, PageTooLargeError):
        page.failure = FailureKind.TOO_LARGE
    elif isinstance(error, BlockedError):
        page.failure = FailureKind.BLOCKED
        if page.backend is Backend.LOCAL:
            page.html_error = f"{error}. {BLOCKED_HINT}"
    elif isinstance(error, RobotsDisallowedError):
        page.failure = FailureKind.ROBOTS
    elif isinstance(error, NonPublicAddressError):
        page.failure = otherwise
        page.html_error = f"{error}. {PRIVATE_HINT}"
    else:
        page.failure = otherwise


def scan_page(
    source: HtmlSource,
    markdown: MarkdownMaker | None,
    url: str,
    *,
    backend: Backend,
    stylesheets: StylesheetSource | None = None,
    keep_markdown: bool = False,
) -> PageReport:
    """Fetch url's HTML from source and scan the markup. Markdown is compared only when a maker is given, and kept on
    the report with keep_markdown.

    The stylesheet check reads linked stylesheets only when stylesheets is given to fetch them.
    """
    page = PageReport(url=url, backend=backend)
    try:
        fetched = fetch_with_address(source, url)
    except PageFetchError as error:
        record_failure(page, error, otherwise=FailureKind.FETCH)
        return page
    html = fetched.html
    page.html_characters = len(html)
    try:
        scanned = scan_markup(html, page_url=fetched.final_url, stylesheets=stylesheets, sent=fetched.sent)
    except PageTooLargeError as error:
        record_failure(page, error, otherwise=FailureKind.TOO_LARGE)
        return page
    page.stylesheet_check = scanned.stylesheets
    page.needs_browser = scanned.needs_browser
    page.generated_unjudged = scanned.stylesheets.generated_unjudged
    page.matching_timed_out = scanned.stylesheets.matching_timed_out
    page.matching_stopped = scanned.stylesheets.matching_stopped
    page.hidden_instruction_runs = scanned.text.hidden_instruction_runs()
    page.findings = check_findings(
        [*scanned.findings, *header_findings(fetched.sent.headers)],
        _markdown_for(markdown, url, html, page, keep=keep_markdown),
        scanned.text.on_page,
    )
    _mark_hidden(page, url, scanned.tree, scanned.tree.hidden_by_markup)
    return page


# Kinds of hidden text that stay in the document a browser draws, so a rendered scan's page text holds them. A choice in
# a drop-down does too.
_IN_DRAWN_DOCUMENT: Final[frozenset[Kind]] = frozenset(
    {
        Kind.RENDERED_HIDDEN,
        Kind.HIDDEN_ATTRIBUTE,
        Kind.INLINE_STYLE,
        Kind.STYLESHEET,
        Kind.ARIA_HIDDEN,
    }
)


def _drawn_copies(
    page_text: str | None, hidden: Sequence[Finding], served: PageWords | None, covered: Sequence[str] = ()
) -> Callable[[str], OnPage | None] | None:
    """How many copies of a text a reader of the rendered page sees: its copies in page_text, less those inside the
    hidden findings there and those inside covered, text an overlay always covers. None when the page's text wasn't
    read in full.

    The order is the served HTML's, as the markup scan judges it, which strip uses only where it agrees with the
    browser's count; None when served isn't given. Text a script took out isn't in page_text, and isn't counted either
    way.
    """
    if page_text is None:
        return None
    drawn = PageWords([(True, normalize_words(page_text).split())])
    inside = PageWords(
        [
            *(
                (False, normalize_words(finding.text).split())
                for finding in hidden
                if finding.kind in _IN_DRAWN_DOCUMENT
                or (finding.kind is Kind.FALLBACK_CONTENT and finding.tag == "select")
            ),
            *((False, normalize_words(text).split()) for text in covered),
        ]
    )

    def on_page(text: str) -> OnPage | None:
        copies, hidden_copies = drawn.places(text), inside.places(text)
        if copies is None or hidden_copies is None:
            return None
        return OnPage(max(0, len(copies) - len(hidden_copies)), None if served is None else served.places(text))

    return on_page


def uncovered_copies(page: PageReport) -> Callable[[str], OnPage | None] | None:
    """How many copies of a text a reader of page's rendered scan sees with every overlay in place, for
    --overlay-action strip: _drawn_copies's count, less the copies an overlay always covers. None when the page wasn't
    rendered, or its text wasn't read in full.

    Only text under an overlay in the page's own document is in the page text read, so only that is taken off.
    """
    rendered = page.rendered
    if rendered is None:
        return None
    covered = [item.text for item in rendered.under_overlay if item.where is Where.PAGE]
    return _drawn_copies(rendered.page_text, [item.finding for item in page.findings], None, covered)


def _check_rendered(
    page: PageReport,
    rendered: RenderedPage,
    markdown: MarkdownMaker | None,
    *,
    address: str | None,
    stylesheets: StylesheetSource | None,
    keep_markdown: bool = False,
    made_markdown: str | None = None,
    sent: Sent = NOTHING_SENT,
) -> PageReport:
    """sent is what the page came with when loupe fetched it before giving it to the browser, and the browser's
    own when it loaded the page itself."""
    page.html_characters = len(rendered.html)
    # First, so a page too large to judge costs no markdown and no other check.
    try:
        served = scan_markup(rendered.html, page_url=address, stylesheets=stylesheets)
    except PageTooLargeError as error:
        record_failure(page, error, otherwise=FailureKind.TOO_LARGE)
        return page
    page.hidden_instruction_runs = served.text.hidden_instruction_runs()
    # What the browser found gets as long to judge as the served HTML had, and a page whose texts take longer, as
    # megabytes built to be slow for the phrase check can, is too large to judge.
    check_time = time_limit()
    # Text the page's scripts took out never shows, but an agent reading
    # markdown made from the served HTML still gets it. Where the browser
    # stopped reading given HTML early, the rest was never on the page to
    # take out, so the check doesn't run.
    try:
        browser_findings = rendered_findings(rendered, check_time)
        removed: list[Finding] = []
        left = None if rendered.drawn_texts is None else TextLeft(rendered.drawn_texts)
        if left is not None and not rendered.stopped_navigations:
            removed = removed_by_scripts(rendered.html, left, check_time)
        overlaid = overlaid_texts(rendered, check_time)
    except PageTooLargeError as error:
        record_failure(page, error, otherwise=FailureKind.TOO_LARGE)
        return page
    # A rendered scan has no stylesheet check of its own to count them in, or to say it ran out of time, so its notes
    # say so.
    unjudged = served.stylesheets.generated_unjudged
    page.generated_unjudged = unjudged
    page.matching_timed_out = served.stylesheets.matching_timed_out
    page.matching_stopped = served.stylesheets.matching_stopped
    page.text_unmatched = rendered.page_text is None or rendered.drawn_texts is None
    notes = (
        *((unjudged_generated_rules(unjudged),) if unjudged else ()),
        *((f"the stylesheet check of the served HTML {TIMED_OUT_MATCHING}",) if page.matching_timed_out else ()),
    )
    page.rendered = replace(rendered, notes=(*rendered.notes, *notes)) if notes else rendered
    page.keep_overlaid(overlaid)
    markdown_text = _markdown_for(markdown, page.url, rendered.html, page, keep=keep_markdown, made=made_markdown)
    # When a given page tried to navigate, the browser may not have read all
    # of its HTML, so the markup checks' guesses stay, except where the
    # browser reported the same text itself.
    judged = {finding.text for finding in browser_findings} if rendered.stopped_navigations else None
    markup_findings = [
        finding
        for finding in served.findings
        if finding.kind not in SUPERSEDED_BY_RENDERING or (judged is not None and finding.text not in judged)
    ]
    # The browser says which of a drop-down's choices shows once the scripts ran. The markup's word stands for one that
    # isn't on the page as the browser has it.
    choices = {*rendered.seen_choices, *(item.text for item in rendered.unseen_choices)}
    markup_findings = [
        finding
        for finding in markup_findings
        if not (finding.kind is Kind.FALLBACK_CONTENT and finding.tag == "select" and finding.text in choices)
    ]
    markup_findings.extend(header_findings(sent.headers or rendered.served_headers))
    # A template a script copied into the page shows through the copy, which the browser judged above.
    if left is not None:
        markup_findings = [
            finding for finding in markup_findings if finding.kind is not Kind.TEMPLATE or not left.has_copy(finding)
        ]
    on_page = _drawn_copies(rendered.page_text, markup_findings + browser_findings, served.text)
    checked = check_findings(markup_findings + browser_findings + removed, markdown_text, on_page)
    removed_ids = {id(finding) for finding in removed}
    page.findings = [item for item in checked if id(item.finding) not in removed_ids or item.in_markdown is True]
    drawn = rendered.drawn_texts
    if drawn is not None:
        _mark_hidden(
            page,
            page.url,
            served.tree,
            lambda: served.tree.hidden_in_browser(drawn, read_to_the_end=not rendered.stopped_navigations),
        )
    return page


def scan_rendered_page(
    renderer: PageRenderer,
    markdown: MarkdownMaker | None,
    url: str,
    *,
    backend: Backend,
    fetcher: LocalFetcher | None = None,
    keep_markdown: bool = False,
) -> PageReport:
    """Render url, then check what never showed. Markdown is compared only when a maker is given, and kept on the
    report with keep_markdown.

    The local backend's markdown is made from the HTML the site served, the same HTML the markup checks read.

    A local fetcher, when given, checks robots.txt and waits out any Crawl-delay before the browser loads url.
    """
    page = PageReport(url=url, backend=backend, mode=ScanMode.RENDERED, browser=renderer.source)
    try:
        if fetcher is not None:
            fetcher.admit(url)
        rendered = renderer.render(url)
    except (PageFetchError, RenderError, PageTooLargeError) as error:
        record_failure(page, error, otherwise=FailureKind.RENDER)
        return page
    return _check_rendered(
        page, rendered, markdown, address=rendered.served_url, stylesheets=fetcher, keep_markdown=keep_markdown
    )


def scan_html_once(
    html: str,
    url: str,
    *,
    backend: Backend,
    markdown: bool,
    renderer: PageRenderer | None = None,
    supplied: bool,
    keep_markdown: bool = False,
    stylesheets: StylesheetSource | None = None,
    address: str | None = None,
    made_markdown: str | None = None,
    sent: Sent = NOTHING_SENT,
) -> PageReport:
    """Scan html as the page at url without fetching url, whoever fetched the HTML.

    The markdown is always made here from that same HTML, so what's compared
    is what was scanned, and keep_markdown keeps it on the report. address is
    where the HTML came from after any redirects, url when not given, and
    the page's relative links resolve against it. With a renderer, the
    browser is given the HTML as the page at address and loads its
    stylesheets and scripts from the network. In either mode, the stylesheet
    check reads linked stylesheets only when stylesheets is given to fetch
    them, from address's host. The report names url either way. backend
    records where the HTML came from, and supplied whether the caller gave
    it to loupe.

    made_markdown is markdown already made from this html, as a markup scan
    of it makes, which a rendered scan uses rather than convert the page
    again: the browser is given html, and its result's html is that same
    string. sent is what html came with, when known: its HTTP headers, for
    the header check and for the browser, which is given those that change
    what it shows, and its encoding.
    """
    maker = local_markdown() if markdown else None
    page_url = url if address is None else address
    if renderer is None:
        page = PageReport(url=url, backend=backend, supplied_html=supplied)
        page.html_characters = len(html)
        try:
            scanned = scan_markup(html, page_url=page_url, stylesheets=stylesheets, sent=sent)
        except PageTooLargeError as error:
            record_failure(page, error, otherwise=FailureKind.TOO_LARGE)
            return page
        page.stylesheet_check = scanned.stylesheets
        page.needs_browser = scanned.needs_browser
        page.generated_unjudged = scanned.stylesheets.generated_unjudged
        page.matching_timed_out = scanned.stylesheets.matching_timed_out
        page.matching_stopped = scanned.stylesheets.matching_stopped
        page.hidden_instruction_runs = scanned.text.hidden_instruction_runs()
        page.findings = check_findings(
            [*scanned.findings, *header_findings(sent.headers)],
            _markdown_for(maker, url, html, page, keep=keep_markdown),
            scanned.text.on_page,
        )
        _mark_hidden(page, url, scanned.tree, scanned.tree.hidden_by_markup)
        return page
    page = PageReport(url=url, backend=backend, mode=ScanMode.RENDERED, browser=renderer.source, supplied_html=supplied)
    try:
        rendered = renderer.render_html(page_url, html, sent)
    except (RenderError, PageTooLargeError) as error:
        record_failure(page, error, otherwise=FailureKind.RENDER)
        return page
    return _check_rendered(
        page,
        rendered,
        maker,
        address=page_url,
        stylesheets=stylesheets,
        keep_markdown=keep_markdown,
        made_markdown=made_markdown,
        sent=sent,
    )


def scan_supplied_html(
    html: str,
    url: str,
    *,
    backend: Backend,
    markdown: bool,
    renderer: PageRenderer | None = None,
    keep_markdown: bool = False,
) -> PageReport:
    """Scan HTML the caller already has, as the page at url, without fetching url. See scan_html_once."""
    return scan_html_once(
        html, url, backend=backend, markdown=markdown, renderer=renderer, supplied=True, keep_markdown=keep_markdown
    )


def scrub_strings(value: object, scrub: Callable[[str], str]) -> object:
    """value with scrub applied to every string in it, keys included."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {scrub(str(key)): scrub_strings(item, scrub) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_strings(item, scrub) for item in value]
    return value


def endpoint_redactor(environment: Mapping[str, str]) -> Callable[[str], str]:
    """Hides any part of the Browser API endpoint, if one is set, whichever backend runs."""
    value = environment.get(BROWSER_ENDPOINT_VARIABLE, "").strip()
    try:
        return EndpointRedactor(value or None)
    except ValueError:
        # A value too malformed to split into parts can still be hidden whole.
        return lambda text: text.replace(value, ENDPOINT_PLACEHOLDER)


def output_redactor(environment: Mapping[str, str]) -> Callable[[str], str]:
    """What every report, error and note loupe prints or saves passes through: endpoint_redactor's, then the secrets
    in any URL replaced, as redact_urls does. A page's own text handed to an agent gets endpoint_redactor's alone, so
    its links still work."""
    endpoint = endpoint_redactor(environment)
    return lambda text: redact_urls(endpoint(text))


def bright_data_client(
    environment: Mapping[str, str], zone: str, *, max_body_bytes: int = MAX_BODY_BYTES
) -> BrightDataClient:
    try:
        return BrightDataClient(
            read_token_from_environment(environment), unlocker_zone=zone, max_body_bytes=max_body_bytes
        )
    except MissingTokenError:
        raise SetupError(
            f"the brightdata backend needs {TOKEN_ENVIRONMENT_VARIABLE} set to a Bright Data API token; "
            "set it, or use the local backend (--backend local)"
        ) from None
    except ValueError as error:
        raise SetupError(str(error)) from None


@dataclass(frozen=True)
class ScanSettings:
    render: bool = False
    # None picks the backend from the environment, as choose_backend does.
    backend: Backend | None = None
    markdown: bool = True
    # Only the local backend reads robots.txt.
    respect_robots: bool = True
    zone: str = DEFAULT_UNLOCKER_ZONE
    # Keep each page's markdown on its report, as the Python API does for markdown_without_hidden_text. The command
    # line leaves it, since a run of many pages would hold every one.
    keep_markdown: bool = False
    # Let the local backend, and local Chromium, reach private, loopback and other non-public addresses, as loupe
    # mcp --allow-private-addresses does. Off, a page can't send loupe to this machine or its network.
    allow_private: bool = False


def _ignore(message: str) -> None:
    return None


class ScanSession:
    """Scans pages one at a time with one backend.

    Use it in a with block: when rendering, the browser starts on entry and
    closes on exit. Raises SetupError when it can't scan at all, on creation
    for a missing token and on entry for a missing browser.
    """

    def __init__(
        self,
        settings: ScanSettings,
        *,
        environment: Mapping[str, str],
        on_note: Callable[[str], None] = _ignore,
    ) -> None:
        self.settings = settings
        self.backend = choose_backend(settings.backend, environment)
        self.redact = endpoint_redactor(environment)
        self._environment = environment
        # A rendered scan loads pages itself, so it needs Bright Data only for markdown.
        client: BrightDataClient | None = None
        if self.backend is Backend.BRIGHTDATA and (settings.markdown or not settings.render):
            client = bright_data_client(environment, settings.zone)
        self._client = client
        self._markdown: MarkdownMaker | None = None
        if settings.markdown:
            self._markdown = local_markdown() if client is None else bright_data_markdown(client)
        self._fetcher: LocalFetcher | None = None
        # Reads a sitemap on the Bright Data backend, which loads pages without _fetcher.
        self._sitemap_fetcher: LocalFetcher | None = None
        if self.backend is Backend.LOCAL:
            self._fetcher = LocalFetcher(
                respect_robots=settings.respect_robots,
                on_wait=on_note,
                public_only=not settings.allow_private,
                use_environment_proxy=True,
            )
        self._on_note = on_note
        self._resources = ExitStack()
        self._renderer: PageRenderer | None = None

    def __repr__(self) -> str:
        return f"ScanSession(backend={self.backend.value}, render={self.settings.render})"

    def __enter__(self) -> ScanSession:
        if self.settings.render:
            endpoint = read_browser_endpoint(self._environment) if self.backend is Backend.BRIGHTDATA else None
            # A remote browser is on someone else's network, so only local Chromium is kept to public addresses.
            public_only = endpoint is None and not self.settings.allow_private
            self._renderer = self._resources.enter_context(
                open_renderer(endpoint, public_only=public_only, on_note=self._on_note, use_environment_proxy=True)
            )
        return self

    def __exit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._renderer = None
        self._resources.close()

    def sitemap_pages(self, url: str, limit: int) -> SitemapPages:
        """The pages the sitemap at url lists on its own host, up to limit.

        The sitemap is fetched from this machine whatever the backend, with the local backend's rules: robots.txt and
        its Crawl-delay unless respect_robots is off, and public addresses only unless allow_private is on. On the
        local backend it's the same fetcher the pages use, so the Crawl-delay holds between the sitemap and the first
        page. Raises PageFetchError or SitemapError.
        """
        fetcher = self._fetcher
        if fetcher is None:
            # Its own, since a fetcher in _fetcher would make the pages come from this machine too.
            if self._sitemap_fetcher is None:
                self._sitemap_fetcher = LocalFetcher(
                    respect_robots=self.settings.respect_robots,
                    on_wait=self._on_note,
                    public_only=not self.settings.allow_private,
                    use_environment_proxy=True,
                )
            fetcher = self._sitemap_fetcher
        return sitemap_pages(fetcher.fetch_sitemap, url, limit)

    def scan(self, url: str) -> PageReport:
        """Scan url. A page that can't be scanned comes back with html_error and failure set, as does a URL that
        isn't one loupe can fetch, before any request."""
        problem = url_problem(url)
        if problem is not None:
            mode = ScanMode.RENDERED if self.settings.render else ScanMode.STATIC
            return PageReport(url=url, backend=self.backend, mode=mode, html_error=problem, failure=FailureKind.FETCH)
        if self.settings.render:
            if self._renderer is None:
                raise RuntimeError("a rendering session scans pages only inside its with block")
            return scan_rendered_page(
                self._renderer,
                self._markdown,
                url,
                backend=self.backend,
                fetcher=self._fetcher,
                keep_markdown=self.settings.keep_markdown,
            )
        source: HtmlSource | None = self._fetcher if self._fetcher is not None else self._client
        if source is None:
            raise RuntimeError("a session needs a local fetcher or a Bright Data client")
        return scan_page(
            source,
            self._markdown,
            url,
            backend=self.backend,
            stylesheets=self._fetcher,
            keep_markdown=self.settings.keep_markdown,
        )
