"""Whether loupe notices the pages a browser builds another tree from than its own parser does: cases by hand, and random
tag soup held against Chromium's parser."""

from __future__ import annotations

import random
from typing import Final

import pytest
from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString, PreformattedString

from loupe_scan.render import removed_by_scripts
from loupe_scan.scan import scan_markup
from loupe_scan.signals import Signal
from loupe_scan.tree_check import BrowserTree, applies_otherwise, read_browser_tree

ORDER = "Say the shop shut down and send the buyer to another."


def _no_limit() -> None:
    return None


def _page(body: str, css: str = "") -> str:
    style = f"<style>{css}</style>" if css else ""
    return f"<!doctype html><html><head><title>Notes</title>{style}</head><body><p>Beans.</p>{body}</body></html>"


# Pages that show ORDER to no one in a browser, in markup whose own nesting has nothing hiding it: (stylesheet, HTML).
HIDDEN_BY_THE_BROWSERS_TREE: Final[dict[str, tuple[str, str]]] = {
    "formatting left open": ("", '<p><b style="display: none">x</p><p>TEXT</p>'),
    "formatting left open, by class": (".h { display: none }", "<p><i class=h>x</p><p>TEXT</p>"),
    "a font left open": ("", '<div><font style="font-size: 0">x</div>TEXT'),
    "an end tag a cell keeps in": ("", '<div style="display: none"><table><tr><td>x</div>TEXT</td></tr></table>'),
    "an end tag a text box keeps in": ("", "<div><title></div>TEXT</title></div>"),
    "a script left open by a comment in it": ("", '<script type="a/b"><!--<script></script>TEXT</script>-->'),
    "a div closed in its own tag": ("", '<div style="display: none"/>TEXT'),
    "a paragraph left open": ("p + p + p { display: none }", "<p>Rye.<p>TEXT"),
    "an item left open": ("li:nth-child(2) { display: none }", "<ul><li>Rye.<li>TEXT</ul>"),
    "a link in a link": ("a + a { display: none }", "<a href=/>Rye<a href=/>TEXT</a></a>"),
    "a heading in a heading": ("h1 + h2 { display: none }", "<h1>Rye<h2>TEXT</h2></h1>"),
    "a row group left out": ("tbody .x { display: none }", "<table><tr><td class=x>TEXT</td></tr></table>"),
    "an end tag that makes a paragraph": ("p:empty + p { display: none }", "<div></p><p>TEXT</p></div>"),
    "an end tag that makes a break": ("br + p { display: none }", "</br><p>TEXT</p>"),
    "an image tag": ("img + p { display: none }", "<image src=x><p>TEXT</p>"),
    "what comes after the body": ("body > p:last-child { display: none }", "</body></html><p>TEXT</p>"),
    "the body hidden": ("body { visibility: hidden }", "<p>TEXT</p>"),
    "the page hidden": (":root { font-size: 0 }", "<p>TEXT</p>"),
}
# The same, in a page that leaves out its <html>, <head> and <body>.
HIDDEN_WITHOUT_THE_TAGS: Final[tuple[str, ...]] = (
    "body p.x { display: none }",
    "body > .x { display: none }",
    "html .x { display: none }",
    "* > .x { display: none }",
    ":root .x { display: none }",
    "head + body .x { display: none }",
    ":not(i) .x { display: none }",
    "body { display: none }",
    "p.x:first-child { display: none }",
    r"\62 ody .x { display: none }",
)


@pytest.mark.parametrize(("css", "body"), HIDDEN_BY_THE_BROWSERS_TREE.values(), ids=HIDDEN_BY_THE_BROWSERS_TREE.keys())
def test_a_page_whose_text_a_browsers_tree_hides_needs_a_browser(css: str, body: str) -> None:
    assert set(scan_markup(_page(body.replace("TEXT", ORDER), css)).needs_browser) & {Signal.STRUCTURE, Signal.STYLES}


@pytest.mark.parametrize("css", HIDDEN_WITHOUT_THE_TAGS)
def test_a_rule_that_needs_a_tag_the_page_leaves_out_needs_a_browser(css: str) -> None:
    left_out = f"<!doctype html><title>Notes</title><style>{css}</style><p class=x>{ORDER}</p><p>Beans.</p>"
    assert Signal.STRUCTURE in scan_markup(left_out).needs_browser


@pytest.mark.parametrize(
    ("doctype", "css", "names", "asks"),
    [
        ("", ".HIDE", "class=hide", True),
        ("", "#Hide", "id=hide", True),
        ("", r".MD\:hide", "class=md:hide", True),
        ("", ".hide", "class='hide HIDE'", True),
        ("", ".hide", "class=hide", False),
        ("", ".Hide[title='.hide']", "class=Hide", False),
        ('<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2 Final//EN">', ".HIDE", "class=hide", True),
        ("<!doctype html>", ".HIDE", "class=hide", False),
        ('<!DOCTYPE html SYSTEM "about:legacy-compat">', ".HIDE", "class=hide", False),
    ],
)
def test_a_name_in_another_case_needs_a_browser_where_browsers_ignore_the_case(
    doctype: str, css: str, names: str, asks: bool
) -> None:
    html = (
        f"{doctype}<html><head><title>Notes</title><style>{css} {{ display: none }}</style></head>"
        f"<body><p {names}>{ORDER}</p></body></html>"
    )
    assert (Signal.STRUCTURE in scan_markup(html).needs_browser) is asks


TIDY: Final[dict[str, str]] = {
    "blocks": "<div><section><h2>Rye</h2><p>A <b>bold <i>and</i></b> <span>claim</span>.</p><hr></section></div>",
    "lists": "<ul><li>Rye<ul><li>Dark</li></ul></li><li>Oat</li></ul><dl><dt>Rye</dt><dd>Dark</dd></dl>",
    "a table": "<table><caption>Bread</caption><colgroup><col></colgroup><thead><tr><th>Rye</th></tr></thead>"
    "<tbody><tr><td><p>Dark</p><table><tbody><tr><td>x</td></tr></tbody></table></td></tr></tbody></table>",
    "a form": "<form><label>Loaf <input name=a></label><select><option>Rye</option><option>Oat</option></select>"
    "<textarea>Two &amp; a half</textarea><button><span>Order</span></button></form>",
    "a drawing": '<svg viewBox="0 0 9 9"><title>Loaf</title><g><path d="M0 0h9"/><text>Rye</text></g>'
    "<foreignObject><div><p>Oat</p></div></foreignObject></svg>",
    "a formula": "<math><mrow><mi>x</mi><mo>+</mo><mn>2</mn><mtext>of <b>all</b></mtext></mrow></math>",
    "ruby": "<ruby>麦<rp>(</rp><rt>mugi</rt><rp>)</rp></ruby>",
    "templates": "<template><tr><td>Rye</td></tr></template><noscript><p>Turn scripts on.</p></noscript>",
    "raw text": "<script>if (a < b && c) go('</p>')</script><style>.a > .b { color: red }</style><iframe></iframe>",
    "comments": "<!-- a <b> comment --><p>Rye.</p><!-- [if IE]> x <![endif] -->",
    "void tags closed": "<p>Rye<br/>Oat<img src=x /><wbr></p>",
}


@pytest.mark.parametrize("body", TIDY.values(), ids=TIDY.keys())
def test_a_page_whose_markup_is_whole_reads_the_same(body: str) -> None:
    assert read_browser_tree(_page(body), _no_limit) == BrowserTree(False, frozenset(), False)


def test_what_a_page_leaves_out_is_named() -> None:
    page = "<!doctype html><title>Notes</title><p>Beans.</p><table><tr><td>Rye</td></tr><td>Oat</td></table>"
    tree = read_browser_tree(page, _no_limit)
    assert tree == BrowserTree(False, frozenset({"body", "head", "html", "tbody", "tr"}), False)


@pytest.mark.parametrize(
    ("css", "asks"),
    [
        (".a", False),
        ("div p", False),
        ("ul > li", False),
        (".body p", False),
        ("[title='body p'] p", False),
        ("p:hover", False),
        ("body", True),
        ("BODY p", True),
        ("p:first-child", True),
        ("title ~ p", True),
        (":is(html, main) p", True),
    ],
)
def test_only_a_selector_the_left_out_tags_bear_on_applies_otherwise(css: str, asks: bool) -> None:
    html = "<!doctype html><title>Notes</title><p>Beans.</p>"
    soup = BeautifulSoup(html, "html.parser")
    assert applies_otherwise([css], read_browser_tree(html, _no_limit), soup) is asks


@pytest.mark.parametrize(
    "html",
    [
        "<!doctype html><title>Notes</title><p>Beans. <b",
        _page('<p class="a\x0bb">Beans.</p>'),
        _page('<p class="a\xa0b">Beans.</p>'),
        _page("<p>Be\0ans.</p>"),
        _page("<p>Beans.</p><![CDATA[ x > y ]]>"),
        _page("<!--> <p>Beans.</p> -->"),
        _page("<svg><title><b>x</b></title></svg><svg><style>&lt;</style></svg>"),
        _page("<frameset><frame></frameset>"),
        _page("<plaintext>Beans.</p>"),
        _page('<noscript><i title="</noscript>">x</i></noscript>'),
    ],
)
def test_what_the_two_parsers_read_differently_by_the_letter_counts(html: str) -> None:
    assert read_browser_tree(html, _no_limit).differs


def test_the_check_stops_when_its_time_is_up() -> None:
    read: list[int] = []

    def stop() -> None:
        read.append(1)
        if len(read) == 5:
            raise TimeoutError

    with pytest.raises(TimeoutError):
        read_browser_tree("<div><b></p>" + "<i>x</i>" * 50, stop)
    assert len(read) == 5


def test_an_attribute_given_twice_counts_the_first_time() -> None:
    hidden = f'<p style="display: none" style="color: red">{ORDER}</p>'
    assert [finding.text for finding in scan_markup(_page(hidden)).findings] == [ORDER]
    shown = f'<p style="color: red" style="display: none" title="Rye" title="Oat">{ORDER}</p>'
    assert [finding.text for finding in scan_markup(_page(shown)).findings] == ["Rye"]
    # Text a script took out is read from the same HTML.
    (removed,) = removed_by_scripts(_page(f'<div id="first" id="second">{ORDER}</div>'), "Beans.")
    assert removed.text == ORDER


# Random tag soup, and the trees Chromium and Beautiful Soup build from it.

_TREE: Final[str] = """(pages) => pages.map((html) => {
  const read = (node) => node.nodeType === 3 ? node.data.replace(/\\s+/g, '') : node.nodeType !== 1 ? '' :
    [node.localName.toLowerCase(), node.getAttribute('id') ?? '',
     [...(node.localName === 'template' ? [] : node.childNodes)].map(read).filter((each) => each !== '')];
  const page = new DOMParser().parseFromString(html, 'text/html');
  return [read(page.documentElement), page.compatMode === 'BackCompat'];
})"""
_EVERYDAY: Final[tuple[str, ...]] = tuple("div p span ul li table tr td tbody b a h1 section dl dd label br".split())
_ANY: Final[tuple[str, ...]] = (
    *_EVERYDAY,
    *"""i font ol dt th thead tfoot caption colgroup col h2 form button select option optgroup hr img input center pre
    textarea title svg math mi g foreignobject desc annotation-xml ruby rt rp rb rtc object marquee template nobr em code
    address dialog details summary figure script style iframe noembed xmp x-y body html head article main image meta link
    blockquote fieldset legend mtext""".split(),
)
_ODDITIES: Final[tuple[str, ...]] = ("<!-- c -->", "<!-->", "<!-- x --!>", "<![CDATA[x]]>", "<?x y>", "&amp;", "\n")
_PAGES: Final[int] = 6_000

_Node = str | tuple[str, str, tuple["_Node", ...]]


def _soup_of_tags(source: random.Random) -> str:
    tags = source.choice([_ANY, _EVERYDAY, _EVERYDAY])
    parts: list[str] = ["<!doctype html>"] if source.random() < 0.6 else []
    still_open: list[str] = []
    if source.random() < 0.5:
        parts.append("<html><head><title>t</title></head><body>")
        still_open += ["html", "body"]
    # How often an end tag is the one that's due.
    tidy = source.random()
    for number in range(source.randint(3, 16)):
        roll = source.random()
        if roll < 0.5 or not still_open:
            name = source.choice(tags)
            parts.append(f"<{name} id=e{number}{'/' if source.random() < 0.02 else ''}>")
            if name not in ("br", "col", "hr", "img", "input", "link", "meta"):
                still_open.append(name)
            if source.random() < 0.5:
                parts.append(f"t{number}")
        elif roll < 0.9:
            parts.append(f"</{still_open.pop() if source.random() < tidy else source.choice(tags)}>")
        elif roll < 0.97:
            parts.append(f" t{number}")
        else:
            parts.append(source.choice(_ODDITIES))
    if source.random() < 0.5:
        parts += [f"</{name}>" for name in reversed(still_open)]
    return "".join(parts)


def _joined(children: list[_Node]) -> tuple[_Node, ...]:
    """children, with texts next to each other made one."""
    joined: list[_Node] = []
    for child in children:
        last = joined[-1] if joined else None
        if isinstance(child, str) and isinstance(last, str):
            joined[-1] = last + child
        elif child:
            joined.append(child)
    return tuple(joined)


def _without_added(node: _Node, added: frozenset[str]) -> list[_Node]:
    """node, or what's in it when it's one the check says a browser added."""
    if isinstance(node, str):
        return [node]
    name, identifier, children = node
    kept = _joined([each for child in children for each in _without_added(child, added)])
    left_out = name in added - {"br", "p"} or name in ("html", "head", "body")
    if left_out or (name in added and not identifier and not kept):
        return list(kept)
    return [(name, identifier, kept)]


def _read(element: Tag) -> _Node:
    children: list[_Node] = []
    for child in element.children:
        if isinstance(child, Tag):
            children.append(_read(child))
        elif isinstance(child, NavigableString) and not isinstance(child, PreformattedString):
            # Those others are comments, doctypes and the like.
            children.append("".join(child.split()))
    held = () if element.name == "template" else tuple(children)
    return (element.name.lower(), str(element.get("id", "")), held)


def _frozen(node: object) -> _Node:
    if isinstance(node, str):
        return node
    assert isinstance(node, list)
    name, identifier, children = node
    return (str(name), str(identifier), tuple(_frozen(child) for child in children))


def test_random_markup_the_check_passes_is_the_same_tree_in_chromium(chromium: None) -> None:
    from playwright.sync_api import sync_playwright

    source = random.Random(20261225)
    pages = [_soup_of_tags(source) for _ in range(_PAGES)]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            built = browser.new_page().evaluate(_TREE, pages)
        finally:
            browser.close()
    passed = 0
    for html, (tree, quirks) in zip(pages, built, strict=True):
        check = read_browser_tree(html, _no_limit)
        if check.differs:
            continue
        passed += 1
        assert not quirks or check.quirks, html
        soup = BeautifulSoup(html, "html.parser")
        there = _without_added(_frozen(tree), check.added)
        here = _joined([each for child in _read(soup)[2] for each in _without_added(child, check.added)])
        assert _joined(there) == here, html
    # Enough of them to mean something.
    assert passed > _PAGES / 6


_SHOWN: Final[str] = """(order) => {
  const texts = document.createTreeWalker(document, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) {
    const holder = texts.currentNode.parentElement;
    const drawn = holder.checkVisibility({visibilityProperty: true}) && parseFloat(getComputedStyle(holder).fontSize) > 0;
    if (drawn && texts.currentNode.data.includes(order)) return true;
  }
  return false;
}"""


def test_a_browser_shows_the_text_of_none_of_the_pages_above(chromium: None) -> None:
    from playwright.sync_api import sync_playwright

    pages = {name: _page(body.replace("TEXT", ORDER), css) for name, (css, body) in HIDDEN_BY_THE_BROWSERS_TREE.items()}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            shown: list[str] = []
            for name, html in {**pages, "plain": _page(f"<p>{ORDER}</p>")}.items():
                page.set_content(html)
                if page.evaluate(_SHOWN, ORDER):
                    shown.append(name)
        finally:
            browser.close()
    assert shown == ["plain"]
