"""Whether a browser builds the same tree from a page's HTML as loupe's parser does.

loupe reads HTML with Python's html.parser, through Beautiful Soup, which nests elements the way their tags are written.
A browser follows the HTML standard, which closes some elements for the page, opens others it left out, and carries
unclosed formatting on into what comes next. So a style can reach text in a browser that it doesn't reach in loupe's
tree, and hide it with nothing in the markup to show for it: in "<p><b hidden>x</p><p>An order</p>", the order is in a
second hidden <b>.

This follows a page's tags and says where the two trees could differ. It leans to saying so: what it doesn't know, or
would take the whole standard to settle, counts as a difference, and the page is then for a browser to judge.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Final

from bs4 import BeautifulSoup

from loupe_scan.selectors import names_of

_WHITESPACE: Final[str] = " \t\r\n\f"
_VOID: Final[frozenset[str]] = frozenset(
    "area base basefont bgsound br col embed frame hr img input keygen link meta param source track wbr".split()
)
# Beautiful Soup takes these for void as well, and a browser leaves them open, or for <image> makes an <img>.
_VOID_TO_THE_PARSER_ALONE: Final[frozenset[str]] = frozenset("command image isindex menuitem nextid spacer".split())
_HEADINGS: Final[frozenset[str]] = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# A paragraph ends where one of these starts.
_CLOSES_P: Final[frozenset[str]] = _HEADINGS | frozenset(
    """address article aside blockquote center dd details dialog dir div dl dt fieldset figcaption figure footer form
    header hgroup hr li listing main menu nav ol p plaintext pre search section summary table ul xmp""".split()
)
# Left open, a browser opens these again in what comes next.
_FORMATTING: Final[frozenset[str]] = frozenset("a b big code em font i nobr s small strike strong tt u".split())
# The standard's "special" elements, which an end tag for an ordinary one, such as </span>, doesn't reach past.
_SPECIAL: Final[frozenset[str]] = (
    _CLOSES_P
    | _VOID
    | frozenset(
        """applet body button caption colgroup frameset head html iframe marquee noembed noframes noscript object script
        select style tbody td template textarea tfoot th thead title tr""".split()
    )
) - {"dialog"}
# What an end tag closes without a word when it's still open inside.
_IMPLIED_ENDS: Final[frozenset[str]] = frozenset("dd dt li optgroup option p rb rp rt rtc".split())
# Elements whose content a browser reads as text, tags and all, up to their own end tag.
_RAW: Final[frozenset[str]] = frozenset("iframe noembed noframes plaintext textarea title xmp".split())
_CODE: Final[frozenset[str]] = frozenset({"script", "style"})
# White space to Python, and so to Beautiful Soup as it splits a class attribute, but part of a name to a browser.
_PYTHON_WHITESPACE: Final[re.Pattern[str]] = re.compile(r"[^\S \t\r\n\f]")
_MARKUP: Final[re.Pattern[str]] = re.compile(r"<|&[#\w]")
# Inside one of these, a page's formatting and open elements start afresh, and most end tags don't reach out of it.
_MARKERS: Final[frozenset[str]] = frozenset({"applet", "caption", "marquee", "object", "td", "template", "th"})
# What holds HTML inside a drawing and inside a formula. Any other element there would throw it out.
_HOLDS_HTML: Final[dict[str, frozenset[str]]] = {
    "svg": frozenset({"desc", "foreignobject", "title"}),
    "math": frozenset({"mi", "mn", "mo", "ms", "mtext"}),
}
_HOLDERS: Final[frozenset[str]] = _HOLDS_HTML["svg"] | _HOLDS_HTML["math"]
_BARRIERS: Final[frozenset[str]] = _MARKERS | (_HOLDERS - {"title"}) | {"annotation-xml", "html", "select", "table"}
_THROWN_OUT_OF_FOREIGN: Final[frozenset[str]] = _HEADINGS | frozenset(
    """b big blockquote body br center code dd div dl dt em embed font head hr i img li listing menu meta nobr ol p pre
    ruby s small span strike strong sub sup table tt u ul var""".split()
)
_IN_HEAD: Final[frozenset[str]] = frozenset(
    "base basefont bgsound link meta noframes noscript script style template title".split()
)
_ROW_GROUPS: Final[frozenset[str]] = frozenset({"tbody", "tfoot", "thead"})
_TABLE_PARTS: Final[frozenset[str]] = _ROW_GROUPS | {"caption", "col", "colgroup", "td", "th", "tr"}
_ANYWHERE_IN_TABLE: Final[frozenset[str]] = _CODE | {"template"}
_RUBY: Final[frozenset[str]] = frozenset({"rb", "rp", "rt", "rtc"})
_IN_SELECT: Final[frozenset[str]] = _CODE | {"hr", "optgroup", "option", "template"}

# What's in a table, by the part of it that holds it. Anything else is moved out in front of the table.
_TABLE_CONTENT: Final[dict[str, frozenset[str]]] = {
    "table": _ROW_GROUPS | _ANYWHERE_IN_TABLE | {"caption", "colgroup"},
    **dict.fromkeys(_ROW_GROUPS, _ANYWHERE_IN_TABLE | {"tr"}),
    "tr": _ANYWHERE_IN_TABLE | {"td", "th"},
    "colgroup": frozenset({"col", "template"}),
}
# The parts a browser puts in when a table leaves them out: what holds the part, the part, and what's added.
_ADDED_TO_TABLE: Final[dict[tuple[str, str], tuple[str, ...]]] = {
    ("table", "tr"): ("tbody",),
    ("table", "col"): ("colgroup",),
    **{("table", cell): ("tbody", "tr") for cell in ("td", "th")},
    **{(group, cell): ("tr",) for group in _ROW_GROUPS for cell in ("td", "th")},
}


@dataclass(frozen=True)
class _Open:
    """An open element, and what's open around it that a start tag would close or a browser would ignore it for."""

    name: str
    paragraph: bool = False
    item: bool = False
    description: bool = False
    link: bool = False
    nobr: bool = False
    button: bool = False
    select: bool = False
    # "svg" or "math" in a drawing or a formula, outside whatever in it holds HTML, and "" anywhere else.
    foreign: str = ""

    def with_child(self, name: str) -> _Open:
        if foreign := self.foreign or (name if name in _HOLDS_HTML else ""):
            return _Open(name, foreign="" if name in _HOLDS_HTML[foreign] else foreign)
        if name in _MARKERS:
            return _Open(name)
        # Lists, blocks and the like keep an <li> or a <dd> inside them apart from one outside.
        apart = name in _SPECIAL and name not in ("address", "div", "p")
        return _Open(
            name,
            paragraph=name == "p" or (self.paragraph and name not in ("button", "table", "html")),
            item=name == "li" or (self.item and not apart),
            description=name in ("dd", "dt") or (self.description and not apart),
            link=self.link or name == "a",
            nobr=self.nobr or name == "nobr",
            button=(self.button or name == "button") and name != "table",
            select=self.select or name == "select",
        )


@dataclass(frozen=True)
class BrowserTree:
    """How the tree a browser builds from a page could differ from loupe's."""

    # Elements could be in others, in places or in numbers that loupe's tree doesn't have them in.
    differs: bool
    # The elements the page leaves out and a browser puts in, such as a table's <tbody>. The rest is as loupe has it.
    added: frozenset[str]
    # The page has no doctype, or an old one, so a browser matches its classes and ids in any case.
    quirks: bool


class _TagReader(HTMLParser):
    """Follows a page's tags as Beautiful Soup nests them, and checks each against what the standard does."""

    def __init__(self, check_time: Callable[[], None]) -> None:
        super().__init__(convert_charrefs=False)
        self.differs = False
        self.added: set[str] = set()
        self.quirks = True
        self._check_time = check_time
        self._open: list[_Open] = [_Open("")]
        self._counts: Counter[str] = Counter()
        # Which of <html>, <head> and <body> have come, and whether anything that goes in the body has.
        self._frame: set[str] = set()
        self._in_body = False
        # Whether the body ended with something still open in it, which a browser would put anything after it into.
        self._left_open = False
        # The script being read, lowercased.
        self._script: list[str] = []

    # What html.parser finds

    def handle_starttag(self, name: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check_time()
        self._read_classes(attrs)
        if not self.differs:
            self._start(name)

    def handle_startendtag(self, name: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check_time()
        self._read_classes(attrs)
        if self.differs:
            return
        if name in _VOID or self._open[-1].foreign or name in _HOLDS_HTML:
            self._start(name, closes_itself=True)
        else:
            # A browser takes <div/> for <div>, and Beautiful Soup closes it.
            self.differs = True

    def handle_endtag(self, name: str) -> None:
        if not self.differs:
            self._end(name)

    def handle_data(self, data: str) -> None:
        if self.differs or not data.strip(_WHITESPACE):
            return
        here = self._open[-1]
        if here.name == "script":
            self._script.append(data.lower())
        if here.name in _RAW | _CODE and (self._counts["math"] or self._counts["svg"]) and _MARKUP.search(data):
            # A drawing's <style> or <title> holds elements and entities, not only text.
            self.differs = True
        elif here.name in _TABLE_CONTENT or here.name == "head":
            self.differs = True
        elif here.name in ("", "html"):
            self._start_body(here.name)

    def handle_entityref(self, name: str) -> None:
        if self._open[-1].name in _RAW - {"textarea", "title"}:
            # A browser leaves "&amp;" there as it's written.
            self.differs = True
        self.handle_data(name)

    def handle_charref(self, name: str) -> None:
        self.handle_entityref(name)

    def handle_comment(self, data: str) -> None:
        # Where a browser ends a comment that older versions of html.parser read on past.
        if data.startswith((">", "->")) or "--!>" in data or self._ends_text(data):
            self.differs = True

    def handle_pi(self, data: str) -> None:
        self.differs = self.differs or self._ends_text(data)

    def handle_decl(self, decl: str) -> None:
        self.differs = self.differs or self._ends_text(decl)
        if len(self._open) == 1 and not self._in_body and not self.added:
            words = decl.lower().replace("'", '"').split()
            self.quirks = words not in (["doctype", "html"], ["doctype", "html", "system", '"about:legacy-compat"'])

    def unknown_decl(self, data: str) -> None:
        # A CDATA section, which is a comment of another length outside a drawing.
        self.differs = True

    def close(self) -> None:
        # Browsers drop a tag the page ends in the middle of, and html.parser can take it for text.
        if "<" in self.rawdata:
            self.differs = True
        super().close()

    # What a browser does

    def _read_classes(self, attrs: list[tuple[str, str | None]]) -> None:
        if any(name == "class" and value and _PYTHON_WHITESPACE.search(value) for name, value in attrs):
            self.differs = True

    def _ends_text(self, markup: str) -> bool:
        """Whether markup, a tag or a comment, is where a browser reads only text, and could end that text."""
        return self._open[-1].name in _RAW or (self._counts["noscript"] > 0 and "</" in markup)

    def _start(self, name: str, *, closes_itself: bool = False) -> None:
        here = self._open[-1]
        void = name in _VOID | _VOID_TO_THE_PARSER_ALONE
        if self._starts_elsewhere(name, here) or (here.foreign and void and not closes_itself):
            self.differs = True
        elif not void and not closes_itself:
            if name == "script":
                self._script = []
            self._open.append(here.with_child(name))
            self._counts[name] += 1

    def _starts_elsewhere(self, name: str, here: _Open) -> bool:
        """Whether a browser puts an element that starts here somewhere loupe's tree doesn't, or leaves it out."""
        if here.foreign:
            return name in _THROWN_OUT_OF_FOREIGN or (name in _HOLDS_HTML and name != here.foreign)
        if name in _VOID_TO_THE_PARSER_ALONE or name in ("frameset", "plaintext"):
            return True
        if name in ("html", "head", "body"):
            return self._frame_out_of_place(name, here)
        if self._ends_text(self.get_starttag_text() or ""):
            return True
        if here.name in ("", "html"):
            if name in _IN_HEAD and not self._in_body:
                self.added |= {"head"} if here.name else {"head", "html"}
                return False
            return name in _TABLE_PARTS or self._start_body(here.name)
        if here.name == "head":
            return name not in _IN_HEAD
        if here.name in _TABLE_CONTENT:
            self.added.update(_ADDED_TO_TABLE.get((here.name, name), ()))
            return name not in _TABLE_CONTENT[here.name] and (here.name, name) not in _ADDED_TO_TABLE
        if name in _TABLE_PARTS:
            return here.name != "template"
        if here.select:
            return (
                name not in _IN_SELECT
                or (here.name == "option" and name in ("hr", "optgroup", "option"))
                or (here.name == "optgroup" and name in ("hr", "optgroup"))
            )
        return (
            (here.paragraph and name in _CLOSES_P)
            or (here.item and name == "li")
            or (here.description and name in ("dd", "dt"))
            or (here.link and name == "a")
            or (here.nobr and name == "nobr")
            or (here.button and name == "button")
            or (here.name in _HEADINGS and name in _HEADINGS)
            or (here.name == "option" and name in ("optgroup", "option"))
            or (name in _RUBY and self._ends_ruby_part(name, here))
            or (name == "form" and self._counts["form"] > 0)
        )

    def _ends_ruby_part(self, name: str, here: _Open) -> bool:
        """Whether a part of a <ruby> closes what's open where it starts."""
        if here.name in _RUBY:
            return here.name != "rtc" or name not in ("rp", "rt")
        return here.name in _IMPLIED_ENDS and self._counts["ruby"] > 0

    def _frame_out_of_place(self, name: str, here: _Open) -> bool:
        """Whether an <html>, a <head> or a <body> isn't the first of its kind, in the place for it. A browser then
        only adds its attributes to the first."""
        if self._in_body or name in self._frame | self.added or here.name not in ("", "html"):
            return True
        if name == "html" and (here.name or self._frame or self.added):
            return True
        if not here.name and name != "html":
            self.added.add("html")
        self._frame.add(name)
        self._in_body = name == "body"
        return False

    def _start_body(self, holder: str) -> bool:
        """Something in the body starts straight in the page or in <html>, as when the <body> tag was left out or has
        ended. Returns whether it goes elsewhere: into what the body left open."""
        self._in_body = True
        self.added |= {"body"} if holder else {"body", "html"}
        self.differs = self.differs or self._left_open
        return self._left_open

    def _end(self, name: str) -> None:
        here = self._open[-1]
        if (here.name in _RAW and name != here.name) or (self._left_open and name not in ("body", "html")):
            self.differs = True
        elif self._counts[name] == 0:
            if name in ("br", "p"):
                # An end tag alone makes an empty element.
                self.differs = self.differs or here.foreign != "" or here.name in _TABLE_CONTENT
                self.added.add(name)
            elif name in _HEADINGS and any(self._counts[heading] for heading in _HEADINGS):
                self.differs = True
            elif name in self.added & _TABLE_PARTS and here.name not in _TABLE_CONTENT:
                # It ends a row the page left out the start of, and the cell that's open in it.
                self.differs = True
        else:
            inside: set[str] = set()
            while (closed := self._open.pop()).name != name:
                inside.add(closed.name)
                self._counts[closed.name] -= 1
            self._counts[name] -= 1
            if name in ("html", "body"):
                self._left_open = self._left_open or bool(inside - {"body"})
            elif self._ends_elsewhere(name, inside):
                self.differs = True

    def _ends_elsewhere(self, name: str, inside: set[str]) -> bool:
        """Whether a browser ends name somewhere loupe's tree doesn't, or something else with it. inside is what was
        still open in it."""
        if name == "script":
            script = "".join(self._script)
            # <script> in a comment in a script keeps the first </script> from ending it.
            comment = script.find("<!--")
            return comment >= 0 and "<script" in script[comment:]
        if not inside:
            return False
        if inside & (_RAW | _CODE | {"noscript"}):
            return True
        if name in _FORMATTING | _HOLDERS:
            return True
        if name in _TABLE_PARTS or name == "table":
            return bool(inside & {"table", "template", "html", "select"})
        if name == "template":
            return False
        if inside & _BARRIERS or (inside & _FORMATTING and name not in _MARKERS):
            return True
        if name == "form":
            return not inside <= _IMPLIED_ENDS
        if name in _HEADINGS and inside & _HEADINGS:
            return True
        if name == "p" and "button" in inside:
            return True
        if name == "li" and inside & {"ol", "ul"}:
            return True
        return name not in _SPECIAL and bool(inside & _SPECIAL)


def read_browser_tree(html: str, check_time: Callable[[], None]) -> BrowserTree:
    """How a browser's tree of html could differ from loupe's. check_time is called for each tag, and can stop it."""
    reader = _TagReader(check_time)
    try:
        reader.feed(html)
        reader.close()
    except AssertionError:
        # Older versions of html.parser give up on some markup this way, and Beautiful Soup with them.
        return BrowserTree(True, frozenset(), True)
    # A browser drops a NUL from text and makes another character of it in a name.
    return BrowserTree(reader.differs or "\0" in html, frozenset(reader.added), reader.quirks)


# A selector's strings and attributes, where a name or a combinator is none.
_QUOTED: Final[re.Pattern[str]] = re.compile(r""""[^"]*"|'[^']*'|\[[^\[\]]*\]""")
_TYPE: Final[re.Pattern[str]] = re.compile(r"(?<![\w.#:\\-])[a-z][a-z0-9]*(?![\w-])", re.IGNORECASE)
_CLASS_OR_ID: Final[re.Pattern[str]] = re.compile(r"([.#])((?:[\w-]|[^\x00-\x7f]|\\.)+)", re.ASCII)
_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\\(.)")
# A name written as a character's number, which isn't worth reading for this.
_HEX_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\\[0-9a-f]", re.IGNORECASE)
# What an element's place among the others decides, or being in any element at all.
_BY_PLACE: Final[re.Pattern[str]] = re.compile(
    r"[+~]|\*\s*[\s>]\s*\S|:(?:root|scope|empty|has|not|first-|last-|only-|nth-)", re.IGNORECASE
)


def applies_otherwise(selectors: Iterable[str], tree: BrowserTree, soup: BeautifulSoup) -> bool:
    """Whether one of selectors could match other elements in a browser than in soup, loupe's tree of the same page:
    because of the elements the browser adds, or because it takes classes and ids in any case. tree.differs is apart."""
    if not tree.added and not tree.quirks:
        return False
    bare = {_QUOTED.sub("", selector).strip() for selector in selectors}
    if any(_HEX_ESCAPE.search(selector) for selector in bare):
        return True
    return any(_depends_on(selector, tree.added) for selector in bare) or (tree.quirks and _differ_in_case(bare, soup))


def _depends_on(selector: str, added: frozenset[str]) -> bool:
    if not added:
        return False
    if _BY_PLACE.search(selector) or (">" in selector and added & _TABLE_PARTS):
        return True
    return any(name.lower() in added for name in _TYPE.findall(selector))


def _differ_in_case(selectors: Iterable[str], soup: BeautifulSoup) -> bool:
    """Whether a class or an id is on the page in one case and in a selector in another."""
    asked: dict[str, set[str]] = {}
    for selector in selectors:
        for mark, name in _CLASS_OR_ID.findall(selector):
            name = mark + _ESCAPE.sub(r"\1", name)
            asked.setdefault(name.lower(), set()).add(name)
    if not asked:
        return False
    return any(
        asked.get(name.lower(), {name}) != {name}
        for element in soup.find_all(True)
        for name in names_of(element)
        if name[0] in ".#"
    )
