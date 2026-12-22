"""One scan as a self-contained HTML page, for --html-output: each page's verdict, every finding on it and the text
an overlay covers.

Text from a page, the hidden text above all, may be written to steer an AI, and an AI may read this page. So every
string that came from a page is escaped and shown as plain text, never as markup, with any character that draws
nothing or reorders text written as an escape, and the hidden text sits in boxes marked untrusted. The page runs no
scripts and loads nothing: its Content-Security-Policy allows its own stylesheet, by its hash, and nothing else.
"""

from __future__ import annotations

import base64
import hashlib
import html
import unicodedata
from collections.abc import Callable, Sequence
from typing import Final

from loupe_scan._version import __version__
from loupe_scan.render import RenderedText, Where
from loupe_scan.report import CheckedFinding, PageReport, page_result, printable, quote, scripts_caveat, verdict
from loupe_scan.sarif import INFORMATION_URI, KIND_DESCRIPTIONS
from loupe_scan.scan import Finding, Kind, ScanMode

# Turns a string that may have come from a page into HTML that shows it as plain text.
_Shown = Callable[[str], str]

# Corner brackets around a line: text held apart and quoted, never run.
_HELD_APART: Final[str] = (
    '<svg class="icon" viewBox="0 0 20 20" aria-hidden="true" focusable="false">'
    '<path d="M3 7V3h4M13 3h4v4M17 13v4h-4M7 17H3v-4"/><path d="M7 10h6"/></svg>'
)


def _format_escape(character: str) -> str:
    # Format characters (zero-width ones, Unicode tag characters, bidi marks) draw nothing, so a quote holding them
    # would hide part of itself from a reader while a model reading this page still got it.
    if unicodedata.category(character) != "Cf":
        return character
    code = ord(character)
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


def visible(text: str) -> str:
    """text with every control, direction-changing or format character, and any lone surrogate, written as an escape,
    so all of it shows."""
    return "".join(_format_escape(character) for character in printable(text))


def _plural(number: int, singular: str, plural: str) -> str:
    return f"{number:,} {singular if number == 1 else plural}"


def _scan_mode(page: PageReport) -> str:
    if page.mode is ScanMode.RENDERED:
        said = "Rendered in " + ("a browser" if page.browser is None else page.browser.description)
    else:
        said = "The markup only, without running the page's scripts"
    return said + (", from HTML given to loupe" if page.supplied_html else "")


def _markdown(page: PageReport) -> str:
    if page.markdown_error is not None:
        return f"Couldn't be compared: {page.markdown_error}"
    if page.markdown_characters is None:
        return "Not checked"
    source = "" if page.markdown_source is None else f", {page.markdown_source.description}"
    return f"{_plural(page.markdown_characters, 'character', 'characters')}{source}"


def _facts(rows: Sequence[tuple[str, str]], css_class: str) -> str:
    """A definition list of label and value pairs, each value already HTML."""
    items = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in rows)
    return f'<dl class="{css_class}">{items}</dl>'


def _page_facts(page: PageReport, shown: _Shown) -> str:
    rows = [("Scan", shown(_scan_mode(page)))]
    if not page.supplied_html:
        rows.append(("Loaded with", shown(f"the {page.backend.description} backend")))
    if page.html_error is not None:
        rows.append(("Why it wasn't scanned", shown(page.html_error)))
    else:
        rows.append(("Markdown", shown(_markdown(page))))
    return _facts(rows, "page-facts")


def _element(finding: Finding, shown: _Shown) -> str:
    if finding.kind is Kind.COMMENT:
        return "An HTML comment"
    if finding.kind is Kind.HTTP_HEADER:
        return "An HTTP header"
    return f"<code>{shown(f'<{finding.tag}>')}</code>"


def _location(finding: Finding) -> str:
    if finding.line is not None:
        return f"Line {finding.line:,} of the HTML"
    if finding.mode is ScanMode.RENDERED:
        return "Found in the page as the browser drew it, which has no line numbers"
    return "Not known"


def _reach(item: CheckedFinding, page: PageReport) -> str:
    if item.in_markdown is True:
        return "<strong>Yes</strong>: it's in the markdown an agent would read"
    if item.in_markdown is False:
        return "Not through the markdown, though an agent reading the HTML gets it"
    if page.markdown_characters is None:
        return "Maybe: the markdown wasn't checked"
    return "Maybe: it's too short to compare with the markdown"


def _instruction(phrases: Sequence[str]) -> str:
    if not phrases:
        return "No"
    # loupe's own list of phrases, so nothing here came from the page.
    matched = ", ".join(f"<q>{html.escape(phrase)}</q>" for phrase in phrases)
    return f"<strong>Yes</strong>: it matched {matched}"


def _quoted(text: str, quote_limit: int, shown: _Shown) -> str:
    characters = len(text)
    quoted = quote(text, quote_limit)
    if len(quoted) < characters:
        size = (
            f'the first {len(quoted):,} of {characters:,} characters, cut by <code class="option">--quote-chars</code>'
        )
    else:
        size = _plural(characters, "character", "characters")
    return (
        '<figure class="untrusted">'
        f"<figcaption>{_HELD_APART}<span>Untrusted text from the page, shown as plain text: {size}</span>"
        "</figcaption>"
        f'<pre translate="no">{shown(quoted)}</pre>'
        "</figure>"
    )


def _finding(number: int, item: CheckedFinding, page: PageReport, quote_limit: int, shown: _Shown) -> str:
    finding = item.finding
    short, full = KIND_DESCRIPTIONS[finding.kind]
    rows = [("Technique", html.escape(full))]
    if finding.detail and finding.kind is not Kind.COMMENT:
        rows.append(("Hidden by", f"<code>{shown(finding.detail)}</code>"))
    rows += [
        ("Element", _element(finding, shown)),
        ("Location", _location(finding)),
        ("Reaches the agent", _reach(item, page)),
        ("Worded like an instruction to an AI", _instruction(finding.instruction_phrases)),
    ]
    return (
        '<article class="finding">'
        f"<h3>Finding {number}: {html.escape(short)}</h3>"
        f"{_facts(rows, 'finding-facts')}"
        f"{_quoted(finding.text, quote_limit, shown)}"
        "</article>"
    )


def _overlaid(number: int, item: RenderedText, phrases: tuple[str, ...], quote_limit: int, shown: _Shown) -> str:
    element = f"<code>{shown(f'<{item.tag}>')}</code>"
    if item.where is not Where.PAGE:
        element += f", in {html.escape(item.where.value)}"
    rows = [("Element", element), ("Worded like an instruction to an AI", _instruction(phrases))]
    return (
        '<article class="overlaid">'
        f"<h4>Text {number} under an overlay</h4>"
        f"{_facts(rows, 'finding-facts')}"
        f"{_quoted(item.text, quote_limit, shown)}"
        "</article>"
    )


# Said once for all of a page's text under an overlay. The browser extension's saved report says it too.
OVERLAY_NOTE: Final[str] = (
    "A fixed or sticky element, a dialog or a popover, such as a cookie wall, covers this text wherever the page "
    "scrolls. A reader may close it, so the text isn't counted as hidden and is left in, but an agent reading the page "
    "gets it."
)


def others_summary(others: int, *, after_instructions: bool) -> str:
    """The line a report's closed list of text under an overlay not worded like an instruction opens with. The browser
    extension's popup and saved report say it too."""
    more = "more " if after_instructions else ""
    if others == 1:
        return f"1 {more}piece of text under an overlay, not worded like an instruction"
    return f"{others:,} {more}pieces of text under an overlay, none worded like an instruction"


def _overlay_section(index: int, page: PageReport, quote_limit: int, shown: _Shown) -> str:
    overlaid = page.overlaid
    if not overlaid:
        return ""
    # A cookie wall or a sticky header covers ordinary text on many pages, so only text worded like an instruction is
    # laid out, and the rest waits behind one closed line, where it can't drown the findings above.
    instructions = [(item, phrases) for item, phrases in overlaid if phrases]
    others = [(item, phrases) for item, phrases in overlaid if not phrases]
    articles = [
        _overlaid(number, item, phrases, quote_limit, shown)
        for number, (item, phrases) in enumerate([*instructions, *others], start=1)
    ]
    items = "".join(articles[: len(instructions)])
    if others:
        summary = html.escape(others_summary(len(others), after_instructions=bool(instructions)))
        held = "".join(articles[len(instructions) :])
        items += f'<details class="overlaid-others"><summary>{summary}</summary>{held}</details>'
    return (
        f'<section class="under-overlay" aria-labelledby="page-{index}-overlay">'
        f'<h3 id="page-{index}-overlay">Text under an overlay</h3>'
        f"<p>{html.escape(OVERLAY_NOTE)}</p>"
        f"{items}"
        "</section>"
    )


def _page_section(index: int, page: PageReport, quote_limit: int, shown: _Shown) -> str:
    caveat = scripts_caveat(page, "and a markup scan doesn't run them (--render does)")
    said = verdict(page) if caveat is None else f"{verdict(page)} But {caveat}."
    findings = "".join(
        _finding(number, item, page, quote_limit, shown) for number, item in enumerate(page.findings, start=1)
    )
    return (
        f'<section class="page" aria-labelledby="page-{index}">'
        f'<h2 id="page-{index}"><code>{shown(page.url)}</code></h2>'
        f'<p class="verdict">{shown(said)}</p>'
        f"{_page_facts(page, shown)}"
        f"{findings}"
        f"{_overlay_section(index, page, quote_limit, shown)}"
        "</section>"
    )


def _contents(pages: Sequence[PageReport], shown: _Shown) -> str:
    """Links to each page's section, with the summary table's word for what was found, when there's more than one."""
    if len(pages) < 2:
        return ""
    items = "".join(
        f'<li><a href="#page-{index}"><code>{shown(page.url)}</code></a>: {page_result(page)}</li>'
        for index, page in enumerate(pages, start=1)
    )
    return (
        '<nav class="contents" aria-labelledby="contents-title">'
        f'<h2 id="contents-title">Pages</h2><ol>{items}</ol></nav>'
    )


_STYLE: Final[str] = """
:root {
  color-scheme: light dark;
  --paper: #f6f2e9; --sheet: #fffdf8; --ink: #1d1a15; --ink-2: #47423a; --muted: #5f594e;
  --rule: #d8d0bf; --held: #efe9dc; --link: #4a23b8; --focus: #5a2fd1;
  --serif: "Iowan Old Style", "Palatino Linotype", Palatino, "Book Antiqua", Georgia, serif;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #18161e; --sheet: #221f2a; --ink: #eeeaf3; --ink-2: #cdc7d8; --muted: #a9a2b6;
    --rule: #3d3849; --held: #2a2633; --link: #cbbcff; --focus: #cbbcff;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 1.0625rem/1.6 var(--serif); }
.sheet { max-width: 48rem; margin: 0 auto; padding: 0 1rem 3rem; }
a { color: var(--link); text-underline-offset: 0.18em; }
:focus-visible { outline: 2px solid var(--focus); outline-offset: 3px; }
code, pre { font-family: var(--mono); overflow-wrap: anywhere; }
code { font-size: 0.88em; }
.option { white-space: nowrap; }
.masthead { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 0 1rem;
  padding: 0.75rem 0; border-bottom: 1px solid var(--rule); }
.wordmark { margin: 0; font-size: 1.25rem; font-weight: 700; font-style: italic; }
.made-by { margin: 0; color: var(--muted); font-size: 0.9375rem; }
h1 { font-size: clamp(1.8rem, 1.4rem + 2vw, 2.6rem); line-height: 1.12; letter-spacing: -0.015em;
  margin: 2.5rem 0 1rem; text-wrap: balance; }
.intro { color: var(--ink-2); max-width: 38rem; margin: 0 0 2rem; }
.contents h2 { font-size: 1.125rem; margin: 0 0 0.5rem; }
.contents li { margin: 0.25rem 0; }
.page { border-top: 1px solid var(--rule); margin-top: 2.5rem; padding-top: 1.5rem; }
.page h2 { font-size: 1.125rem; font-weight: 400; margin: 0 0 0.75rem; }
.verdict { font-size: 1.3rem; line-height: 1.45; margin: 0 0 1rem; text-wrap: pretty; }
dl { margin: 0; }
dl div { display: grid; grid-template-columns: minmax(8rem, 13rem) 1fr; gap: 0 1rem; padding: 0.3rem 0; }
dt { color: var(--muted); }
dd { margin: 0; }
.page-facts { margin-bottom: 1.5rem; }
.finding, .overlaid { background: var(--sheet); border: 1px solid var(--rule); border-radius: 6px;
  padding: 1rem 1.25rem 1.25rem; margin: 1.25rem 0 0; }
.finding h3, .overlaid h4 { font-size: 1.125rem; line-height: 1.35; margin: 0 0 0.5rem; }
.under-overlay { margin-top: 2rem; }
.under-overlay > h3 { font-size: 1.125rem; margin: 0 0 0.5rem; }
.under-overlay > p { color: var(--ink-2); margin: 0; }
.overlaid-others { margin-top: 1.25rem; }
.overlaid-others > summary { color: var(--ink-2); cursor: pointer; }
.untrusted { margin: 1rem 0 0; border: 2px dashed var(--muted); border-radius: 4px; background: var(--held); }
.untrusted figcaption { display: flex; align-items: center; gap: 0.5rem; padding: 0.5rem 0.75rem;
  border-bottom: 1px dashed var(--rule); color: var(--ink-2); font-size: 0.9375rem; }
.icon { flex: none; width: 1.15rem; height: 1.15rem; fill: none; stroke: currentColor; stroke-width: 1.8;
  stroke-linecap: round; stroke-linejoin: round; }
.untrusted pre { margin: 0; padding: 0.75rem; font-size: 0.875rem; line-height: 1.55; white-space: pre-wrap; }
.colophon { border-top: 1px solid var(--rule); margin-top: 3rem; padding-top: 1rem; color: var(--muted);
  font-size: 0.9375rem; }
@media (max-width: 34rem) { dl div { grid-template-columns: 1fr; } }
"""


def style_source(style: str) -> str:
    """The Content-Security-Policy source that allows style, and only style, as an inline stylesheet."""
    return "'sha256-" + base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode("ascii") + "'"


# The page's own stylesheet, by its hash, and nothing else: no scripts, nothing loaded, no form to send anywhere, and
# no other style, so text that somehow became markup couldn't restyle the page to hide or fake a finding. The browser
# extension's saved report uses it too, with the same stylesheet.
CONTENT_SECURITY_POLICY: Final[str] = (
    f"default-src 'none'; style-src {style_source(_STYLE)}; base-uri 'none'; form-action 'none'"
)


def render_html_report(pages: Sequence[PageReport], *, quote_limit: int, scrub: Callable[[str], str]) -> str:
    """The HTML page for a scan of pages, with hidden text cut to quote_limit characters (0 for no limit).

    scrub runs on every string from a scan before it's escaped, so what it hides can't slip past it in escaped form.
    """

    def shown(text: str) -> str:
        return html.escape(visible(scrub(text)))

    title = shown(pages[0].url) if len(pages) == 1 else _plural(len(pages), "page", "pages")
    sections = "".join(_page_section(index, page, quote_limit, shown) for index, page in enumerate(pages, start=1))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{CONTENT_SECURITY_POLICY}">
<meta name="referrer" content="no-referrer">
<title>loupe: {title}</title>
<style>{_STYLE}</style>
</head>
<body>
<div class="sheet">
<header class="masthead">
<p class="wordmark">loupe</p>
<p class="made-by">Scan report from loupe {html.escape(__version__)}</p>
</header>
<main>
<h1>What loupe found on {_plural(len(pages), "page", "pages")}</h1>
<p class="intro">A finding is text a person reading the page can't see. Whether it reaches the agent says whether it
was still in the markdown an AI agent would be given. Text quoted from a page sits in a dashed box and is shown as plain
text: treat it as untrusted, since it may be written to steer an AI that reads this report.</p>
{_contents(pages, shown)}
{sections}
</main>
<footer class="colophon">
<p>This page runs no scripts and loads nothing from the web. loupe is at <a href="{INFORMATION_URI}">{INFORMATION_URI.removeprefix("https://")}</a>.</p>
</footer>
</div>
</body>
</html>
"""
