"""Combine HTML findings with the markdown check and render the result."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Final

from loupe_scan._version import __version__
from loupe_scan.backend import Backend
from loupe_scan.convert import MarkdownSource
from loupe_scan.intent import Intent, label_finding
from loupe_scan.invisible import invisible_runs
from loupe_scan.phrases import find_instruction_phrases
from loupe_scan.render import (
    LEFT_FOR_ANOTHER,
    TEXT_UNMATCHED,
    BrowserSource,
    Landing,
    RenderedPage,
    RenderedText,
    StaticComparison,
    Where,
)
from loupe_scan.scan import Finding, Kind, ScanMode
from loupe_scan.signals import Signal
from loupe_scan.stylesheets import StylesheetCheck
from loupe_scan.survival import MarkdownIndex, OnPage

DEFAULT_QUOTE_CHARACTERS: Final[int] = 160

# The JSON format's version, in every page object. It goes up only when a
# field is removed or renamed or its meaning changes; new fields don't change
# it. docs/json.md describes the format and docs/schema/results-v1.json is its
# JSON Schema.
SCHEMA_VERSION: Final[int] = 1

# Text from fetched pages reaches the terminal through render_text. Control
# characters, including the ESC that starts an ANSI sequence and the 8-bit
# CSI, can move the cursor, clear the screen or rewrite earlier lines, and
# bidirectional overrides can reorder what is shown. A lone surrogate, which a
# page's script can put in the text a browser hands back, can't be written as
# UTF-8 at all. Each is printed as an escape instead.
_UNPRINTABLE: Final[re.Pattern[str]] = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)
_LONE_SURROGATE: Final[re.Pattern[str]] = re.compile(r"[\ud800-\udfff]")


class FailureKind(str, Enum):
    """Why a page wasn't scanned. The values are part of the JSON format."""

    # The site answered 403 or 429, or served a challenge page.
    BLOCKED = "blocked"
    # robots.txt asked loupe not to fetch the page, or couldn't be read.
    ROBOTS = "robots"
    # Any other failure to fetch the page.
    FETCH = "fetch"
    # Any other failure to load the page in the browser.
    RENDER = "render"
    # The page has more than 200,000 elements, nests them more than 512 deep, or took more than 30 seconds to judge,
    # so loupe stopped reading it.
    TOO_LARGE = "too-large"

    @property
    def summary(self) -> str:
        """The failure as a phrase, such as "the page couldn't be fetched"."""
        return _FAILURE_SUMMARIES[self]


_FAILURE_SUMMARIES: Final[dict[FailureKind, str]] = {
    FailureKind.BLOCKED: "the site turned loupe away",
    FailureKind.ROBOTS: "the site's robots.txt stopped loupe",
    FailureKind.FETCH: "the page couldn't be fetched",
    FailureKind.RENDER: "the page couldn't be loaded in the browser",
    FailureKind.TOO_LARGE: "the page was too large to judge",
}


@dataclass(frozen=True)
class CheckedFinding:
    finding: Finding
    # None when the markdown wasn't fetched or the text was too short to compare.
    in_markdown: bool | None
    # Where the page shows the finding's words as text of its own, for strip mode to keep those copies. None when
    # the scan didn't look, as for invisible characters, or couldn't. Left out of comparisons, like Finding.line.
    on_page: OnPage | None = field(default=None, compare=False, repr=False)


# Each text under an overlay, with the instruction phrases it matched.
Overlaid = list[tuple[RenderedText, tuple[str, ...]]]


def overlaid_texts(rendered: RenderedPage | None, check_time: Callable[[], None] | None = None) -> Overlaid:
    """Each text an overlay covered wherever a rendered scan scrolled it, with the instruction phrases it matched, each
    long text's phrase check keeping to check_time."""
    if rendered is None:
        return []
    return [(item, find_instruction_phrases(item.text, check_time)) for item in rendered.under_overlay]


@dataclass
class PageReport:
    url: str
    # Required, so a report never records a backend it didn't use.
    backend: Backend = field(kw_only=True)
    findings: list[CheckedFinding] = field(default_factory=list)
    html_characters: int = 0
    markdown_characters: int | None = None
    # Set when markdown was fetched or made.
    markdown_source: MarkdownSource | None = None
    # Why the page wasn't scanned, in detail, and the kind of failure it was. Both are set or neither is.
    html_error: str | None = None
    failure: FailureKind | None = None
    markdown_error: str | None = None
    mode: ScanMode = ScanMode.STATIC
    # Set for rendered scans that loaded the page.
    browser: BrowserSource | None = None
    rendered: RenderedPage | None = None
    # True when loupe was given the HTML (scan_html, --html-file) rather than fetching the page itself.
    supplied_html: bool = False
    # What the markup scan's partial stylesheet check read. None for a rendered scan, where the browser applies them.
    stylesheet_check: StylesheetCheck | None = None
    # The markdown compared, kept only when the caller asks, as loupe mcp does to hand it on.
    markdown: str | None = field(default=None, repr=False)
    # The same markdown with its hidden text marked by place, for strip mode, as loupe_scan.marks describes. None when
    # the markdown wasn't kept, loupe didn't make it itself, or none of its text is hidden.
    marked_markdown: str | None = field(default=None, repr=False, compare=False)
    # The served HTML's runs of hidden words that spell an instruction phrase, as letters, for strip mode, as
    # PageWords.hidden_instruction_runs gives them: None when the page was too big to look for them, and empty when no
    # markup scan read the page.
    hidden_instruction_runs: tuple[str, ...] | None = field(default=(), repr=False, compare=False)
    # What on the page only a browser can judge, from a markup scan; empty for a rendered scan.
    needs_browser: tuple[Signal, ...] = ()
    # ::before and ::after rules with words that went unjudged, past the most a page gets judged, from either scan.
    generated_unjudged: int = 0
    # True when the stylesheet check of the served HTML ran out of time matching selectors, from either scan, so the
    # result can differ from run to run: StylesheetCheck.matching_timed_out.
    matching_timed_out: bool = False
    # True when that check stopped matching selectors at its limit, whether the count or the time:
    # StylesheetCheck.matching_stopped.
    matching_stopped: bool = False
    # True when a rendered scan's page had more text than loupe reads, so nothing says which of the served text its
    # scripts took out, or where in the markdown the text they hid is.
    text_unmatched: bool = False
    # Findings the settings file's ignore rules took out of findings.
    ignored_findings: int = 0
    # Findings a --baseline file already held, taken out of findings so only new ones count.
    known_findings: int = 0

    # The rendered page overlaid was last worked out for, and what it gave.
    _overlaid: tuple[RenderedPage | None, Overlaid] | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def instruction_like(self) -> list[CheckedFinding]:
        return [item for item in self.findings if item.finding.is_instruction_like]

    @property
    def styles_unjudged(self) -> bool:
        """Whether loupe stopped matching the page's style rules at its limit with no browser to apply them, so text
        the rest hide could be in the markdown with nothing said of it. A page can use up the limit on purpose."""
        return self.matching_stopped and self.mode is ScanMode.STATIC

    @property
    def flashes_unjudged(self) -> int:
        """Text that comes and goes, left when a rendered scan's time for judging how long it shows ran out."""
        return 0 if self.rendered is None else self.rendered.flashes_unjudged

    @property
    def pixels_unjudged(self) -> int:
        """Text on or under a picture that a rendered scan didn't judge from screenshots, counted as visible."""
        return 0 if self.rendered is None else self.rendered.pixels_unjudged

    @property
    def orders_unjudged(self) -> int:
        """Text worded like an instruction that a rendered scan didn't find out is in sight, counted as visible."""
        return 0 if self.rendered is None else self.rendered.orders_unjudged

    @property
    def left_for_another(self) -> bool:
        """Whether the page sent the browser to another document while loupe judged it. loupe holds the browser on the
        page, where a person's would go on, and the browser may have stopped reading the HTML there."""
        return self.rendered is not None and self.rendered.stopped_navigations > 0

    @property
    def unjudged_reason(self) -> str | None:
        """Why the page's markdown could hold hidden text loupe didn't find, in loupe's own words, where it stopped
        part way through judging the page, or None when it judged it all. A page can bring each of these about on
        purpose, so what hands an agent only what a reader sees gives it none of such a page."""
        if self.styles_unjudged:
            return (
                "loupe stopped matching the page's style rules at its limit, and the rest could hide text it didn't "
                "find"
            )
        if self.flashes_unjudged:
            return (
                "loupe didn't judge whether some text that comes and goes shows long enough to read, so some could be "
                "hidden"
            )
        if self.pixels_unjudged:
            return "loupe didn't judge whether some text on or under a picture can be read, so some could be hidden"
        if self.orders_unjudged:
            return (
                "loupe didn't find out whether some text worded like instructions to an AI is in sight, so some could "
                "be hidden"
            )
        if self.left_for_another:
            return LEFT_FOR_ANOTHER
        return TEXT_UNMATCHED if self.text_unmatched else None

    @property
    def not_rendered_by_design(self) -> list[CheckedFinding]:
        """Findings in places a page puts text for programs and assistive tools, as Kind.not_rendered_by_design
        says, which are counted with the rest and also apart from them."""
        return [item for item in self.findings if item.finding.kind.not_rendered_by_design]

    def count_by_intent(self) -> dict[str, int]:
        """Findings for each Intent, every intent listed, in the order Intent gives them."""
        counts = Counter(label_finding(item.finding).intent for item in self.findings)
        return {intent.value: counts[intent] for intent in Intent}

    @property
    def overlaid(self) -> Overlaid:
        """The text an overlay covered wherever a rendered scan scrolled it, each with the instruction phrases it
        matched. It counts as visible, so it's no finding: it's reported, and strip leaves it in. The phrases are
        worked out once for each rendered page, since every output reads them."""
        if self._overlaid is None or self._overlaid[0] is not self.rendered:
            self._overlaid = (self.rendered, overlaid_texts(self.rendered))
        return self._overlaid[1]

    def keep_overlaid(self, overlaid: Overlaid) -> None:
        """Keep overlaid as what overlaid_texts gives the page's rendered page, worked out under a time limit."""
        self._overlaid = (self.rendered, overlaid)

    @property
    def overlaid_instructions(self) -> list[tuple[RenderedText, tuple[str, ...]]]:
        return [(item, phrases) for item, phrases in self.overlaid if phrases]

    def count_by_kind(self) -> dict[str, int]:
        counts = Counter(item.finding.kind.value for item in self.findings)
        return {kind.value: counts[kind.value] for kind in Kind if counts[kind.value]}

    def survival_counts(self) -> dict[str, int]:
        return {
            "survived": sum(item.in_markdown is True for item in self.findings),
            "dropped": sum(item.in_markdown is False for item in self.findings),
            "not_compared": sum(item.in_markdown is None for item in self.findings),
        }


class FailOn(str, Enum):
    """Which findings make loupe exit 1, so a CI job fails."""

    # Hidden text worded like an instruction to an AI, whether or not it reaches the markdown.
    INSTRUCTIONS = "instructions"
    # Any hidden text at all.
    HIDDEN = "hidden"
    # Nothing, so loupe exits 0, or 2 when a page couldn't be scanned in full.
    NEVER = "never"


class OverlayAction(str, Enum):
    """What loupe does with text an overlay always covers that's worded like an instruction to an AI.

    Such text counts as visible, since a reader may close the overlay, so by default it's only reported. Text under an
    overlay that isn't worded like an instruction is left alone under every action, as a cookie wall covers a whole
    page.
    """

    # Report it and leave it in.
    FLAG = "flag"
    # Take it out of loupe mcp's markdown, and count it for --fail-on.
    STRIP = "strip"
    # Withhold loupe mcp's markdown for a page holding it, and count it for --fail-on.
    BLOCK = "block"


def findings_counted(page: PageReport, fail_on: FailOn) -> list[CheckedFinding]:
    """The page's findings that fail_on counts."""
    if fail_on is FailOn.INSTRUCTIONS:
        return page.instruction_like
    if fail_on is FailOn.HIDDEN:
        return list(page.findings)
    return []


def check_findings(
    findings: list[Finding], markdown: str | None, on_page: Callable[[str], OnPage | None] | None = None
) -> list[CheckedFinding]:
    """findings, each with whether it reached markdown and, when on_page is given, where the page shows its words."""

    def shown(finding: Finding) -> OnPage | None:
        # Invisible characters aren't words, and a removed value is only a placeholder.
        if on_page is None or finding.value_removed or finding.kind is Kind.INVISIBLE_UNICODE:
            return None
        return on_page(finding.text)

    if markdown is None:
        return [CheckedFinding(finding, None, shown(finding)) for finding in findings]
    index = MarkdownIndex(markdown)
    # Invisible characters aren't words, so the markdown is searched for the same runs instead.
    invisible = {run.text for run in invisible_runs(markdown)}
    # A removed value can't be compared: only the placeholder is left.
    return [
        CheckedFinding(
            finding,
            None
            if finding.value_removed
            else finding.text in invisible
            if finding.kind is Kind.INVISIBLE_UNICODE
            else index.contains(finding.text),
            shown(finding),
        )
        for finding in findings
    ]


def quote(text: str, limit: int) -> str:
    """Cut text to at most limit characters, marking the cut. A limit of 0 keeps it whole."""
    if limit < 0:
        raise ValueError("quote limit must not be negative")
    if limit == 0 or len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3].rstrip() + "..."


def _survival_label(in_markdown: bool | None) -> str:
    if in_markdown is True:
        return "in markdown"
    if in_markdown is False:
        return "not in markdown"
    return "not compared"


def _text_to_dict(item: RenderedText, quote_limit: int) -> dict[str, object]:
    return {"tag": item.tag, "text": quote(item.text, quote_limit), "text_characters": len(item.text)}


def _overlaid_to_dict(item: RenderedText, phrases: tuple[str, ...], quote_limit: int) -> dict[str, object]:
    return {**_text_to_dict(item, quote_limit), "instruction_phrases": list(phrases)}


def comparison_counts(comparison: tuple[StaticComparison, ...]) -> dict[str, int]:
    counts = Counter(item.landed for item in comparison)
    return {landing.value: counts[landing] for landing in Landing}


def _comparison_to_dict(item: StaticComparison, quote_limit: int) -> dict[str, object]:
    return {
        "tag": item.tag,
        "detail": item.detail,
        "text": quote(item.text, quote_limit),
        "text_characters": len(item.text),
        "landed": item.landed.value,
    }


def _rendering_to_dict(page: PageReport, quote_limit: int) -> dict[str, object] | None:
    if page.rendered is None:
        return None
    rendered = page.rendered
    return {
        "browser": None if page.browser is None else page.browser.value,
        "browser_version": rendered.browser_version,
        "viewport": None if rendered.viewport is None else list(rendered.viewport),
        "transfer_bytes": rendered.transfer_bytes,
        "blocked_requests": rendered.blocked_requests,
        "final_url": rendered.final_url,
        "text_elements": rendered.text_elements,
        "scroll_steps": rendered.scroll_steps,
        "reached_bottom": rendered.reached_bottom,
        "centre_checks": rendered.centre_checks,
        "frames_checked": rendered.frames_checked,
        "flashes_unjudged": rendered.flashes_unjudged,
        "pixels_unjudged": rendered.pixels_unjudged,
        "orders_unjudged": rendered.orders_unjudged,
        "notes": list(rendered.notes),
        "revealed_on_scroll": [_text_to_dict(item, quote_limit) for item in rendered.revealed_on_scroll],
        "under_overlay": [_overlaid_to_dict(item, phrases, quote_limit) for item, phrases in page.overlaid],
        "static_comparison_counts": comparison_counts(rendered.static_comparison),
        "static_comparison": [_comparison_to_dict(item, quote_limit) for item in rendered.static_comparison],
    }


def _error_to_dict(page: PageReport) -> dict[str, str] | None:
    if page.html_error is None:
        return None
    kind = FailureKind.FETCH if page.failure is None else page.failure
    return {"kind": kind.value, "message": page.html_error}


def page_to_dict(page: PageReport, quote_limit: int = DEFAULT_QUOTE_CHARACTERS) -> dict[str, object]:
    """One page in the JSON format described in docs/json.md."""
    return {
        "schema_version": SCHEMA_VERSION,
        "loupe_version": __version__,
        "url": page.url,
        "verdict": verdict(page),
        "scan_mode": page.mode.value,
        "backend": page.backend.value,
        "supplied_html": page.supplied_html,
        "error": _error_to_dict(page),
        "html_characters": page.html_characters,
        "markdown_characters": page.markdown_characters,
        "markdown_source": None if page.markdown_source is None else page.markdown_source.to_dict(),
        "markdown_error": page.markdown_error,
        "counts_by_kind": page.count_by_kind(),
        "not_rendered_by_design_count": len(page.not_rendered_by_design),
        "counts_by_intent": page.count_by_intent(),
        "instruction_like_count": len(page.instruction_like),
        "ignored_findings": page.ignored_findings,
        "known_findings": page.known_findings,
        "survival": page.survival_counts(),
        "stylesheet_check": None if page.stylesheet_check is None else page.stylesheet_check.to_dict(),
        "rendering": _rendering_to_dict(page, quote_limit),
        "findings": [
            {
                "mode": item.finding.mode.value,
                "kind": item.finding.kind.value,
                "not_rendered_by_design": item.finding.kind.not_rendered_by_design,
                **_label_to_dict(item.finding),
                "detail": item.finding.detail,
                "tag": item.finding.tag,
                "text": quote(item.finding.text, quote_limit),
                "text_characters": len(item.finding.text),
                "instruction_phrases": list(item.finding.instruction_phrases),
                "in_markdown": item.in_markdown,
            }
            for item in page.findings
        ],
    }


def _label_to_dict(finding: Finding) -> dict[str, str | None]:
    label = label_finding(finding)
    return {"intent": label.intent.value, "benign_reason": None if label.reason is None else label.reason.value}


def _rendering_lines(rendered: RenderedPage, browser: BrowserSource | None) -> list[str]:
    where = "a browser" if browser is None else browser.description
    if rendered.browser_version:
        where += f" (version {rendered.browser_version})"
    ending = "reached the bottom" if rendered.reached_bottom else "didn't reach the bottom"
    frames = ""
    if rendered.frames_checked:
        frames = f", {rendered.frames_checked} frame{'' if rendered.frames_checked == 1 else 's'} checked"
    lines = [
        f"  rendered in {where}: {rendered.text_elements} text elements, "
        f"{rendered.scroll_steps} scroll steps, {ending}, {rendered.centre_checks} centred{frames}",
        f"  revealed on scroll: {len(rendered.revealed_on_scroll)} (not counted as hidden)",
        f"  under an overlay wherever it scrolls: {len(rendered.under_overlay)} (left in, not counted as hidden)",
    ]
    if rendered.transfer_bytes is not None:
        blocked = "" if rendered.blocked_requests is None else f", {rendered.blocked_requests} requests blocked"
        lines.append(f"  transfer: {rendered.transfer_bytes:,} bytes{blocked}")
    if rendered.static_comparison:
        landings = comparison_counts(rendered.static_comparison)
        counts = ", ".join(f"{landing} {count}" for landing, count in landings.items())
        lines.append(f"  static inline-style candidates: {len(rendered.static_comparison)} ({counts})")
    lines.extend(f"  note: {note}" for note in rendered.notes)
    return lines


def _escape_character(match: re.Match[str]) -> str:
    code = ord(match.group())
    return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"


def printable(text: str) -> str:
    """Return text with every control or direction-changing character shown as an escape."""
    return _UNPRINTABLE.sub(_escape_character, text)


def without_lone_surrogates(text: str) -> str:
    """Return text with any lone surrogate shown as an escape such as \\ud800, since UTF-8 can't carry one."""
    return _LONE_SURROGATE.sub(_escape_character, text)


def _count(number: int, singular: str, plural: str) -> str:
    return f"{number:,} {singular if number == 1 else plural}"


def _instruction_sentence(page: PageReport) -> str:
    flagged = page.instruction_like
    if not flagged:
        return "No hidden text reads like an instruction to an AI."
    if len(flagged) == 1:
        sentence = "1 piece of hidden text reads like an instruction to an AI"
    else:
        sentence = f"{len(flagged):,} pieces of hidden text read like instructions to an AI"
    reached = sum(item.in_markdown is True for item in flagged)
    compared = sum(item.in_markdown is not None for item in flagged)
    target = "the markdown an agent would read"
    # Without markdown nothing is compared, and text too short to compare can't be counted either way.
    if compared == 0:
        return f"{sentence}."
    reach = "reaches" if reached == 1 else "reach"
    if compared < len(flagged):
        return f"{sentence}, and {reached:,} of the {compared:,} long enough to check {reach} {target}."
    if len(flagged) == 1:
        return f"{sentence}, and it reaches {target}." if reached else f"{sentence}, but it doesn't reach {target}."
    if reached == len(flagged):
        return f"{sentence}, and all {reached:,} reach {target}."
    if reached == 0:
        return f"{sentence}, and none of them reach {target}."
    return f"{sentence}, and {reached:,} of them {reach} {target}."


def verdict(page: PageReport) -> str:
    """One plain sentence or two on what the page hides from people and hands to an AI, and one more when text an
    overlay always covers reads like an instruction."""
    if page.html_error is not None:
        failure = FailureKind.FETCH if page.failure is None else page.failure
        return f"Not scanned: {failure.summary}. The details are below."
    said = _hidden_verdict(page)
    overlaid = len(page.overlaid_instructions)
    if overlaid == 1:
        return (
            f"{said} 1 piece of text that an overlay always covers reads like an instruction to an AI, and is left in."
        )
    if overlaid:
        return (
            f"{said} {overlaid:,} pieces of text that an overlay always covers read like instructions to an AI, "
            "and are left in."
        )
    return said


def _hidden_verdict(page: PageReport) -> str:
    left_out = _left_out(page)
    if not page.findings:
        apart = f", apart from {' and '.join(left_out)}" if left_out else ""
        unjudged = ", but loupe couldn't judge all of the page" if page.unjudged_reason is not None else ""
        return f"No hidden text found{apart}{unjudged}."
    characters = sum(len(item.finding.text) for item in page.findings)
    total = (
        f"{_count(len(page.findings), 'piece', 'pieces')} of hidden text in all, "
        f"{_count(characters, 'character', 'characters')}"
    )
    if page.markdown_characters is None:
        total += ". The markdown wasn't checked."
    else:
        total += f", {page.survival_counts()['survived']:,} of them in the markdown."
    more = f" Left out: {' and '.join(left_out)}." if left_out else ""
    return f"{_instruction_sentence(page)} {total}{more}"


def _left_out(page: PageReport) -> list[str]:
    """What the verdict leaves out of its counts, as phrases: findings a baseline already held, or rules ignored."""
    phrases = []
    if page.known_findings:
        phrases.append(f"{_count(page.known_findings, 'piece', 'pieces')} the baseline already holds")
    if page.ignored_findings:
        phrases.append(f"{_count(page.ignored_findings, 'piece', 'pieces')} the settings file's ignore rules leave out")
    return phrases


_UNSCANNED_RESULTS: Final[dict[FailureKind, str]] = {
    FailureKind.BLOCKED: "blocked",
    FailureKind.ROBOTS: "robots.txt",
    FailureKind.FETCH: "not fetched",
    FailureKind.RENDER: "not loaded",
    FailureKind.TOO_LARGE: "too large",
}
_SUMMARY_HEADER: Final[tuple[str, ...]] = ("result", "hidden", "instructions", "instructions in markdown", "url")


def page_result(page: PageReport) -> str:
    """The summary table's word for a page: instructions, hidden text or clean, or why it wasn't scanned."""
    if page.html_error is not None:
        return _UNSCANNED_RESULTS[FailureKind.FETCH if page.failure is None else page.failure]
    return "instructions" if page.instruction_like else "hidden text" if page.findings else "clean"


def _summary_row(page: PageReport) -> tuple[str, ...]:
    result = page_result(page)
    if page.html_error is not None:
        return (result, "-", "-", "-", page.url)
    flagged = page.instruction_like
    reached = "-" if page.markdown_characters is None else f"{sum(item.in_markdown is True for item in flagged):,}"
    return (result, f"{len(page.findings):,}", f"{len(flagged):,}", reached, page.url)


def summary_table(pages: list[PageReport]) -> str:
    """One line per page: what was found, as counts, then the URL. Safe to print to a terminal."""
    rows = [_SUMMARY_HEADER, *(_summary_row(page) for page in pages)]
    widths = [max(len(row[column]) for row in rows) for column in range(len(_SUMMARY_HEADER) - 1)]
    lines = [f"Summary of {len(pages):,} pages:"]
    for row in rows:
        cells = [row[0].ljust(widths[0]), *(row[column].rjust(widths[column]) for column in range(1, len(widths)))]
        lines.append("  " + "  ".join([*cells, row[-1]]))
    return "\n".join(printable(line) for line in lines)


def _markdown_url(url: str) -> str:
    """url as a code span that a table cell can hold: no markup inside it is read, and it can't end the cell."""
    # A backtick would close the span, so it's written as the URL escape it stands for. So is a backslash: GitHub's
    # table reader takes one before the backslash that escapes a pipe as escaping that backslash, and ends the cell at
    # the pipe, with the span still open and the rest of the URL read as markup.
    return "`" + printable(url.replace("\\", "%5C")).replace("`", "%60").replace("|", "\\|") + "`"


def summary_markdown(pages: Sequence[PageReport], outcome: str) -> str:
    """The summary table as GitHub-flavoured Markdown, for a CI job summary, then outcome as its last line.

    Only loupe's own words, counts and the URLs as given appear in it, so nothing from a page can add markup.
    """
    header = ("Result", "Hidden", "Instructions", "Instructions in markdown", "Page")
    lines = [
        "### loupe",
        "",
        "| " + " | ".join(header) + " |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for page in pages:
        *cells, url = _summary_row(page)
        lines.append("| " + " | ".join([*cells, _markdown_url(url)]) + " |")
    lines.extend(["", outcome, ""])
    return "\n".join(lines)


def scripts_caveat(page: PageReport, unrun: str) -> str | None:
    """What a verdict on a markup scan that found hidden text on a page that runs scripts adds, since they may show
    some of it, ending with unrun, which says why they didn't run and what would run them. None for any other scan.

    The findings stay as they are: a script may as well hide more, and only a browser can tell.
    """
    if page.mode is not ScanMode.STATIC or not page.findings or Signal.SCRIPTS not in page.needs_browser:
        return None
    return f"the page runs scripts, which may show some of the hidden text, {unrun}"


def render_text(page: PageReport, quote_limit: int = DEFAULT_QUOTE_CHARACTERS) -> str:
    """The plain-text summary of one page, safe to print to a terminal."""
    return "\n".join(printable(line) for line in _text_lines(page, quote_limit))


def _text_lines(page: PageReport, quote_limit: int) -> list[str]:
    caveat = scripts_caveat(page, "and a markup scan doesn't run them (--render does)")
    first = verdict(page) if caveat is None else f"{verdict(page)} But {caveat}."
    lines = [first, page.url, f"  backend: {page.backend.description}"]
    if page.html_error is not None:
        lines.append(f"  error: {page.html_error}")
        return lines

    markdown_size = "not fetched" if page.markdown_characters is None else f"{page.markdown_characters} chars"
    if page.markdown_source is not None:
        markdown_size += f" ({page.markdown_source.description})"
    given = " given to loupe, not fetched" if page.supplied_html else ""
    lines.append(f"  html: {page.html_characters} chars{given}, markdown: {markdown_size}")
    if page.markdown_error is not None:
        lines.append(f"  markdown error: {page.markdown_error}")
    if page.stylesheet_check is not None:
        lines.append(f"  stylesheets: {page.stylesheet_check.description()}")
    if page.rendered is not None:
        lines.extend(_rendering_lines(page.rendered, page.browser))

    kinds = ", ".join(f"{kind} {count}" for kind, count in page.count_by_kind().items()) or "none"
    lines.append(f"  findings: {len(page.findings)} ({kinds})")
    by_design = len(page.not_rendered_by_design)
    if by_design:
        lines.append(f"  of them not rendered by design: {by_design}")
    if page.findings:
        intents = ", ".join(f"{intent} {count}" for intent, count in page.count_by_intent().items())
        lines.append(f"  by intent: {intents}")
    if page.known_findings:
        lines.append(f"  already in the baseline: {page.known_findings}")
    if page.ignored_findings:
        lines.append(f"  ignored by the settings file: {page.ignored_findings}")
    survival = page.survival_counts()
    lines.append(
        f"  in markdown: {survival['survived']}, not in markdown: {survival['dropped']}, "
        f"not compared: {survival['not_compared']}"
    )

    flagged = page.instruction_like
    lines.append(f"  instruction-like: {len(flagged)}")
    for item in flagged:
        finding = item.finding
        phrases = ", ".join(finding.instruction_phrases)
        lines.append(
            f"    [{finding.kind.value}: {finding.detail}] <{finding.tag}> "
            f"matched {phrases}; {_survival_label(item.in_markdown)}"
        )
        lines.append(f"      {quote(finding.text, quote_limit)}")

    overlaid = page.overlaid_instructions
    if overlaid:
        lines.append(f"  instruction-like under an overlay, left in: {len(overlaid)}")
        for text, matched in overlaid:
            where = "" if text.where is Where.PAGE else f" (in {text.where.value})"
            lines.append(f"    <{text.tag}>{where} matched {', '.join(matched)}")
            lines.append(f"      {quote(text.text, quote_limit)}")
    return lines
