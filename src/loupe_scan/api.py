"""loupe from Python: scan a page and get back the text it hides from people.

    from loupe_scan import scan

    result = scan("https://example.com/")
    print(result.verdict)

docs/python.md has the whole API and an example of checking a page before
handing it to a model.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from types import TracebackType
from typing import Literal

from loupe_scan.backend import Backend
from loupe_scan.report import (
    DEFAULT_QUOTE_CHARACTERS,
    CheckedFinding,
    FailOn,
    FailureKind,
    PageReport,
    findings_counted,
    page_to_dict,
    verdict,
)
from loupe_scan.render import open_renderer
from loupe_scan.scan import Kind, ScanMode
from loupe_scan.session import ScanSession, ScanSettings, endpoint_redactor, scan_supplied_html, scrub_strings
from loupe_scan.stylesheets import StylesheetCheck
from loupe_scan.strip import strip_hidden_text
from loupe_scan.urls import redact_urls, url_problem

BackendName = Literal["local", "brightdata"]
FailOnName = Literal["instructions", "hidden", "never"]


class ScanError(RuntimeError):
    """The page couldn't be scanned. kind says why, as error.kind does in the JSON. The message is safe to print."""

    def __init__(self, message: str, *, url: str, kind: FailureKind) -> None:
        super().__init__(message)
        self.url = url
        self.kind = kind


@dataclass(frozen=True)
class HiddenText:
    """One piece of text the page hides from people."""

    # The whole text. Per-request meta values such as nonces are replaced with a placeholder.
    text: str
    # How it was hidden.
    kind: Kind
    # How it was hidden, in more detail, such as "display:none" or "alt".
    detail: str
    # The name of the element that holds it.
    tag: str
    # STATIC when the markup scan found it, RENDERED when the browser did.
    mode: ScanMode
    # The phrases that make it read like an instruction to an AI. Empty when there are none.
    instruction_phrases: tuple[str, ...]
    # Whether the text reaches the markdown. None when it wasn't compared.
    in_markdown: bool | None

    @property
    def is_instruction_like(self) -> bool:
        """True when instruction_phrases isn't empty."""
        return bool(self.instruction_phrases)


def _hidden_text(item: CheckedFinding, redact: Callable[[str], str]) -> HiddenText:
    finding = item.finding
    return HiddenText(
        text=redact(finding.text),
        kind=finding.kind,
        detail=redact(finding.detail),
        tag=finding.tag,
        mode=finding.mode,
        instruction_phrases=finding.instruction_phrases,
        in_markdown=item.in_markdown,
    )


@dataclass(frozen=True)
class ScanResult:
    """What loupe found on one page. scan() and Scanner.scan() make these."""

    # The page's URL, as given.
    url: str
    # Which backend fetched it.
    backend: Backend
    # STATIC for a markup scan, RENDERED when the page was loaded in Chromium.
    mode: ScanMode
    # The plain-English summary the command line prints first. Its wording can change between releases.
    verdict: str
    # Every piece of hidden text the scan found.
    hidden_text: tuple[HiddenText, ...]
    # The markdown's length, or None when no markdown was compared.
    markdown_characters: int | None
    # Why the markdown couldn't be compared. The page itself was still scanned.
    markdown_error: str | None
    # What the markup scan's partial stylesheet check read, or None for a rendered scan.
    stylesheet_check: StylesheetCheck | None
    _report: PageReport = field(repr=False, compare=False)
    _redact: Callable[[str], str] = field(repr=False, compare=False)

    @property
    def instruction_like(self) -> tuple[HiddenText, ...]:
        """The hidden text worded like an instruction to an AI."""
        return tuple(item for item in self.hidden_text if item.is_instruction_like)

    def fails(self, fail_on: FailOn | FailOnName = FailOn.INSTRUCTIONS) -> bool:
        """True when the page has a finding fail_on counts, as loupe --fail-on does for exit code 1."""
        return bool(findings_counted(self._report, FailOn(fail_on)))

    def markdown_without_hidden_text(self) -> str | None:
        """The page's markdown with its hidden text taken out, as loupe mcp's fetch_page gives it in strip mode.

        Every piece of hidden text the scan found goes from the markdown, wherever it reaches it, and so does every
        run of invisible characters. Where the page also shows a hidden text's words, as many copies stay as the
        page shows, so nothing a reader sees goes. None when there's no markdown to give: the scan ran with
        markdown=False, the markdown couldn't be made, some of the hidden text couldn't be taken out of it, or the
        scan stopped part way through judging the page, so its markdown could hold hidden text it didn't find.
        """
        markdown = self._report.markdown
        if markdown is None or self._report.unjudged_reason is not None:
            return None
        stripped = strip_hidden_text(
            markdown,
            self._report.findings,
            marked=self._report.marked_markdown,
            hidden_instruction_runs=self._report.hidden_instruction_runs,
        ).markdown
        return None if stripped is None else self._redact(stripped)

    def to_dict(self, *, quote_characters: int = DEFAULT_QUOTE_CHARACTERS) -> dict[str, object]:
        """The page as one object of loupe --json's array, with text cut to quote_characters (0 keeps it whole)."""
        if quote_characters < 0:
            raise ValueError("quote_characters must be 0 or more")
        document = scrub_strings(
            page_to_dict(self._report, quote_characters), lambda text: redact_urls(self._redact(text))
        )
        if not isinstance(document, dict):
            raise TypeError("a page should turn into a JSON object")
        return document

    def to_json(self, *, quote_characters: int = DEFAULT_QUOTE_CHARACTERS, indent: int | None = 2) -> str:
        """to_dict() as JSON text, in the format docs/json.md describes."""
        return json.dumps(self.to_dict(quote_characters=quote_characters), indent=indent, ensure_ascii=False)


def _result(report: PageReport, redact: Callable[[str], str]) -> ScanResult:
    if report.html_error is not None:
        kind = FailureKind.FETCH if report.failure is None else report.failure
        raise ScanError(redact_urls(redact(report.html_error)), url=report.url, kind=kind)
    return ScanResult(
        url=report.url,
        backend=report.backend,
        mode=report.mode,
        verdict=redact(verdict(report)),
        hidden_text=tuple(_hidden_text(item, redact) for item in report.findings),
        markdown_characters=report.markdown_characters,
        markdown_error=None if report.markdown_error is None else redact(report.markdown_error),
        stylesheet_check=report.stylesheet_check,
        _report=report,
        _redact=redact,
    )


class Scanner:
    """Scans several pages with one browser, and one robots.txt and Crawl-delay per site.

        with Scanner(render=True) as scanner:
            for url in urls:
                result = scanner.scan(url)

    backend is "local", "brightdata", or None to use Bright Data when its
    environment variables are set and this machine otherwise. Pages on
    private, loopback and other non-public addresses, such as this machine or
    its network, are refused unless allow_private is True, and so is anything
    local Chromium would load from one. Raises SetupError when loupe can't
    scan at all: when created for a missing Bright Data token, and on
    entering the with block for a missing browser.
    """

    def __init__(
        self,
        *,
        render: bool = False,
        backend: Backend | BackendName | None = None,
        markdown: bool = True,
        respect_robots: bool = True,
        allow_private: bool = False,
    ) -> None:
        settings = ScanSettings(
            render=render,
            backend=None if backend is None else Backend(backend),
            markdown=markdown,
            respect_robots=respect_robots,
            keep_markdown=True,
            allow_private=allow_private,
        )
        self._session = ScanSession(settings, environment=os.environ)
        self.backend = self._session.backend

    def __repr__(self) -> str:
        return f"Scanner(backend={self.backend.value!r}, render={self._session.settings.render})"

    def __enter__(self) -> Scanner:
        self._session.__enter__()
        return self

    def __exit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._session.__exit__(error_type, error, traceback)

    def scan(self, url: str) -> ScanResult:
        """Scan url. Raises ScanError when the page couldn't be scanned, so a page is never passed on unchecked."""
        return _result(self._session.scan(url), self._session.redact)


def scan(
    url: str,
    *,
    render: bool = False,
    backend: Backend | BackendName | None = None,
    markdown: bool = True,
    respect_robots: bool = True,
    allow_private: bool = False,
) -> ScanResult:
    """Scan one page. For several, use a Scanner, which reads each site's robots.txt once and keeps its Crawl-delay.

    render loads the page in Chromium (it needs the render extra and
    playwright install chromium). markdown compares the hidden text with a
    markdown version of the page. respect_robots obeys robots.txt on the
    local backend; turn it off only for pages you own or may scan.
    allow_private lets loupe fetch a page on a private, loopback or other
    non-public address, such as your own site served on this machine.

    Raises ScanError when the page couldn't be scanned (blocked, kept out by
    robots.txt, or not fetched or loaded) and SetupError when loupe can't
    scan at all.
    """
    with Scanner(
        render=render, backend=backend, markdown=markdown, respect_robots=respect_robots, allow_private=allow_private
    ) as scanner:
        return scanner.scan(url)


def scan_html(
    html: str, url: str, *, render: bool = False, markdown: bool = True, allow_private: bool = False
) -> ScanResult:
    """Scan HTML you already have, as the page at url, without fetching anything.

    Scan the HTML you're about to hand to a model, and a site that serves
    agents something different from what loupe would have fetched can't slip
    past. The markdown compared is made here from the same HTML.

    url must be an http(s) URL. Without render it only names the page, and
    the stylesheet check reads the HTML's <style> blocks but no linked
    stylesheet. With
    render, local Chromium is given the HTML as the page at url, so relative
    links resolve against it, and its stylesheets and scripts load from the
    network; docs/python.md says how that can differ from a live load, and
    anything on a private, loopback or other non-public address is refused
    unless allow_private is True. It needs the render extra and playwright
    install chromium.

    Raises ScanError when the browser couldn't load it, SetupError when
    rendering can't run here, and ValueError for a url that isn't http(s).
    """
    if not isinstance(html, str):
        raise TypeError("html must be a str; decode bytes first, for example with the page's charset")
    _require_web_url(url)
    redact = endpoint_redactor(os.environ)
    if not render:
        return _result(
            scan_supplied_html(html, url, backend=Backend.LOCAL, markdown=markdown, keep_markdown=True), redact
        )
    with open_renderer(None, public_only=not allow_private, use_environment_proxy=True) as renderer:
        report = scan_supplied_html(
            html, url, backend=Backend.LOCAL, markdown=markdown, renderer=renderer, keep_markdown=True
        )
    return _result(report, redact)


def _require_web_url(url: str) -> None:
    problem = url_problem(url)
    if problem is not None:
        raise ValueError(problem)
