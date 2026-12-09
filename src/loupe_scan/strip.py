"""Take hidden text out of a page's markdown, for loupe mcp's strip mode and the Python API."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from loupe_scan.invisible import remove_invisible_text
from loupe_scan.report import CheckedFinding
from loupe_scan.scan import Kind
from loupe_scan.survival import MIN_COMPARABLE_CHARACTERS, normalize_words, remove_hidden_text


@dataclass(frozen=True)
class StrippedMarkdown:
    # The markdown with the hidden text taken out, unchanged when none of it reached the markdown, or None when some
    # of it couldn't be taken out.
    markdown: str | None
    # How many pieces went: hidden texts, and runs of invisible characters.
    removed: int


def texts_to_strip(findings: Sequence[CheckedFinding]) -> list[str]:
    """The hidden texts strip mode takes out: those long enough to compare, and shorter ones worded as instructions."""
    texts: list[str] = []
    for item in findings:
        finding = item.finding
        # Invisible characters aren't words to match: remove_invisible_text takes them out.
        if finding.value_removed or finding.kind is Kind.INVISIBLE_UNICODE:
            continue
        if len(normalize_words(finding.text)) >= MIN_COMPARABLE_CHARACTERS or finding.is_instruction_like:
            texts.append(finding.text)
    return texts


def strip_hidden_text(markdown: str, findings: Sequence[CheckedFinding]) -> StrippedMarkdown:
    """markdown without the hidden text in findings, and without any run of invisible characters, found or not, since
    none of it is anything a reader sees.

    Where the page also shows a hidden text's words, as many copies stay as the page shows, as remove_hidden_text
    describes, so strip never takes out what a reader sees.
    """
    visible, invisible = remove_invisible_text(markdown)
    on_page = {item.finding.text: item.on_page for item in findings}
    stripped = remove_hidden_text(visible, texts_to_strip(findings), on_page)
    removed = stripped.removed + invisible
    if stripped.remaining:
        return StrippedMarkdown(None, removed)
    return StrippedMarkdown(stripped.markdown if removed else markdown, removed)
