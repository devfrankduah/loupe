"""Random selectors, read by loupe's markup scan and by Chromium: where the two match other elements, loupe has to ask
for a browser, or a page could write a rule that uncovers hidden text for loupe alone."""

from __future__ import annotations

import random
import warnings
from typing import Final

import pytest

from loupe_scan.scan import scan_markup

playwright_api = pytest.importorskip("playwright.sync_api", reason="needs the render extra")

SELECTORS: Final[int] = 1_500
TAGS: Final = ("p", "P", "b", "li", "span", "td", "section", "*", "x-foo", "ul", "input", "*|p", "svg|p", "\\70")
CLASSES: Final = (".x", ".y", ".X", ".md\\:a", ".x.y", ".1a", ".\\78")
ATTRIBUTES: Final = ("class", "CLASS", "lang", "align", "data-a", "data-A", "title", "type", "*|align", "|align", "id")
OPERATORS: Final = ("=", "~=", "|=", "^=", "$=", "*=", "!=", " = ")
VALUES: Final = ("x", "'x'", "''", "left", "LEFT", "fr", "B", "'b c'", "'a-b'", "text", "3", "\\78")
FLAGS: Final = ("", "", "", " i", " s", "i")
PSEUDO_CLASSES: Final = tuple(
    """:active :any-link :checked :default :defined :dir(ltr) :disabled :empty :enabled :first-child :focus :hover :host
    :in-range :indeterminate :invalid :is(,p) :lang('') :lang('fr') :lang(*-CA) :lang(fr) :lang(fr,en) :last-child
    :last-of-type :link :local-link :matches(p) :not() :not(p) :nth-child(2) :nth-child(2n+1) :nth-child(ODD)
    :nth-child(-n+3) :nth-last-child(2) :nth-of-type(2) :only-child :only-of-type :optional :out-of-range :past
    :placeholder-shown :playing :paused :read-only :read-write :required :root :scope :target :unknown :user-invalid
    :valid :visited :where(.x) :-webkit-any(p) :-soup-contains(garden) :contains(garden) :-soup-contains-own(garden)
    """.split()
)
COMBINATORS: Final = (" ", " ", " > ", ">", " + ", "~", "  ", "\n", " /**/ ", "/**/", "||")


def _page() -> str:
    """A page of elements that differ in what selectors ask about, each with a text of its own."""
    count = 0

    def element(tag: str, attributes: str = "", inside: str = "") -> str:
        nonlocal count
        count += 1
        return f"<{tag} id=e{count} {attributes}>Row {count} of the garden is watered.{inside}</{tag}>"

    given = ("", "class=x", "class='x y'", "class=X", "lang=fr", "lang=fr-CA", "lang=''", "align=left", "data-a=B")
    more = ("data-a='b c'", "data-a=''", "title='a-b'", "type=A", "class='md:a'", "class='1a'", "dir=ltr")
    parts = [element("p", attributes) for attributes in (*given, *more)]
    parts.append(element("section", "class=x", element("b", "class=y") + element("b", "", element("i", "class=x"))))
    parts.append(f"<ul>{element('li')}{element('li', 'class=x')}{element('li', 'value=3')}</ul>")
    fields = ("type=TEXT", "type=checkbox checked", "type=radio name=r", "required", "disabled", "readonly")
    numbers = ("type=number min=1 max=3 value=7", "placeholder=a")
    parts.append(f"<form>{''.join(f'<input {field}>' + element('span') for field in (*fields, *numbers))}</form>")
    parts.append(f"<table><tbody><tr>{element('td')}{element('td', 'align=RIGHT class=x')}</tr></tbody></table>")
    parts.append(f"<x-foo>{element('p')}</x-foo><i></i>{element('p')}<i> </i>{element('p', 'class=y')}")
    return f"<!doctype html><html><head><title>Garden</title>STYLE</head><body>{''.join(parts)}</body></html>"


def _compound(source: random.Random, depth: int) -> str:
    parts = [source.choice(TAGS)] if source.random() < 0.6 else []
    for _ in range(source.choice((0, 1, 1, 2)) if parts else source.choice((1, 2))):
        kind = source.random()
        if kind < 0.3:
            parts.append(source.choice(CLASSES))
        elif kind < 0.55:
            value = source.choice(OPERATORS) + source.choice(VALUES) + source.choice(FLAGS)
            parts.append(f"[{source.choice(ATTRIBUTES)}{value if source.random() < 0.7 else ''}]")
        elif kind < 0.85 or depth:
            parts.append(source.choice(PSEUDO_CLASSES))
        else:
            parts.append(f":{source.choice(('not', 'is', 'where', 'has', 'NOT'))}({_selector(source, depth + 1)})")
    return "".join(parts)


def _selector(source: random.Random, depth: int = 0) -> str:
    written = _compound(source, depth)
    for _ in range(source.choice((0, 0, 1, 1, 2))):
        written += source.choice(COMBINATORS) + _compound(source, depth)
    return written


def test_loupe_hides_what_chromium_hides_or_asks_for_a_browser(chromium: None) -> None:
    source, html = random.Random(20261226), _page()
    selectors = [_selector(source) for _ in range(SELECTORS)]
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_content(html.replace("STYLE", "<style id=rule></style>"))
        hidden = page.evaluate(
            """selectors => selectors.map(selector => {
                document.getElementById("rule").textContent = selector + "{display:none}";
                const elements = [...document.querySelectorAll("[id^=e]")];
                return elements.filter(element => !element.checkVisibility()).map(element => element.firstChild.data);
            })""",
            selectors,
        )
        browser.close()
    settled = 0
    for selector, texts in zip(selectors, hidden, strict=True):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            scanned = scan_markup(html.replace("STYLE", f"<style>{selector}{{display:none}}</style>"))
        if scanned.needs_browser:
            continue
        settled += 1
        found = " ".join(finding.text for finding in scanned.findings)
        shown = {text for text in texts if text not in found}
        assert not shown, f"{selector!r} hides {shown} in Chromium alone"
        assert found.count("Row ") == len(texts), f"{selector!r} hides text for loupe alone"
    # Enough of them were loupe's to judge for the comparison to say something.
    assert settled > SELECTORS / 10
