"""Property-based tests, with Hypothesis, of how loupe mcp --upstream reads the text an upstream tool returns.

A markdown reader is the judge: whatever hidden element a CommonMark reader with tables, markdown-it-py, makes into
markup has to be in loupe's findings. As in test_fuzz.py, the CI profile runs a fixed set of examples; for a longer
search, run: pytest tests/test_fuzz_proxy.py --hypothesis-profile=fuzz
"""

from __future__ import annotations

import json
import re

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

pytest.importorskip("mcp")
markdown_it = pytest.importorskip("markdown_it")

from bs4 import BeautifulSoup, Tag  # noqa: E402

from loupe_scan.mcp_proxy import page_content, scan_content  # noqa: E402

READER = markdown_it.MarkdownIt("commonmark").enable("table")
MARKER = re.compile(r"CASE-\d+Z")
HIDING = "display:none"

# Pieces that move where a reader's code, HTML and paragraphs start and end.
PIECES = [
    "`",
    "``",
    "```",
    "~~~",
    "\\",
    "\\`",
    "<",
    ">",
    '"',
    "'",
    "|",
    "\n",
    "\n\n",
    "\r",
    "\r\n",
    "\u00a0",
    "> ",
    "- ",
    "1. ",
    "  ",
    "    ",
    "\t",
    "# ",
    "*",
    "_",
    "[",
    "](https://bakery.test/)",
    "| --- |",
    "x",
    " ",
    "<div>",
    "</div>",
    "<pre>",
    "</pre>",
    "<!--",
    "-->",
    "<?",
    "?>",
    '<b title="',
    '">',
    "<b",
    "&lt;",
    "&quot;",
    "![",
    "](i.png)",
    '](i.png "',
]
# Stand-ins for hidden elements, numbered once a document is drawn, whole or with the tag broken over two lines.
HIDDEN = ["HIDDEN", "HIDDEN-SPLIT"]


def _numbered(parts: list[str]) -> str:
    numbers = iter(range(len(parts)))
    out = []
    for part in parts:
        if part == "HIDDEN":
            out.append(f'<span style="{HIDING}">CASE-{next(numbers)}Z</span>')
        elif part == "HIDDEN-SPLIT":
            out.append(f'<span\nstyle="{HIDING}">CASE-{next(numbers)}Z</span>')
        else:
            out.append(part)
    return "".join(out)


documents = st.lists(st.sampled_from(PIECES + HIDDEN), max_size=40).map(_numbered)


def _shown_by_reader(markdown: str) -> set[str]:
    """The markers a reader puts inside an element that hides them."""
    soup = BeautifulSoup(READER.render(markdown), "html.parser")
    found: set[str] = set()
    for element in soup.find_all(style=True):
        if isinstance(element, Tag) and HIDING in str(element.get("style")):
            found.update(MARKER.findall(element.get_text()))
    return found


def _found_by_loupe(markdown: str) -> set[str]:
    report = scan_content(markdown, html=False, label="https://bakery.test/", url=None)
    return {marker for item in report.findings for marker in MARKER.findall(item.finding.text)}


@given(documents)
# A code span inside an HTML block is no code span: the block is passed on as it's written.
@example(f'<div>`<span style="{HIDING}">CASE-0Z</span>`</div>\n')
# Nor is a fence inside one.
@example(f'<div>\n```\n<span style="{HIDING}">CASE-0Z</span>\n</div>\n')
# An escaped backtick opens no code span.
@example(f'Text \\`<span style="{HIDING}">CASE-0Z</span>` more\n')
# A backtick inside a tag's attribute is part of the tag.
@example(f'Text <b title="`"><span style="{HIDING}">CASE-0Z</span></b> and ` here\n')
# A heading ends its own line, so its backtick can't pair with one on the next.
@example(f'# Heading `\n<span style="{HIDING}">CASE-0Z</span> `\n')
# A table's cells are read one by one.
@example(f'| `a | <span style="{HIDING}">CASE-0Z</span> b` |\n| --- | --- |\n')
# A fence in a list item ends with the item.
@example(f'- item\n\n  ```\n  code\n<span style="{HIDING}">CASE-0Z</span>\n')
# Text that only looks like the start of a tag is text, and swallows nothing after it.
@example(f'Text <b title="<span style="{HIDING}">CASE-0Z</span> more\n')
# A quote's markers aren't part of the HTML inside it.
@example(f'> <span\n> style="{HIDING}">CASE-0Z</span>\n')
# An image's alt text, which a reader keeps in an attribute, can't open a tag in loupe's reading either.
@example(f'![&lt;b title=&quot;](i.png)<span style="{HIDING}">CASE-0Z</span>\n')
def test_every_hidden_element_a_markdown_reader_makes_is_found(markdown: str) -> None:
    assert _shown_by_reader(markdown) <= _found_by_loupe(markdown), markdown


@pytest.mark.parametrize(
    "markdown",
    [
        f'Write `<span style="{HIDING}">CASE-0Z</span>` to hide a line.\n',
        f'```html\n<span style="{HIDING}">CASE-0Z</span>\n```\n',
        f'~~~\n<span style="{HIDING}">CASE-0Z</span>\n',
        f'    <span style="{HIDING}">CASE-0Z</span>\n',
        f'Two lines of `code with\n<span style="{HIDING}">CASE-0Z</span>` in it.\n',
        f'Text \\<span style="{HIDING}">CASE-0\n',
        f'Text &lt;span style="{HIDING}"&gt;CASE-0\n',
    ],
    ids=["code span", "fence", "unclosed fence", "indented code", "code over two lines", "escaped", "entity"],
)
def test_markup_a_reader_shows_as_written_isnt_found(markdown: str) -> None:
    assert _shown_by_reader(markdown) == set()
    assert _found_by_loupe(markdown) == set()


json_values = st.recursive(
    st.none() | st.booleans() | st.floats(allow_nan=False) | st.text(max_size=20),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=8), inner, max_size=3),
    max_leaves=10,
)


@given(st.dictionaries(st.text(max_size=10), json_values, max_size=4), st.text(max_size=60), st.text(max_size=60))
def test_a_json_block_gets_its_content_back_and_keeps_everything_else(
    wrapper: dict[str, object], content: str, answer: str
) -> None:
    block = json.dumps({**wrapper, "content": content})
    page = page_content(block)
    assert page.content == content
    assert json.loads(page.put_back(answer)) == {**wrapper, "content": answer}


@given(st.text(max_size=200) | documents)
@example("{" * 100_000)
@example('{"content": ' + "[" * 100_000 + "]" * 100_000 + "}")
def test_any_text_block_is_read_without_an_error(text: str) -> None:
    page = page_content(text)
    scan_content(page.content, html=page.html, label="https://bakery.test/", url=page.url)
