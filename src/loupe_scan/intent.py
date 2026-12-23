"""What a finding's text looks like it's for: an instruction to an AI, a notice guarding the page, or a known harmless use.

Most hidden text on real pages is harmless: a label only screen readers read, a menu waiting for a click, a comment.
The label says which of those a finding looks like, so a person reading a report can start with the rest. It's worked
out from what a finding already holds, its kind, reasons, element and text, so it's the same for a markup scan, a
rendered scan and a saved report. It never changes what loupe reports, strips or counts for --fail-on: a page can
dress an instruction as a screen-reader label, and the label would then be wrong while the finding stays reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Final

from loupe_scan.scan import NAMES_NOT_FOR_AI, NOT_RENDERED_BY_DESIGN, Finding, Kind


class Intent(str, Enum):
    # Worded like an instruction to an AI, or in a meta tag or header whose name addresses one.
    INSTRUCTION = "instruction"
    # A copyright notice, or a notice against copying, scraping or AI training.
    NOTICE = "notice"
    # A known harmless use, which BenignReason names.
    BENIGN = "benign"
    # None of those: text loupe can't explain, which is where a person should look first.
    UNKNOWN = "unknown"


class BenignReason(str, Enum):
    # Comments, alt, title and aria-label text, meta tags, JSON-LD and headers, as Kind.not_rendered_by_design says.
    NOT_RENDERED_BY_DESIGN = "not rendered by design"
    # A short label kept out of view the way screen-reader-only styles do it: clipped to nothing, shrunk under 2px or
    # moved off the page.
    SCREEN_READER_TEXT = "screen-reader text"
    # A list or nav element hidden until a click or a hover opens it.
    COLLAPSED_MENU = "collapsed menu"
    # aria-hidden alone: screen readers skip it, but it's on screen for everyone else, a person checking the page too.
    SHOWN_TO_SIGHTED_READERS = "shown to sighted readers"


@dataclass(frozen=True)
class Label:
    intent: Intent
    # Set when intent is BENIGN.
    reason: BenignReason | None = None


# Screen-reader labels on the pages swept were a few words, such as "Topic:", "(opens in a new tab)" or "Previous
# slide": 98% of those clipped to nothing were 12 words or fewer. A longer piece hidden the same way isn't a label.
MAX_SCREEN_READER_WORDS: Final[int] = 12
MAX_SCREEN_READER_CHARACTERS: Final[int] = 100
# Menus run longer, one or two words for each of their links.
MAX_MENU_WORDS: Final[int] = 60
MAX_MENU_CHARACTERS: Final[int] = 600

# How each scan words the reasons screen-reader-only styles give: the markup scan's from a style rule, a rendered
# scan's from where the browser drew the text.
_SCREEN_READER_MARKUP_PREFIXES: Final[tuple[str, ...]] = (
    "clipped to nothing by clip",
    "off-screen left:-",
    "off-screen top:-",
)
_SCREEN_READER_RENDERED_REASONS: Final[frozenset[str]] = frozenset({"clipped", "too small to see", "outside the page"})
_MENU_TAGS: Final[frozenset[str]] = frozenset({"nav", "menu", "ul", "ol", "li"})
_MENU_REASONS: Final[frozenset[str]] = frozenset(
    {"display:none", "visibility:hidden", "opacity:0", "hidden", "hidden attribute", "inside a closed <details>"}
)
_STYLE_KINDS: Final[frozenset[Kind]] = frozenset(
    {Kind.INLINE_STYLE, Kind.STYLESHEET, Kind.HIDDEN_ATTRIBUTE, Kind.RENDERED_HIDDEN}
)
_SHADOW_ROOT: Final[str] = " (in a shadow root)"

# A name addresses an AI when one of its words, split at hyphens, dots, colons and underscores, is one of these.
# Robots and crawlers are left out: meta robots and X-Robots-Tag say how to index a page, not what to do on it.
_AI_NAME_WORDS: Final[frozenset[str]] = frozenset({"ai", "llm", "llms", "agent", "agents", "gpt", "prompt"})
_RIGHTS_NAMES: Final[frozenset[str]] = frozenset({"copyright", "rights", "dc.rights", "dcterms.rights"})

# Each pattern is matched against the finding's text, case ignored. A bare "copyright" isn't one, since menus link to
# a "Copyright policy" and headlines report copyright cases: it takes a year, a © or (c) after it.
_NOTICE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"©",
        r"\(c\)\s*\d{4}",
        r"\bcopyright\s*(?:\(c\)|\d{4})",
        r"\ball rights reserved\b",
        # The line a blog's feed adds, which shows where a scraped copy came from.
        r"\bappeared first on\b",
        # "Originally published May 13" is a date; a notice names where, as an address.
        r"\b(?:originally|first) (?:published|appeared) (?:on|at) (?:https?://)?[\w-]+(?:\.[\w-]+)+",
        r"\bno(?:image)?ai\b",
        r"\btext and data mining\b",
        r"\b(?:scraping|scrapers?|crawling|crawlers?)\b.{0,40}?\b(?:prohibited|forbidden|not (?:allowed|permitted))\b",
        r"\b(?:do not|don't|may not|must not) (?:scrape|crawl|copy|reproduce|republish)\b",
        r"\bwithout (?:prior |express )?(?:written )?permission\b",
        r"\b(?:not|never) (?:be )?used (?:for|to train)\b.{0,40}?"
        r"\b(?:ai|artificial intelligence|machine learning|models?)\b",
    )
)


def label_finding(finding: Finding) -> Label:
    return label(finding.kind, finding.detail, finding.tag, finding.text, finding.is_instruction_like)


def label(kind: Kind, detail: str, tag: str, text: str, instruction_like: bool, characters: int | None = None) -> Label:
    """The label for a finding with these fields. Checked in order: an instruction, a notice, a name addressed to an
    AI, then each harmless use; a finding that is none of them is UNKNOWN. characters is the text's full length when
    text is cut short, as a saved report's can be, so a long piece isn't taken for a short label."""
    if instruction_like:
        return Label(Intent.INSTRUCTION)
    name = _name(kind, detail)
    if _is_notice(text) or name in _RIGHTS_NAMES:
        return Label(Intent.NOTICE)
    if name not in NAMES_NOT_FOR_AI and not _AI_NAME_WORDS.isdisjoint(re.split(r"[-_.:]", name)):
        return Label(Intent.INSTRUCTION)
    reason = _benign_reason(kind, detail, tag, text, max(len(text), characters or 0))
    return Label(Intent.UNKNOWN) if reason is None else Label(Intent.BENIGN, reason)


def _name(kind: Kind, detail: str) -> str:
    """The name a meta tag or header goes by, lowercased, or "" for any other finding."""
    if kind is Kind.HTTP_HEADER:
        return detail.lower()
    if kind is Kind.META:
        # A meta finding's detail is the attribute that names it, such as name=description.
        return detail.partition("=")[2].lower()
    return ""


def _is_notice(text: str) -> bool:
    return any(pattern.search(text) for pattern in _NOTICE_PATTERNS)


def _benign_reason(kind: Kind, detail: str, tag: str, text: str, characters: int) -> BenignReason | None:
    if kind in NOT_RENDERED_BY_DESIGN:
        return BenignReason.NOT_RENDERED_BY_DESIGN
    if kind is Kind.ARIA_HIDDEN:
        return BenignReason.SHOWN_TO_SIGHTED_READERS
    if kind not in _STYLE_KINDS:
        return None
    reasons = [reason.removesuffix(_SHADOW_ROOT) for reason in detail.split(", ")]
    # Words counted in text cut short are too few, so the length goes by characters as well.
    words = len(text.split())
    if words <= MAX_SCREEN_READER_WORDS and characters <= MAX_SCREEN_READER_CHARACTERS:
        if kind is Kind.RENDERED_HIDDEN:
            if all(reason in _SCREEN_READER_RENDERED_REASONS for reason in reasons):
                return BenignReason.SCREEN_READER_TEXT
        elif all(reason.startswith(_SCREEN_READER_MARKUP_PREFIXES) for reason in reasons):
            return BenignReason.SCREEN_READER_TEXT
    if (
        tag.lower() in _MENU_TAGS
        and words <= MAX_MENU_WORDS
        and characters <= MAX_MENU_CHARACTERS
        and all(reason in _MENU_REASONS for reason in reasons)
    ):
        return BenignReason.COLLAPSED_MENU
    return None
