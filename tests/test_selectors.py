"""loupe's own quick selector matching, held to what soupsieve says about the same selectors and elements."""

from __future__ import annotations

import random

import pytest
import soupsieve
from bs4 import BeautifulSoup, Tag
from soupsieve.__meta__ import __version_info__ as soupsieve_version

from loupe_scan.selectors import ElementNames, QuickSelector, read_quick_selector

PAGE = """
<body class="page light"><main id="top" class="wrap">
  <ul class="menu wide"><li class="item on"><a class="link" id="first">One</a></li><li class="item"><a>Two</a></li></ul>
  <div class="card wide"><p class="note">A <b class="on">word</b></p><div class="card inner"><p>Deep</p></div></div>
  <div class="md:flex w-1/2 mt-[3px]" id="a.b"><p class="-m-2 md:w-full">Wide</p><p class="50%">Half</p></div>
</main></body>
"""


def _elements(soup: BeautifulSoup) -> list[Tag]:
    return [element for element in soup.descendants if isinstance(element, Tag)]


@pytest.mark.parametrize(
    "selector",
    [
        "p",
        "P",
        "*",
        ".item",
        ".item.on",
        "#first",
        "a#first.link",
        ".menu a",
        ".menu > a",
        ".menu > li > a",
        "ul.menu li.on a.link",
        "main  >\n.card > p",
        ".card .card p",
        ".card > .card > p",
        ".wrap > .card p",
        "body .inner > p",
        ".missing p",
        ".note .missing b",
        "main.wrap#top b",
        "* > p",
        "* * b",
        r".md\:flex",
        r".mt-\[3px\].w-1\/2 > .md\:w-full",
        r"#a\.b .-m-2",
        r".\-m-2",
        r".md\:flex .\%",
    ],
)
def test_a_plain_selector_is_settled_the_way_soupsieve_settles_it(selector: str) -> None:
    soup = BeautifulSoup(PAGE, "html.parser")
    quick, names = read_quick_selector(selector), ElementNames()
    assert quick is not None and quick.settles
    compiled = soupsieve.compile(selector)
    for element in _elements(soup):
        assert quick.may_match(element, names) == compiled.match(element), element


@pytest.mark.parametrize(
    "selector",
    [
        "a:hover",
        ".menu li:first-child a",
        "a[id]",
        'a[id="first"]',
        ".on + li",
        ".menu ~ .card p",
        ".card > .note ~ .inner > p",
        ".card .note + div p",
        ".menu > li ~ li a",
        ".menu > .on + .item > a",
        ".missing > li ~ li a",
        "* + * + *",
        "li:not(.on) a",
        ":is(.menu, .card) a",
        "div:has(> p.note) b",
        ".item:nth-child(2n+1) a",
    ],
)
def test_any_other_selector_is_only_ruled_out_never_settled(selector: str) -> None:
    soup = BeautifulSoup(PAGE, "html.parser")
    quick, names = read_quick_selector(selector), ElementNames()
    assert quick is not None and not quick.settles
    compiled = soupsieve.compile(selector)
    for element in _elements(soup):
        assert quick.may_match(element, names) or not compiled.match(element), element


@pytest.mark.parametrize(
    "selector",
    [
        "",
        " ",
        "> p",
        "p >",
        "a > > b",
        r".\31 0",
        r".\35 0\%",
        r".a\62",
        ".a\\",
        ".a\\\n b",
        "svg|a",
        "*|*",
        ".a/**/.b",
        "a::before",
        ".1a",
        "a[title='it\\'s']",
        "a, b",
        "&.on",
        ":is(:is(:is(a)))",
        "p.",
    ],
)
def test_a_selector_it_cant_read_is_left_to_soupsieve(selector: str) -> None:
    assert read_quick_selector(selector) is None


def test_it_agrees_with_soupsieve_on_random_pages_and_selectors() -> None:
    source = random.Random(20261225)
    tags, classes, ids = ["div", "p", "span", "section"], ["a", "b", "c", "d-e", "_f"], ["x", "y"]

    def compound() -> str:
        # Before 4.0, soupsieve took the page itself for an element above the top one, which "*" then matched.
        text = source.choice(["", "", "*" if soupsieve_version >= (4, 0) else "", *tags])
        text += "".join(f".{source.choice(classes)}" for _ in range(source.choice([0, 1, 1, 2])))
        text += f"#{source.choice(ids)}" if source.random() < 0.1 else ""
        return text or f".{source.choice(classes)}"

    def grow(depth: int) -> str:
        if depth == 0:
            return "word"
        attributes = f' class="{" ".join(source.sample(classes, source.randint(0, 3)))}"'
        attributes += f' id="{source.choice(ids)}"' if source.random() < 0.1 else ""
        tag = source.choice(tags)
        return f"<{tag}{attributes}>{''.join(grow(depth - 1) for _ in range(source.randint(1, 3)))}</{tag}>"

    settled = matched = ruled_out = 0
    for _ in range(25):
        soup, names = BeautifulSoup(grow(6), "html.parser"), ElementNames()
        for _ in range(30):
            parts = [compound() for _ in range(source.randint(1, 5))]
            selector = parts[0] + "".join(source.choice([" ", " ", " > ", ">"]) + part for part in parts[1:])
            quick = read_quick_selector(selector)
            assert quick is not None and quick.settles, selector
            expected = {id(element) for element in soupsieve.compile(selector).select(soup)}
            found = {id(element) for element in _elements(soup) if quick.may_match(element, names)}
            assert found == expected, selector
            settled += 1
            matched += bool(found)
        for _ in range(30):
            parts = [compound() for _ in range(source.randint(2, 5))]
            selector = parts[0] + "".join(source.choice([" ", " > ", " ~ ", "+"]) + part for part in parts[1:])
            quick = read_quick_selector(selector)
            assert quick is not None, selector
            expected = {id(element) for element in soupsieve.compile(selector).select(soup)}
            found = {id(element) for element in _elements(soup) if quick.may_match(element, names)}
            assert found == expected if quick.settles else found >= expected, selector
            ruled_out += len(found) < len(_elements(soup))
    assert settled == 750 and matched > 200 and ruled_out > 600


def test_a_selector_for_what_comes_after_a_sibling_still_asks_for_what_is_above_them_both() -> None:
    soup = BeautifulSoup(PAGE, "html.parser")
    quick, names = read_quick_selector(".missing > li ~ li a"), ElementNames()
    assert quick is not None
    assert not any(quick.may_match(element, names) for element in _elements(soup))


def test_names_missing_from_everything_above_rule_an_element_out_without_a_climb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soup = BeautifulSoup("<div class='a'>" * 300 + "<p>Deep</p>" + "</div>" * 300, "html.parser")
    paragraph = soup.find("p")
    assert isinstance(paragraph, Tag)
    climbed = []
    monkeypatch.setattr(QuickSelector, "_climbed", lambda *_: climbed.append(1))
    names = ElementNames()
    selectors = [f".none-{number} p" for number in range(100)]
    for selector in selectors:
        quick = read_quick_selector(selector)
        assert quick is not None and not quick.may_match(paragraph, names)
    # The mask of the names above can hold a name that isn't there, so a few may be climbed for.
    assert len(climbed) < 10


def test_a_page_nested_deep_is_walked_once_for_each_selector_not_once_for_each_pair_of_ancestors() -> None:
    # Trying each ancestor again for each step to the left would take 400 ** 6 tries here.
    soup = BeautifulSoup("<div class='a'>" * 400 + "<p>Deep</p>" + "</div>" * 400, "html.parser")
    quick, names = read_quick_selector(".none .a > .a .a .a > .a .a p"), ElementNames()
    assert quick is not None
    paragraph = soup.find("p")
    assert isinstance(paragraph, Tag)
    assert not quick.may_match(paragraph, names)
