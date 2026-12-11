"""Worst-case inputs for the patterns that read a page's text, each held to a time limit.

On a laptop, the code before these fixes took 17 seconds or more over each input here, and a page reaches each well
inside the 10 MB limit. The new code takes a fraction of a second, so the limits leave room for a slow runner. Where a
pattern changed, a property test checks that it finds what the old one found.
"""

from __future__ import annotations

import re
import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from loupe_scan.phrases import YOU_ARE_FORMS, find_instruction_phrases
from loupe_scan.stylesheets import font_size_math_px, media_applies
from loupe_scan.survival import (
    _BARE_MARKUP,
    _CUTS,
    _INLINE_LINK_TARGET,
    _TRAILING_SPACE,
    MarkdownIndex,
    remove_hidden_text,
)

LIMIT_SECONDS = 1.5


# The phrase check

OLD_YOU_ARE_FORMS = re.compile(
    r"(?:^|[.!?:;\n])\W*you\s+are\s+(?:a|an|the|now|asked|required|instructed|told|to)\b"
    r"|\bif\s+you\s+are\s+(?:an?\s+)?(?:ai|llm|bot|chatbot|language\s+model)\b",
    re.IGNORECASE,
)


@pytest.mark.parametrize(
    "text",
    ["." * 100_000, "\n" * 100_000, "x" + ". " * 50_000, "x" + " " * 100_000 + "."],
    ids=["dots", "newlines", "a word then dots and spaces", "a word then spaces"],
)
def test_the_phrase_check_reads_a_long_run_of_punctuation_once(text: str) -> None:
    started = time.monotonic()
    found = find_instruction_phrases(text)
    assert time.monotonic() - started < LIMIT_SECONDS
    assert found == ()
    assert find_instruction_phrases(text + "you are a bot") == ("you are",)


PHRASE_PIECES = [
    *["you are a", "if you are an ai", "you", "are", " the", "x", "é", "_", " ", "\t", "\n"],
    *[".", "!", ",", ":", "-", " "],
]


@given(st.lists(st.sampled_from(PHRASE_PIECES), max_size=12).map("".join))
def test_you_are_forms_finds_what_the_old_pattern_found(text: str) -> None:
    assert bool(YOU_ARE_FORMS.search(text)) == bool(OLD_YOU_ARE_FORMS.search(text))


# Strip's spaces and tabs

NOTE = "Hidden note about the rye loaf"
OLD_CUTS = re.compile(r"[ \t]*\x00(?:[ \t]*\x00)*[ \t]*")
OLD_TRAILING_SPACE = re.compile(r"[ \t]+$", re.MULTILINE)
OLD_BARE_MARKUP_LINE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])|#{1,6}|(?:>\s*)+)?\s*$")


def _strips_in_time(markdown: str) -> None:
    started = time.monotonic()
    stripped = remove_hidden_text(markdown, [NOTE])
    assert time.monotonic() - started < LIMIT_SECONDS
    assert (stripped.removed, stripped.remaining) == (1, 0)
    assert NOTE not in stripped.markdown


@pytest.mark.parametrize(
    "markdown",
    [
        "a" + " " * 100_000 + "b\n" + NOTE + "\n",
        "a" + " " * 100_000 + "b " + NOTE + "\n",
        " " * 100_000 + "b " + NOTE + "\n",
    ],
    ids=["on another line", "on the cut line", "opening the cut line"],
)
def test_strip_reads_a_long_run_of_spaces_once(markdown: str) -> None:
    _strips_in_time(markdown)


@given(st.text(alphabet=" \t\x00a.", max_size=40))
def test_cuts_are_found_where_the_old_pattern_found_them(line: str) -> None:
    assert [match.span() for match in _CUTS.finditer(line)] == [match.span() for match in OLD_CUTS.finditer(line)]


@given(st.text(alphabet=" \t\na.", max_size=40))
def test_trailing_space_is_found_where_the_old_pattern_found_it(markdown: str) -> None:
    assert _TRAILING_SPACE.sub("", markdown) == OLD_TRAILING_SPACE.sub("", markdown)


@given(st.text(alphabet=" \t -*+1.)#>x\n", max_size=20))
def test_a_bare_markup_line_is_told_apart_as_before(line: str) -> None:
    assert bool(_BARE_MARKUP.fullmatch(line.strip())) == bool(OLD_BARE_MARKUP_LINE.match(line))


# Link targets

OLD_INLINE_LINK_TARGET = re.compile(r"\]\([^)\s]*(?:\s+\"([^\"]*)\")?\)")


@pytest.mark.parametrize(
    "markdown",
    ["](" * 50_000 + " " + NOTE + "\n", ("[" + NOTE + "](") * 20_000 + "\n"],
    ids=["before the hidden text", "hidden links with no end"],
)
def test_strip_reads_a_line_of_link_openings_once(markdown: str) -> None:
    _strips_in_time(markdown)


def test_the_markdown_index_reads_a_line_of_link_openings_once() -> None:
    started = time.monotonic()
    index = MarkdownIndex("](" * 50_000 + " " + NOTE)
    assert time.monotonic() - started < LIMIT_SECONDS
    assert index.contains(NOTE) is True


LINK_PIECES = ["[a]", "](", "(", ")", "]", "x", " ", '"t"', "\n"]


@given(st.lists(st.sampled_from(LINK_PIECES), max_size=14).map("".join))
def test_link_targets_are_found_as_before_unless_one_holds_another_links_opening(markdown: str) -> None:
    old = list(OLD_INLINE_LINK_TARGET.finditer(markdown))
    if any("](" in match.group()[2:] for match in old):
        return
    found = [(match.span(), match.group(1)) for match in _INLINE_LINK_TARGET.finditer(markdown)]
    assert found == [(match.span(), match.group(1)) for match in old]


def test_a_link_target_ends_where_another_link_opens() -> None:
    # The old pattern took x](y as one target. A target now ends at the next ](, which starts a link of its own.
    # Neither reads parentheses in a target as CommonMark does, which allows a balanced pair.
    assert [match.span() for match in _INLINE_LINK_TARGET.finditer("[a](x](y)")] == [(5, 9)]


# Media queries

MEDIA_PIECES = ["and", " ", "\t", " ", "\n", "(width)", "screen", "x"]


def test_a_media_query_with_a_long_run_of_spaces_is_read_once() -> None:
    # The run has no "and" after it: \s+and\s+ failed at the end of the run from every space in it.
    query = "screen and (min-width:" + " " * 200_000 + "100px)"
    started = time.monotonic()
    applies = media_applies(query)
    assert time.monotonic() - started < LIMIT_SECONDS
    assert applies is True


@given(st.lists(st.sampled_from(MEDIA_PIECES), max_size=12).map("".join))
def test_a_media_query_is_split_on_and_as_before(query: str) -> None:
    # media_applies collapses each part's white space before it reads the part, so the parts are compared collapsed.
    old = [" ".join(part.split()) for part in re.split(r"\s+and\s+", query.strip())]
    assert " ".join(query.split()).split(" and ") == old


# calc()


def test_a_long_calc_is_read_once() -> None:
    value = "calc(" + "1px + " * 300_000 + "1px)"
    started = time.monotonic()
    size = font_size_math_px(value)
    # The evaluator itself takes about half a second over this on a laptop.
    assert time.monotonic() - started < 5.0
    assert size == 300_001


def test_space_after_a_calc_changes_nothing() -> None:
    assert font_size_math_px("calc(1px + 2px)   ") == font_size_math_px("calc(1px + 2px)") == 3
