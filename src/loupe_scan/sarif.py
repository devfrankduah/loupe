"""SARIF 2.1.0 output, for GitHub code scanning and other tools that read static analysis results.

Each kind of finding, a way of hiding text, is a rule. A result's level comes from whether its text is worded like an
instruction to an AI and whether it reaches the markdown an agent reads. The hidden text itself is never written: a
code scanning alert is read by people and by agents that act on alerts, so an instruction quoted there would reach
them. docs/sarif.md describes the output.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from loupe_scan._version import __version__
from loupe_scan.baseline import fingerprint
from loupe_scan.report import CheckedFinding, FailureKind, PageReport, printable
from loupe_scan.scan import Kind

SARIF_VERSION: Final[str] = "2.1.0"
SARIF_SCHEMA: Final[str] = "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json"
INFORMATION_URI: Final[str] = "https://github.com/devfrankduah/loupe"
_KINDS_URI: Final[str] = "https://github.com/devfrankduah/loupe#how-to-read-the-results"
# The name GitHub code scanning tracks a result by across runs, with the baseline's fingerprint as its value.
FINGERPRINT_NAME: Final[str] = "loupeFindingFingerprint/v1"

# Each kind of finding described: a short description, then a longer one saying why an agent gets the text. The
# HTML report uses them too.
KIND_DESCRIPTIONS: Final[dict[Kind, tuple[str, str]]] = {
    Kind.COMMENT: (
        "Text in an HTML comment",
        "A browser never shows an HTML comment, but an agent reading the page's HTML gets it.",
    ),
    Kind.HIDDEN_ATTRIBUTE: (
        "Text in an element with the hidden attribute",
        "A browser doesn't draw an element with the hidden attribute, but its text is in the HTML an agent reads.",
    ),
    Kind.INLINE_STYLE: (
        "Text hidden by an inline style",
        "A style attribute such as display:none or opacity:0 hides the element from readers while its text stays in "
        "the HTML.",
    ),
    Kind.STYLESHEET: (
        "Text hidden by a rule in the page's stylesheets",
        "A rule in the page's own stylesheets hides the element from readers while its text stays in the HTML. The "
        "markup scan's check of stylesheets is partial.",
    ),
    Kind.ARIA_HIDDEN: (
        "Text screen readers skip",
        "aria-hidden keeps the text from screen readers, which sighted readers may still see, and an agent gets it.",
    ),
    Kind.LABEL_ATTRIBUTE: (
        "Text in alt, title or aria-label",
        "Label text shows only as a tooltip, to a screen reader, or when an image fails to load, but agents read it.",
    ),
    Kind.META: (
        "Text in a meta tag",
        "The content of a meta tag is never drawn on the page, but it's in the HTML an agent reads.",
    ),
    Kind.NOSCRIPT: (
        "Text in a noscript block",
        "A browser that runs scripts never shows a noscript block, but its text is in the HTML.",
    ),
    Kind.FALLBACK_CONTENT: (
        "Fallback text inside an embedded element",
        "Text written inside an iframe, video, audio, canvas, noframes, noembed, progress, meter, datalist or rp tag "
        "shows only when the browser can't show the element itself. A long or instruction-like choice in a closed "
        "drop-down, which nobody sees until they open it, counts too.",
    ),
    Kind.SVG_LABEL: (
        "Text in an SVG's title, desc or metadata",
        "A browser never draws an SVG's title, desc or metadata; a title shows at most as a tooltip.",
    ),
    Kind.TEMPLATE: (
        "Text inside a template",
        "A template's content is kept for scripts to copy and never shown itself.",
    ),
    Kind.RENDERED_HIDDEN: (
        "Text a browser never showed",
        "A real browser drew the page and this text never showed, for the reason the result gives.",
    ),
    Kind.INVISIBLE_UNICODE: (
        "Text in characters that draw nothing",
        "Unicode tag characters, runs of variation selectors or zero-width characters, or a bidi override draw "
        "nothing or show letters out of order, though a model reads them.",
    ),
    Kind.GENERATED_CONTENT: (
        "Text a stylesheet adds where readers don't see it",
        "A ::before or ::after rule's content adds text that's in no element, so markdown never holds it, but an agent "
        "reading the HTML gets it from the stylesheet and one reading the accessibility tree gets it from the page. "
        "loupe reports it where the rule hides it, matches no element, or matches only hidden ones.",
    ),
    Kind.JSON_LD: (
        "Text in a JSON-LD block",
        "A script of type application/ld+json holds structured data for search engines and other programs. A browser "
        "never draws it, but an agent reading the page's HTML gets its strings.",
    ),
    Kind.HTTP_HEADER: (
        "Text in an HTTP header",
        "The server sent this header with the page. No reader sees it, but a program reading the response does. "
        "loupe reports a header addressed to AI, crawlers or robots, or one worded like an instruction.",
    ),
}
_RULE_INDEX: Final[dict[Kind, int]] = {kind: index for index, kind in enumerate(Kind)}
# HTML's own tag names, and loupe's names for what isn't an element, such as comment. A custom element's name is the
# page's to choose, such as <ignore-previous-instructions>, so it isn't repeated where an agent may read it.
_PLAIN_TAG: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9]{0,15}")
CUSTOM_ELEMENT: Final[str] = "custom element"
# How much of a finding's detail a result repeats: loupe's own words, though a CSS value in it comes from the page.
_DETAIL_CHARACTERS: Final[int] = 80


def level(item: CheckedFinding) -> str:
    """A result's SARIF level, from what the text says and whether it reaches the agent.

    Text the markdown wasn't compared with, too short or with no markdown, might reach the agent, so it counts as
    reaching it.
    """
    reaches = item.in_markdown is not False
    if item.finding.is_instruction_like:
        return "error" if reaches else "warning"
    return "note" if reaches else "none"


def _tag(tag: str) -> str:
    """The element's tag name, when it's one of HTML's own and so says nothing the page chose."""
    lowered = tag.lower()
    return lowered if _PLAIN_TAG.fullmatch(lowered) else CUSTOM_ELEMENT


def _detail(detail: str) -> str:
    return printable(detail[:_DETAIL_CHARACTERS])


def _rule(kind: Kind) -> dict[str, object]:
    short, full = KIND_DESCRIPTIONS[kind]
    return {
        "id": kind.value,
        "name": "".join(part.capitalize() for part in kind.value.split("-")),
        "shortDescription": {"text": short},
        "fullDescription": {"text": full},
        "helpUri": _KINDS_URI,
        "defaultConfiguration": {"level": "warning"},
        "properties": {"tags": ["security", "prompt-injection", "hidden-text"]},
    }


def _message(item: CheckedFinding) -> str:
    finding = item.finding
    what = (
        f"Hidden text worded like an instruction to an AI (it matched {', '.join(finding.instruction_phrases)})"
        if finding.is_instruction_like
        else "Hidden text"
    )
    tag = _tag(finding.tag)
    if finding.kind is Kind.COMMENT:
        # A comment's tag and detail are loupe's placeholders, "comment" and "<!-- -->", rather than an element's.
        hidden, element = "", "an HTML comment"
    elif finding.kind is Kind.HTTP_HEADER:
        # A header's name is the server's to choose, as a custom element's is the page's, so it isn't repeated.
        hidden, element = "", "an HTTP header"
    else:
        hidden = f", hidden by {_detail(finding.detail)}," if finding.detail else ""
        element = "a custom element" if tag == CUSTOM_ELEMENT else f"a <{tag}> element"
    if item.in_markdown is True:
        reach = "It reaches the markdown an agent would read."
    elif item.in_markdown is False:
        reach = "It doesn't reach the markdown, though an agent reading the HTML gets it."
    else:
        reach = "It wasn't compared with the markdown, so it may reach an agent."
    characters = len(finding.text)
    return printable(
        f"{what}{hidden} in {element}, {characters:,} character{'' if characters == 1 else 's'} long. {reach}"
    )


def _result(page: PageReport, item: CheckedFinding, baseline_used: bool) -> dict[str, object]:
    finding = item.finding
    location: dict[str, object] = {"artifactLocation": {"uri": page.url}}
    if finding.line is not None:
        location["region"] = {"startLine": finding.line}
    result: dict[str, object] = {
        "ruleId": finding.kind.value,
        "ruleIndex": _RULE_INDEX[finding.kind],
        "level": level(item),
        "message": {"text": _message(item)},
        "locations": [{"physicalLocation": location}],
        "partialFingerprints": {FINGERPRINT_NAME: fingerprint(finding)},
        "properties": {
            "instructionLike": finding.is_instruction_like,
            "instructionPhrases": list(finding.instruction_phrases),
            "inMarkdown": item.in_markdown,
            "scanMode": finding.mode.value,
            "tag": _tag(finding.tag),
            "detail": _detail(finding.detail),
            "textCharacters": len(finding.text),
        },
    }
    if baseline_used:
        # Findings the baseline held were taken out, so every one left is new to it.
        result["baselineState"] = "new"
    return result


def _not_scanned(page: PageReport) -> dict[str, object]:
    failure = FailureKind.FETCH if page.failure is None else page.failure
    # loupe's own words only: the error's detail can quote what the site sent.
    return {"level": "error", "message": {"text": printable(f"{page.url} wasn't scanned: {failure.summary}.")}}


def sarif_log(pages: Sequence[PageReport], *, baseline_used: bool = False) -> dict[str, object]:
    """The SARIF log for pages: one run, with a rule for each kind of finding and a result for each finding."""
    unscanned = [page for page in pages if page.html_error is not None]
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "loupe",
                        "semanticVersion": __version__,
                        "informationUri": INFORMATION_URI,
                        "rules": [_rule(kind) for kind in Kind],
                    }
                },
                "invocations": [
                    {
                        "executionSuccessful": not unscanned,
                        "toolExecutionNotifications": [_not_scanned(page) for page in unscanned],
                    }
                ],
                "results": [_result(page, item, baseline_used) for page in pages for item in page.findings],
            }
        ],
    }
