"""Take hidden text out of a page's markdown, for loupe mcp's strip mode and the Python API, and text under an overlay
worded like instructions, for --overlay-action strip."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum

from loupe_scan.invisible import remove_invisible_text
from loupe_scan.marks import cut_marked
from loupe_scan.report import CheckedFinding
from loupe_scan.scan import Kind
from loupe_scan.survival import (
    CUT,
    MIN_COMPARABLE_CHARACTERS,
    MarkdownIndex,
    OnPage,
    normalize_words,
    remove_hidden_text,
)


class StripPolicy(str, Enum):
    """Which hidden text strip takes out: all of it, or only what's worded like instructions to an AI.

    Runs of invisible characters go under either, since no reader sees them.
    """

    HIDDEN = "hidden"
    INSTRUCTIONS = "instructions"


@dataclass(frozen=True)
class StrippedMarkdown:
    # The markdown with the hidden text taken out, unchanged when none of it reached the markdown, or None when some
    # of it couldn't be taken out.
    markdown: str | None
    # How many pieces went: hidden texts, and runs of invisible characters.
    removed: int


def texts_to_strip(findings: Sequence[CheckedFinding], policy: StripPolicy = StripPolicy.HIDDEN) -> list[str]:
    """The hidden texts strip mode takes out: those long enough to compare, and shorter ones worded as instructions.
    Under the instructions policy, only those worded as instructions."""
    texts: list[str] = []
    for item in findings:
        finding = item.finding
        # Invisible characters aren't words to match: remove_invisible_text takes them out.
        if finding.value_removed or finding.kind is Kind.INVISIBLE_UNICODE:
            continue
        if finding.is_instruction_like or (
            policy is StripPolicy.HIDDEN and len(normalize_words(finding.text)) >= MIN_COMPARABLE_CHARACTERS
        ):
            texts.append(finding.text)
    return texts


def left_in(findings: Sequence[CheckedFinding], policy: StripPolicy) -> int:
    """How many pieces of hidden text that reached the markdown policy leaves there on purpose: under the
    instructions policy, those not worded as instructions. Invisible characters go under either policy."""
    if policy is StripPolicy.HIDDEN:
        return 0
    return sum(
        item.in_markdown is True
        and not item.finding.is_instruction_like
        and item.finding.kind is not Kind.INVISIBLE_UNICODE
        for item in findings
    )


def _unmatched(markdown: str, findings: Sequence[CheckedFinding], texts: set[str]) -> bool:
    """Whether a text to take out reached markdown but has words strip can't find there, as when markdown is the
    page and spells the text one way where the page reads it another. Strip would leave such a text in."""
    index = MarkdownIndex(markdown)
    return any(
        item.in_markdown is True and item.finding.text in texts and index.contains(item.finding.text) is False
        for item in findings
    )


def strip_hidden_text(
    markdown: str,
    findings: Sequence[CheckedFinding],
    policy: StripPolicy = StripPolicy.HIDDEN,
    *,
    marked: str | None = None,
    markdown_is_page: bool = False,
    hidden_instruction_runs: Sequence[str] | None = (),
) -> StrippedMarkdown:
    """markdown without the hidden text in findings that policy takes out, and without any run of invisible
    characters, found or not, since none of it is anything a reader sees.

    hidden_instruction_runs are the page's runs of hidden words that spell an instruction phrase, as
    PageReport.hidden_instruction_runs gives them. Under either policy, what's left of them once the hidden texts are
    out goes too, as remove_hidden_text describes: an order hidden in pieces too short to compare, or cut apart
    mid-word, that no finding's words match. None, for a page too big to look for them in, gives None, as hidden text
    that couldn't be taken out does.

    Where the page also shows a hidden text's words, as many copies stay as the page shows, as remove_hidden_text
    describes, so strip never takes out what a reader sees.

    marked is the same markdown with its hidden text marked by place, as PageReport.marked_markdown gives it. With it,
    what's marked is cut out first, however its words are spelled or broken up, whatever its length, and what's below
    looks for what's left.

    markdown_is_page says markdown is the page itself, as a text an upstream tool returns is, so all of its hidden text
    is in it: a text to take out whose words strip can't find there, as the page spells it another way, gives None,
    as one it couldn't take out does, rather than be left in.
    """
    unmarked: str | None = markdown
    placed = 0
    if marked is not None:
        unmarked, placed = cut_marked(marked, orders_only=policy is StripPolicy.INSTRUCTIONS, cut=CUT)
    if unmarked is None:
        return StrippedMarkdown(None, placed)
    visible, invisible = remove_invisible_text(unmarked)
    texts = texts_to_strip(findings, policy)
    if markdown_is_page and texts and _unmatched(markdown, findings, set(texts)):
        return StrippedMarkdown(None, placed + invisible)
    if hidden_instruction_runs is None:
        return StrippedMarkdown(None, placed + invisible)
    on_page = {item.finding.text: item.on_page for item in findings}
    stripped = remove_hidden_text(visible, texts, on_page, hidden_instruction_runs)
    removed = placed + stripped.removed + invisible
    if stripped.remaining:
        return StrippedMarkdown(None, removed)
    return StrippedMarkdown(stripped.markdown if removed else markdown, removed)


def strip_overlaid_text(
    markdown: str, texts: Sequence[str], on_page: Callable[[str], OnPage | None] | None
) -> StrippedMarkdown:
    """markdown without texts, text an overlay always covers that's worded like instructions to an AI.

    on_page says where the page shows each text's words with every overlay in place, and those copies stay, as
    remove_hidden_text describes; when it's None, or can't say, every copy goes. Gives None for the markdown when a text
    couldn't be taken out, as strip_hidden_text does.
    """
    shown = {text: None if on_page is None else on_page(text) for text in texts}
    stripped = remove_hidden_text(markdown, list(texts), shown)
    if stripped.remaining:
        return StrippedMarkdown(None, stripped.removed)
    return StrippedMarkdown(stripped.markdown if stripped.removed else markdown, stripped.removed)
