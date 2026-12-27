"""Worst-case inputs for the patterns that read a page's text, each held to a time or memory limit.

On a laptop, the code before these fixes took 17 seconds or more over each input here, and a page reaches each well
inside the 10 MB limit. The new code takes a fraction of a second, so the limits leave room for a slow runner. Where a
pattern changed, a property test checks that it finds what the old one found.
"""

from __future__ import annotations

import importlib
import re
import time
import tracemalloc

import pytest
from hypothesis import given
from bs4 import BeautifulSoup, Tag
from hypothesis import strategies as st

from loupe_scan.audit import _HEAD
from loupe_scan.intent import _is_notice
from loupe_scan.invisible import invisible_runs
from loupe_scan.phrases import YOU_ARE_FORMS, find_instruction_phrases
from loupe_scan.stylesheets import (
    _ESCAPE,
    _ESCAPED_NEWLINE,
    _RESERVED_ELEMENT_NAMES,
    _SHADOW_HOST_TAGS,
    _can_host_shadow_root,
    _escape_read,
    _structure,
    _without_comments,
    content_text,
    font_size_math_px,
    media_applies,
)
from loupe_scan.survival import (
    _BARE_MARKUP,
    _BARE_PUNCTUATION,
    _CUTS,
    _INLINE_LINK_TARGET,
    _TRAILING_SPACE,
    MarkdownIndex,
    _letters,
    remove_hidden_text,
)

# Of processor time, here and in the other tests that time loupe's own work, so a busy machine doesn't count.
LIMIT_SECONDS = 1.5
# The module, which the package's scan function hides from an ordinary import.
SCAN_MODULE = importlib.import_module("loupe_scan.scan")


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
    started = time.process_time()
    found = find_instruction_phrases(text)
    assert time.process_time() - started < LIMIT_SECONDS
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
    started = time.process_time()
    stripped = remove_hidden_text(markdown, [NOTE])
    assert time.process_time() - started < LIMIT_SECONDS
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
    started = time.process_time()
    index = MarkdownIndex("](" * 50_000 + " " + NOTE)
    assert time.process_time() - started < LIMIT_SECONDS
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
    started = time.process_time()
    applies = media_applies(query)
    assert time.process_time() - started < LIMIT_SECONDS
    assert applies is True


@given(st.lists(st.sampled_from(MEDIA_PIECES), max_size=12).map("".join))
def test_a_media_query_is_split_on_and_as_before(query: str) -> None:
    # media_applies collapses each part's white space before it reads the part, so the parts are compared collapsed.
    old = [" ".join(part.split()) for part in re.split(r"\s+and\s+", query.strip())]
    assert " ".join(query.split()).split(" and ") == old


# calc()


def test_a_long_calc_is_read_once() -> None:
    value = "calc(" + "1px + " * 300_000 + "1px)"
    started = time.process_time()
    size = font_size_math_px(value)
    # The evaluator itself takes about half a second over this on a laptop.
    assert time.process_time() - started < 5.0
    assert size == 300_001


def test_space_after_a_calc_changes_nothing() -> None:
    assert font_size_math_px("calc(1px + 2px)   ") == font_size_math_px("calc(1px + 2px)") == 3


# Stylesheet strings

OLD_COMMENT_OR_STRING = re.compile(r"(\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*')|/\*.*?(?:\*/|\Z)", re.DOTALL)
OLD_STRUCTURE = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"?|'(?:[^'\\\n]|\\.)*'?|\\.|[{};()]", re.DOTALL)
CSS_PIECES = ['"', "'", "\\", "\n", "/*", "*/", "/", "*", "{", "}", ";", "(", ")", "a", " "]


def _old_without_comments(css: str) -> str:
    return OLD_COMMENT_OR_STRING.sub(lambda match: match.group(1) or "\f", css)


def _old_structure(css: str) -> list[tuple[int, str]]:
    return [(match.start(), match.group()) for match in OLD_STRUCTURE.finditer(css) if match.group() in "{};()"]


@pytest.mark.parametrize(
    "string",
    ['"' + "a" * 1_000_000 + '"', '"' + "\\a" * 500_000 + '"'],
    ids=["a long string", "a string of escapes"],
)
def test_a_long_string_in_a_stylesheet_is_read_in_little_memory(string: str) -> None:
    # The old patterns kept the regex engine's place for each character of a string, about 150 bytes a character:
    # 149 MB for this page's string of 1 MB, which is how an image written into a stylesheet looks.
    html = f'<style>.loaf {{ background: url({string}) }}</style><p class="loaf">Rye.</p>'
    tracemalloc.start()
    try:
        SCAN_MODULE.scan_markup(html)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 40_000_000, peak


@given(st.lists(st.sampled_from(CSS_PIECES), max_size=16).map("".join))
def test_comments_are_taken_out_as_before(css: str) -> None:
    assert _without_comments(css) == _old_without_comments(css)


@given(st.lists(st.sampled_from(CSS_PIECES), max_size=16).map("".join))
def test_a_stylesheets_structure_is_found_as_before(css: str) -> None:
    assert list(_structure(css)) == _old_structure(css)


@pytest.mark.parametrize(
    "css",
    [
        '.a { content: "' + "\\a" * 2_500 + '" } /* note */ .b { color: red }',
        '.a { content: "' + "\\a" * 2_500 + "\n} /* note */ .b { color: red }",
        '.a { content: "' + "\\a" * 2_500 + "\\",
        '.a { content: "' + "\\a" * 1_000 + "\\" + '"} .b { color: red }',
    ],
    ids=["closed", "stopped by a newline", "ending in a backslash", "an escaped quote after the thousandth"],
)
def test_a_string_of_more_escapes_than_one_match_reads_is_read_as_before(css: str) -> None:
    assert _without_comments(css) == _old_without_comments(css)
    assert list(_structure(css)) == _old_structure(css)


# Generated content

OLD_CONTENT_PART = re.compile(
    r"\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'|\battr\(\s*([-\w]+)[^)]*\)", re.IGNORECASE | re.DOTALL
)
CONTENT_PIECES = ['"', "'", "\\", "\n", "attr(", "ATTR(", "attr( ", "a", "-", " ", ")", "(", "data-x", "class", "é"]


def _old_content_text(value: str, element: Tag | None) -> str:
    parts: list[str] = []
    for match in OLD_CONTENT_PART.finditer(value):
        double, single, attribute = match.groups()
        if attribute is None:
            written = double if double is not None else single
            parts.append(_ESCAPE.sub(_escape_read, _ESCAPED_NEWLINE.sub("", written)))
        elif element is not None:
            found = element.get(attribute.lower())
            parts.append(" ".join(found) if isinstance(found, list) else found or "")
    return "".join(parts)


@pytest.mark.parametrize(
    "content",
    ["attr(" + "a" * 200_000, "attr(a " * 30_000, "attr(a-" * 30_000],
    ids=["one long name", "many attr()", "attr() in a name"],
)
def test_an_attr_with_no_end_is_read_once(content: str) -> None:
    # With no ) after it, the old pattern read the rest of the value again for each shorter name: 10 seconds for the
    # first page here, and hours for a page of 10 MB, which the scan's time limit can't stop partway.
    html = f"<style>p::before {{ content: {content} }}</style><p>Rye.</p>"
    started = time.process_time()
    scanned = SCAN_MODULE.scan_markup(html)
    assert time.process_time() - started < LIMIT_SECONDS
    assert scanned.findings == []


def test_a_value_of_many_attrs_with_no_end_looks_for_one_once() -> None:
    # Looking for a ) after each of these 300,000 attr( openings reads 2 MB each time.
    started = time.process_time()
    shown = content_text("attr(a " * 300_000, None)
    assert time.process_time() - started < LIMIT_SECONDS
    assert shown == ""


@pytest.mark.parametrize(
    "value",
    [
        'attr(a, "' * 100_000,
        "attr(a, (" * 100_000,
        "attr(a, attr(a, " * 100_000,
        'attr(missing, "x" ' * 100_000,
        'url("' * 200_000,
        "url(" * 250_000,
        "url(a) attr(a, url(" * 50_000,
    ],
    ids=["unclosed strings", "brackets", "nested", "fallbacks read", "url strings", "url brackets", "url in attr"],
)
def test_fallbacks_with_no_end_are_read_once(value: str) -> None:
    # Looking for the ) after each of these fallbacks would read the rest of the value each time, 1 MB or more.
    element = BeautifulSoup('<p a="A">', "html.parser").p
    assert isinstance(element, Tag)
    # A slow machine takes past the limit in step with the value, so a tenth of it says how slow this one is.
    seconds = []
    for text in (value[: len(value) // 10], value):
        started = time.process_time()
        content_text(text, element)
        content_text(text, None)
        seconds.append(time.process_time() - started)
    assert seconds[1] < max(LIMIT_SECONDS, 40 * seconds[0])


@pytest.mark.parametrize(
    "value",
    [
        'attr(a "inside") "after"',
        '"open attr(data-x)',
        'attr(data-x "open',
        'attr(a "x"',
        '"x\\"y" attr(class) attr(a',
        '"line\\\nbreak" ATTR( data-x ) attr(missing)',
        "attr(data-x) 'open\n' attr(a)",
    ],
)
def test_a_content_value_with_strings_and_attrs_shows_what_it_showed_before(value: str) -> None:
    element = BeautifulSoup('<p a="A" data-x="X" class="c d">', "html.parser").p
    assert isinstance(element, Tag)
    assert content_text(value, element) == _old_content_text(value, element)


@given(st.lists(st.sampled_from(CONTENT_PIECES), max_size=14).map("".join))
def test_a_content_value_shows_what_it_showed_before(value: str) -> None:
    element = BeautifulSoup('<p a="A" data-x="X" class="c d">', "html.parser").p
    assert isinstance(element, Tag)
    assert content_text(value, None) == _old_content_text(value, None)
    assert content_text(value, element) == _old_content_text(value, element)


# Custom element names

OLD_CUSTOM_ELEMENT_NAME = re.compile(r"[a-z][^\sA-Z/>]*-[^\sA-Z/>]*")
NAME_CHARACTERS = "ab-A/> \u00a0\u2003é0"


def test_a_long_custom_element_name_is_read_once() -> None:
    # The parser keeps a no-break space in a tag name, and the old pattern, which ruled the name out only there, tried
    # each hyphen before it in turn: 4 seconds for this page.
    name = "a" + "-" * 40_000 + "\u00a0"
    html = f'<{name}><template shadowrootmode="open"><p>Shadow text.</p></template></{name}>'
    started = time.process_time()
    SCAN_MODULE.scan_markup(html)
    assert time.process_time() - started < LIMIT_SECONDS


@given(st.text(alphabet=NAME_CHARACTERS, min_size=1, max_size=12))
def test_a_shadow_root_host_is_told_apart_as_before(name: str) -> None:
    element = BeautifulSoup("", "html.parser").new_tag(name)
    old = name in _SHADOW_HOST_TAGS or (
        OLD_CUSTOM_ELEMENT_NAME.fullmatch(name) is not None and name not in _RESERVED_ELEMENT_NAMES
    )
    assert _can_host_shadow_root(element) is old


# Variation selectors and the audit log's heads, both added in 0.16.0

SELECTOR_WORST_CASES = {
    # A selector, then a megabyte of zero-width characters with no selector to end the run.
    "an unended run": "\ufe00" + "\u200b" * 1_000_000 + "x",
    # Half a million selectors, each with a zero-width character after it, which the run takes in.
    "a run with a character between each selector": "\ufe00\u200b" * 500_000,
    # 200,000 runs of one selector each, every one tried as the start of a run.
    "many lone selectors": "\ufe00\u200b\u200b\u200b\u200bx" * 200_000,
    "a megabyte of plain selectors": "\ufe0e" * 1_000_000,
    "a megabyte of selectors from U+E0100": "\U000e0100" * 1_000_000,
}


@pytest.mark.parametrize("text", SELECTOR_WORST_CASES.values(), ids=SELECTOR_WORST_CASES)
def test_a_megabyte_of_selectors_and_zero_width_characters_is_read_once(text: str) -> None:
    started = time.process_time()
    invisible_runs(text)
    assert time.process_time() - started < LIMIT_SECONDS


def test_a_long_line_in_a_heads_file_is_read_once() -> None:
    # Each part of the pattern has a fixed length, so a long line fails within a few characters.
    for line in ("1" * 1_000_000, "1 " + "a" * 1_000_000, "9" * 18 + " " + "f" * 64 + "0" * 1_000_000):
        started = time.process_time()
        assert _HEAD.fullmatch(line) is None
        assert time.process_time() - started < LIMIT_SECONDS


# Added after 0.17.0's branch was cut: the intent labels' notices, a JSON-LD value that's only an address, and the
# patterns strip uses to join the pieces of hidden text

NOTICE_WORST_CASES = {
    "a notice's words, then a megabyte of a name with no dot": ("originally published on " + "a" * 1_000_000, False),
    "a notice's words again and again with no address": ("first appeared at " * 55_000, False),
    "an address of half a million dots": ("first published at a" + ".a" * 500_000 + ".", True),
    "crawling again and again with no word forbidding it": ("crawling " * 110_000, False),
    "never used for, again and again, with no model": ("never used for " * 66_000, False),
    "(c), then a megabyte of spaces with no year": ("(c)" + " " * 1_000_000, False),
    "copyright again and again with no year": ("copyright " * 100_000, False),
    "without prior express again and again": ("without prior express " * 45_000, False),
}


@pytest.mark.parametrize(("text", "notice"), NOTICE_WORST_CASES.values(), ids=NOTICE_WORST_CASES)
def test_a_megabyte_built_to_almost_be_a_notice_is_read_once(text: str, notice: bool) -> None:
    started = time.process_time()
    assert _is_notice(text) is notice
    assert time.process_time() - started < LIMIT_SECONDS


@pytest.mark.parametrize(
    "value",
    ["//" + "a" * 1_000_000 + " ", "/" * 1_000_000 + " ", "http:" + "/" * 1_000_000 + " "],
    ids=["an address then a space", "slashes then a space", "http: then slashes"],
)
def test_a_json_ld_value_that_almost_is_an_address_is_read_once(value: str) -> None:
    started = time.process_time()
    assert SCAN_MODULE._JSON_LD_ADDRESS.fullmatch(value) is None
    assert time.process_time() - started < LIMIT_SECONDS


@pytest.mark.parametrize(
    "markdown",
    ["<a" + "b" * 1_000_000, "<a" * 500_000, "<a b " * 200_000, "</a" * 333_333],
    ids=["a tag never closed", "tag starts", "tag starts between words", "closing tag starts"],
)
def test_joining_hidden_pieces_reads_a_megabyte_of_tag_starts_once(markdown: str) -> None:
    started = time.process_time()
    letters, offsets = _letters(markdown)
    assert time.process_time() - started < LIMIT_SECONDS
    assert len(letters) == len(offsets) > 0


def test_a_line_of_bare_punctuation_is_read_once() -> None:
    for line in ("." * 1_000_000 + "x", ".,;:!?" * 166_666 + "x"):
        started = time.process_time()
        assert _BARE_PUNCTUATION.fullmatch(line) is None
        assert time.process_time() - started < LIMIT_SECONDS


# Refreshes

OLD_REFRESH = re.compile(r"\s*([0-9]*)[0-9.]*\s*[;,\s]\s*\S")
REFRESH_PIECES = ["0", "5", "12", ".", ";", ",", " ", "u", "url=/a"]


def _refreshes(content: str) -> bool:
    return (
        SCAN_MODULE.Signal.REFRESH
        in SCAN_MODULE.scan_markup(f'<meta http-equiv="refresh" content="{content}">').needs_browser
    )


@pytest.mark.parametrize(
    "content", ["1" * 400_000, "1" + "." * 400_000, "0" + " ;" * 200_000], ids=["digits", "dots", "marks"]
)
def test_a_long_refresh_is_read_once(content: str) -> None:
    # The digits had two ways to match, so a page of 40,000 of them took 8 seconds.
    started = time.process_time()
    _refreshes(content)
    assert time.process_time() - started < LIMIT_SECONDS


@given(st.lists(st.sampled_from(REFRESH_PIECES), max_size=10).map("".join))
def test_a_refresh_is_read_as_before(content: str) -> None:
    old = OLD_REFRESH.match(" ".join(content.split()))
    assert _refreshes(content) == (old is not None and int(old.group(1) or 0) <= 5)


# Selectors


@pytest.mark.parametrize("opening", ["[", "[a", "['", '["a'])
def test_a_selector_of_openings_is_read_once(opening: str) -> None:
    # Each bracket looked for the one that closes it, to the selector's end. Without a doctype, a browser takes classes
    # in any case, so the check of what it matches reads every selector.
    started = time.process_time()
    SCAN_MODULE.scan_markup(f"<style>.a {opening * 200_000} {{ color: red }}</style><p class=a>Rye.</p>")
    assert time.process_time() - started < LIMIT_SECONDS


def test_a_rule_of_many_selectors_and_custom_properties_is_kept_once() -> None:
    selectors = ",".join([".loaf"] * 1200)
    properties = "".join(f"--bread{index}:red;color:red;" for index in range(1200))
    tracemalloc.start()
    try:
        SCAN_MODULE.scan_markup(f"<style>{selectors}{{{properties}}}</style>")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 10_000_000, peak
