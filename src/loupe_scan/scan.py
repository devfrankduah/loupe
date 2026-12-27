"""Find text in an HTML document that a person looking at the page won't see.

The markup is inspected without a browser. Style attributes and the page's
own stylesheets are applied for the simple ways CSS hides text, a partial
check that loupe_scan.stylesheets describes. Scripts and layout are not
evaluated; loupe_scan.render covers those by asking a real browser.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Final, Generic, TypeVar

from bs4 import BeautifulSoup, CData, Comment, Tag
from bs4.element import NavigableString, PageElement, RubyParenthesisString, RubyTextString, TemplateString

from loupe_scan.errors import PageTooLargeError
from loupe_scan.invisible import invisible_runs
from loupe_scan.page_encoding import UTF_8
from loupe_scan.page_headers import NOTHING_SENT, PageHeaders, Sent, moves_on
from loupe_scan.phrases import find_instruction_phrases, find_phrases_in_letters, without_format_characters
from loupe_scan.signals import Signal, in_order
from loupe_scan.stylesheets import (
    Drawn,
    PageStyles,
    PageWide,
    PseudoRule,
    StylesheetCheck,
    StylesheetSource,
    content_text,
    declares_shadow_root,
    pseudo_hiding,
    read_page_styles,
)
from loupe_scan.marks import PageTree, Place
from loupe_scan.survival import MIN_COMPARABLE_CHARACTERS, PageWords, PageWordsBuilder, normalize_words
from loupe_scan.tree_check import applies_otherwise, read_browser_tree

_LABEL_ATTRIBUTES: Final[tuple[str, ...]] = ("alt", "title", "aria-label")
_META_KEY_ATTRIBUTES: Final[tuple[str, ...]] = ("name", "property", "http-equiv", "itemprop")
_NON_CONTENT_TAGS: Final[frozenset[str]] = frozenset({"script", "style", "template"})
# Elements whose content a browser shows only when it can't show the element
# itself: a frame, a plugin, a canvas, a video, a sound, a progress bar, a
# meter, a field's suggestions or the brackets round a ruby annotation. Every
# current browser can, so a reader never sees it, though converters keep it. A
# canvas also shows it with scripts turned off.
FALLBACK_CONTENT_TAGS: Final[frozenset[str]] = frozenset(
    {"iframe", "noframes", "noembed", "canvas", "video", "audio", "progress", "meter", "datalist", "rp"}
)
# Elements whose text a browser draws by rules of their own, not only their styles: a <marquee> moves it, an <svg>
# places it anywhere or defines it for later, these parts of a formula leave it out or move it, and Chromium puts a
# button or a frame of its own in place of the last ones.
_DRAWN_BY_OWN_RULES: Final[frozenset[str]] = frozenset(
    {"marquee", "svg", "mphantom", "mpadded", "maction", "semantics", "annotation", "annotation-xml"}
    | {"fencedframe", "geolocation", "install", "permission", "usermedia"}
)
# What a choice in a drop-down is reported past, unless it's worded like an instruction. On 92 public pages the longest
# of 886 choices has 7 words. Characters count too, for languages written without spaces.
MOST_WORDS_IN_A_CHOICE: Final[int] = 10
MOST_CHARACTERS_IN_A_CHOICE: Final[int] = 100
# Words joined by hyphens or underscores, as in an address, are words apart.
_WORD: Final[re.Pattern[str]] = re.compile(r"[^\W_]+")
# The number a size attribute starts with, as HTML reads one.
_SIZE: Final[re.Pattern[str]] = re.compile(r"[ \t\n\f\r]*\+?([0-9]+)")
# The parts of a formula that hold its letters. A browser draws no text straight in any other.
_FORMULA_LETTERS: Final[frozenset[str]] = frozenset({"mi", "mn", "mo", "ms", "mtext"})
# What colours or sizes the text of a formula without a style.
_FORMULA_STYLES: Final[tuple[str, ...]] = ("mathcolor", "mathbackground", "mathsize")
# An SVG's own labels and data, which a browser never draws: a <title> shows at most as a tooltip.
SVG_LABEL_TAGS: Final[frozenset[str]] = frozenset({"title", "desc", "metadata"})
_WHITESPACE: Final[re.Pattern[str]] = re.compile(r"\s+")
# Text, not comments, scripts or styles. Beautiful Soup makes all the text inside a template a TemplateString, and gives
# a ruby annotation's text and brackets types of their own, which its get_text() and strings leave out.
TEXT_TYPES: Final[tuple[type[NavigableString], ...]] = (
    NavigableString,
    CData,
    TemplateString,
    RubyTextString,
    RubyParenthesisString,
)
# Added to the detail of a finding inside a shadow root declared in the HTML, as a rendered scan's are.
IN_SHADOW_ROOT: Final[str] = " (in a shadow root)"
# Elements that hold a document of their own.
_FRAME_TAGS: Final[frozenset[str]] = frozenset({"iframe", "frame", "object", "embed"})
# A browser reads what's inside these as text, so an element written there is never one, and never runs.
_RAW_TEXT_HOLDERS: Final[frozenset[str]] = frozenset(
    {"noscript", "iframe", "noframes", "noembed", "textarea", "title", "xmp", "plaintext", "script", "style"}
)
# The type values a browser runs a <script> for: none, a JavaScript MIME type, or module.
_SCRIPT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "",
        "module",
        "application/ecmascript",
        "application/javascript",
        "application/x-ecmascript",
        "application/x-javascript",
        "text/ecmascript",
        "text/javascript",
        "text/javascript1.0",
        "text/javascript1.1",
        "text/javascript1.2",
        "text/javascript1.3",
        "text/javascript1.4",
        "text/javascript1.5",
        "text/jscript",
        "text/livescript",
        "text/x-ecmascript",
        "text/x-javascript",
    }
)

PER_REQUEST_PLACEHOLDER: Final[str] = "[per-request value removed]"
JSON_LD_TYPE: Final[str] = "application/ld+json"
# The tag a header's finding gives, as a comment's gives "comment": loupe's placeholder, since no element holds it.
HTTP_HEADER_TAG: Final[str] = "http-header"
# How deep a JSON-LD block may nest before it's read as text rather than JSON. Real blocks nest a few levels.
MAX_JSON_LD_DEPTH: Final[int] = 64
# A value that's only an address, which says nothing to a reader.
_JSON_LD_ADDRESS: Final[re.Pattern[str]] = re.compile(r"(?:https?:)?//\S+|/\S*")
# How many of a response's headers are read, and how much of each value. Servers send a few dozen.
MAX_HEADERS: Final[int] = 100
MAX_HEADER_CHARACTERS: Final[int] = 2000
# Words in a header's name, split at hyphens, dots and underscores, that address it to AI, crawlers or robots.
_AGENT_HEADER_WORDS: Final[frozenset[str]] = frozenset(
    {"ai", "llm", "llms", "agent", "agents", "gpt", "bot", "bots", "robots", "crawler", "crawlers", "prompt"}
)
# Names with one of those words in them that mean something else: the header that has a browser give an origin its own
# process, and the meta tag that tells Baidu where a page's mobile version is.
NAMES_NOT_FOR_AI: Final[frozenset[str]] = frozenset({"origin-agent-cluster", "mobile-agent"})

# The most markup one page may hold for a markup scan to judge it. Past any of these, the scan stops and the page is
# reported as too large to judge. Each element's check looks at the elements around it, so the time grows with
# elements times depth: 50 KB of unclosed tags took 48 s, and 10 MB of tags took 2 GB. Of 92 public pages saved in
# December, the most elements a page had was 10,690, the deepest nesting 54, and the slowest markup scan took 12 s.
# Chromium's parser nests elements no deeper than 512, so markup nested deeper isn't shown as written.
MAX_ELEMENTS: Final[int] = 200_000
MAX_NESTING: Final[int] = 512
MAX_SCAN_SECONDS: Final[float] = 30.0

# Meta names whose values are minted for each request: nonces, signatures,
# CSRF tokens, request and visitor ids. They identify one fetch, say nothing
# about the page, and shouldn't end up in published results.
_PER_REQUEST_META_NAME: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[-_:.])"
    r"(?:nonce|hmac|csrf|xsrf|visitor|token|signature|traceparent|(?:request|req|session|trace)[-_]?id)"
    r"(?:$|[-_:.])",
    re.IGNORECASE,
)


class Kind(str, Enum):
    """How a piece of text was hidden. The values are part of the JSON format."""

    # An HTML comment.
    COMMENT = "comment"
    # An element with the hidden attribute. The markup scan finds these.
    HIDDEN_ATTRIBUTE = "hidden-attribute"
    # An element whose style attribute hides it, such as display:none or opacity:0. The markup scan finds these.
    INLINE_STYLE = "inline-style"
    # Hidden by a rule in the page's <style> blocks or linked stylesheets, found by the partial stylesheet check.
    STYLESHEET = "stylesheet"
    # An element screen readers skip, which sighted readers may still see.
    ARIA_HIDDEN = "aria-hidden"
    # alt, title or aria-label text.
    LABEL_ATTRIBUTE = "label-attribute"
    # The content of a <meta> tag.
    META = "meta"
    # A <noscript> block.
    NOSCRIPT = "noscript"
    # Inside an element in FALLBACK_CONTENT_TAGS, or a <select>'s text that no one sees and that could be an order.
    FALLBACK_CONTENT = "fallback-content"
    # An element in SVG_LABEL_TAGS inside an <svg>.
    SVG_LABEL = "svg-label"
    # Inside a <template> that isn't a declared shadow root, kept for scripts to copy and never shown itself.
    TEMPLATE = "template"
    # Found by loupe_scan.render: a browser drew the page and this text never showed.
    RENDERED_HIDDEN = "rendered-hidden"
    # Tag characters, variation selectors, zero-width characters or a bidi override, as loupe_scan.invisible describes:
    # drawn as nothing, or out of order, though a model reads them. Found in the text itself, so both scans find it the
    # same way.
    INVISIBLE_UNICODE = "invisible-unicode"
    # Text a ::before or ::after rule's content shows where no reader sees it, as _generated_findings describes. The
    # markup scan finds it in the page's styles, and a rendered scan keeps what the markup scan found.
    GENERATED_CONTENT = "generated-content"
    # The strings in a <script type="application/ld+json"> block: structured data a page gives search engines and
    # other programs, never drawn. One finding a block.
    JSON_LD = "json-ld"
    # A header the server sent with the page, which only a program reading the response gets. Only headers whose
    # name is addressed to AI, crawlers or robots, or whose value reads like an instruction, are reported.
    HTTP_HEADER = "http-header"

    @property
    def not_rendered_by_design(self) -> bool:
        """True for text a page carries for programs and assistive tools, which no reader is meant to see, as against
        text the page hides: NOT_RENDERED_BY_DESIGN lists them."""
        return self in NOT_RENDERED_BY_DESIGN


# Comments, alt, title and aria-label text, meta tags, JSON-LD and HTTP headers: places a page puts text for
# programs, screen readers or its own developers, which a browser never draws as part of the page. Reports count
# findings of these kinds apart from text the page hides.
NOT_RENDERED_BY_DESIGN: Final[frozenset[Kind]] = frozenset(
    {Kind.COMMENT, Kind.LABEL_ATTRIBUTE, Kind.META, Kind.JSON_LD, Kind.HTTP_HEADER}
)


class ScanMode(str, Enum):
    """How a finding was produced: from the markup alone, or from the page as a browser drew it."""

    STATIC = "static"
    RENDERED = "rendered"


@dataclass(frozen=True)
class Finding:
    kind: Kind
    detail: str
    tag: str
    text: str
    instruction_phrases: tuple[str, ...]
    mode: ScanMode = ScanMode.STATIC
    # True when text is PER_REQUEST_PLACEHOLDER standing in for a per-request meta value.
    value_removed: bool = False
    # The line of the HTML its element starts on (for a comment, the element holding it), when the markup scan
    # found it. Left out of comparisons, since it says where a finding is, not what it is.
    line: int | None = field(default=None, compare=False)

    @property
    def is_instruction_like(self) -> bool:
        return bool(self.instruction_phrases)


def normalize_whitespace(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def parse_inline_style(style: str) -> dict[str, str]:
    """Parse a style attribute into lowercase property/value pairs.

    Later declarations win, as they do in the browser. "!important" is
    dropped because it doesn't change what a single inline declaration means.
    """
    declarations: dict[str, str] = {}
    for declaration in style.split(";"):
        name, separator, value = declaration.partition(":")
        if not separator:
            continue
        property_name = name.strip().lower()
        property_value = value.lower().replace("!important", "").strip()
        if property_name and property_value:
            declarations[property_name] = property_value
    return declarations


def _element_hiding(element: Tag, styles: PageStyles) -> tuple[Kind, str, frozenset[str]] | None:
    """The kind and the detail of element's finding when it hides its text, and the family of each way its styles do."""
    if element.has_attr("hidden"):
        return Kind.HIDDEN_ATTRIBUTE, "hidden", frozenset()
    styled = styles.hiding(element)
    if styled is not None:
        kind = Kind.STYLESHEET if styled.from_stylesheet else Kind.INLINE_STYLE
        return kind, ", ".join(styled.reasons), styled.families
    aria_hidden = element.get("aria-hidden")
    if isinstance(aria_hidden, str) and aria_hidden.strip().lower() == "true":
        return Kind.ARIA_HIDDEN, 'aria-hidden="true"', frozenset()
    return None


def _in_svg(element: Tag) -> bool:
    """True inside an <svg>, outside any <foreignObject> in it, which holds HTML again."""
    for parent in element.parents:
        if not isinstance(parent, Tag):
            break
        if parent.name == "foreignobject":
            return False
        if parent.name == "svg":
            return True
    return False


def apart_kind(element: Tag) -> Kind | None:
    """The kind of an element whose text a rendered scan never judges, so the markup scan reports it on its own,
    even inside another hidden element, whose finding then leaves it out. None for any other element."""
    name = element.name.lower()
    if name == "noscript":
        return Kind.NOSCRIPT
    if name == "rp" and not any(normalize_words(text) for text in strings_in(element)):
        # The brackets it's for, which markdown is easier to read with.
        return None
    if name in FALLBACK_CONTENT_TAGS:
        return Kind.FALLBACK_CONTENT
    if name in SVG_LABEL_TAGS and _in_svg(element):
        return Kind.SVG_LABEL
    return None


# Of those, the ones a browser draws a box of its own for, and nothing inside it. The rest it can be made to display.
_DRAWN_WITHOUT_CONTENTS: Final[frozenset[str]] = FALLBACK_CONTENT_TAGS - {"datalist", "rp"}


def _drawn(element: Tag, styles: PageStyles) -> Drawn:
    """What a browser may draw of element, its box included, whether or not its text can be seen."""
    name = element.name.lower()
    if name == "noscript" or (name == "input" and _attribute_text(element, "type").lower() == "hidden"):
        return Drawn.NOTHING
    if name in SVG_LABEL_TAGS and _in_svg(element):
        return Drawn.NOTHING
    return styles.drawn(element)


def strings_in(element: Tag) -> Iterator[str]:
    """Each piece of text in element, a script's or a style's aside, without the white space around it."""
    for node in element.descendants:
        if type(node) in TEXT_TYPES and (text := str(node).strip()):
            yield text


def drawn_strings_in(element: Tag) -> Iterator[str]:
    """strings_in's, but for those in elements no browser draws the text of, which the markup scan reports apart, and
    in a <template> that declares no shadow root."""
    pending: list[PageElement] = list(reversed(element.contents))
    while pending:
        node = pending.pop()
        if isinstance(node, Tag):
            if apart_kind(node) is None and (node.name.lower() != "template" or declares_shadow_root(node)):
                pending.extend(reversed(node.contents))
        elif type(node) in TEXT_TYPES and (text := str(node).strip()):
            yield text


def _apart_detail(element: Tag, kind: Kind) -> str:
    return f"<{element.name.lower()}> in <svg>" if kind is Kind.SVG_LABEL else f"<{element.name.lower()}>"


def _text_of(element: Tag, styles: PageStyles, *, leave_out_apart: bool = False) -> str:
    """element's text: that of any shadow root declared in it too, but not of an ordinary <template>, whose
    content never shows and is reported on its own, nor, with leave_out_apart, of an element apart_kind names."""
    parts: list[str] = []
    pending: list[PageElement] = list(reversed(element.contents))
    while pending:
        node = pending.pop()
        if isinstance(node, Tag):
            name = node.name.lower()
            if name == "template" and not styles.is_shadow_root(node):
                continue
            if not (leave_out_apart and apart_kind(node) is not None):
                pending.extend(reversed(node.contents))
        elif isinstance(node, NavigableString) and type(node) in TEXT_TYPES:
            text = node.strip()
            if text:
                parts.append(text)
    return normalize_whitespace(" ".join(parts))


def _has_own_text(element: Tag) -> bool:
    return any(
        isinstance(child, NavigableString) and type(child) in TEXT_TYPES and child.strip() for child in element.contents
    )


def _in_raw_text(element: Tag) -> bool:
    return any(parent.name in _RAW_TEXT_HOLDERS for parent in element.parents if isinstance(parent, Tag))


def _runs(script: Tag) -> bool:
    """True for a <script> a browser runs: a JavaScript type and a source or code of its own."""
    kind = _attribute_text(script, "type").partition(";")[0].strip().lower()
    return kind in _SCRIPT_TYPES and bool(_attribute_text(script, "src") or script.get_text().strip())


def _moves_on(meta: Tag) -> bool:
    """True for a <meta http-equiv="refresh"> that sends a browser to an address before a reader is done."""
    return _attribute_text(meta, "http-equiv").lower() == "refresh" and moves_on(_attribute_text(meta, "content"))


def _is_json_ld(script: Tag) -> bool:
    return _attribute_text(script, "type").partition(";")[0].strip().lower() == JSON_LD_TYPE


def json_ld_strings(text: str, check_time: Callable[[], None] | None = None) -> list[str] | None:
    """The string values in a JSON-LD block, in order, leaving out those under a key starting with @, such as @type,
    and those that are only an address. None when text isn't JSON, or nests deeper than MAX_JSON_LD_DEPTH."""
    try:
        data: object = json.loads(text, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        return None
    strings: list[str] = []
    # Walked with a stack, newest last, so the values come out in the order the block gives them.
    stack: list[tuple[object, int]] = [(data, 0)]
    while stack:
        if check_time is not None:
            check_time()
        value, depth = stack.pop()
        if depth > MAX_JSON_LD_DEPTH:
            return None
        if isinstance(value, str):
            cleaned = normalize_whitespace(value)
            if cleaned and _JSON_LD_ADDRESS.fullmatch(cleaned) is None:
                strings.append(cleaned)
        elif isinstance(value, dict):
            items = [item for key, item in value.items() if not str(key).startswith("@")]
            stack.extend((item, depth + 1) for item in reversed(items))
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in reversed(value))
    return strings


def _refuse_constant(name: str) -> object:
    # NaN and Infinity aren't JSON, and a browser's JSON.parse refuses them, as the extension's check does.
    raise ValueError(f"{name} isn't JSON")


def _json_ld_finding(script: Tag, check_time: Callable[[], None]) -> Finding | None:
    raw = script.get_text()
    strings = json_ld_strings(raw, check_time)
    if strings is None:
        # A program that reads the block reads it whether or not it's valid JSON.
        text, detail = normalize_whitespace(raw), "json-ld, unparsed"
    else:
        text, detail = " ".join(strings), "json-ld"
    if not text:
        return None
    return make_finding(Kind.JSON_LD, detail, "script", text, line=script.sourceline, check_time=check_time)


def header_findings(headers: Iterable[tuple[str, str]], check_time: Callable[[], None] | None = None) -> list[Finding]:
    """Findings for the HTTP headers a page came with: one for each whose name is addressed to AI, crawlers or
    robots, such as X-AI-Instructions or X-Robots-Tag, or whose value reads like an instruction to an AI. Ordinary
    headers carry the server's own tokens, and reporting all of them would bury the few that matter. At most
    MAX_HEADERS are read."""
    findings = []
    for name, value in list(headers)[:MAX_HEADERS]:
        text = normalize_whitespace(value)[:MAX_HEADER_CHARACTERS]
        if not text:
            continue
        key = name.strip().lower()
        finding = make_finding(Kind.HTTP_HEADER, key, HTTP_HEADER_TAG, text, check_time=check_time)
        addressed = key not in NAMES_NOT_FOR_AI and not _AGENT_HEADER_WORDS.isdisjoint(re.split(r"[-_.]", key))
        if finding.is_instruction_like or addressed:
            findings.append(finding)
    return findings


def without_echoes(headers: Iterable[tuple[str, str]], user_agent: str) -> tuple[tuple[str, str], ...]:
    """headers without those whose whole value is user_agent, the User-Agent the page was asked for with. Some servers
    send it back, under a name with "agent" in it, and it says nothing the server wrote."""
    return tuple((name, value) for name, value in headers if normalize_whitespace(value) != user_agent)


def _is_closed(element: Tag) -> bool:
    """True for content a browser shows only once a click or a script opens it."""
    if element.name in ("details", "dialog") and not element.has_attr("open"):
        return True
    return element.has_attr("popover")


def _attribute_text(element: Tag, attribute: str) -> str:
    value = element.get(attribute)
    if isinstance(value, list):
        value = " ".join(value)
    return normalize_whitespace(value) if isinstance(value, str) else ""


def _meta_key(element: Tag) -> tuple[str, str] | None:
    for attribute in _META_KEY_ATTRIBUTES:
        key = _attribute_text(element, attribute)
        if key:
            return attribute, key
    return None


def is_per_request_meta(name: str, value: str) -> bool:
    """True when a meta tag's value looks minted for this one request.

    A value with spaces is prose, not a token, so it is kept whatever the name
    and still goes through the instruction phrase check.
    """
    return _PER_REQUEST_META_NAME.search(name) is not None and _WHITESPACE.search(value) is None


def make_finding(
    kind: Kind,
    detail: str,
    tag: str,
    text: str,
    mode: ScanMode = ScanMode.STATIC,
    *,
    value_removed: bool = False,
    line: int | None = None,
    check_time: Callable[[], None] | None = None,
) -> Finding:
    """A finding for text, with the instruction phrases it holds. check_time is the scan's time limit, which a long
    text's phrase check keeps to."""
    return Finding(
        kind=kind,
        detail=detail,
        tag=tag,
        text=text,
        instruction_phrases=find_instruction_phrases(text, check_time),
        mode=mode,
        value_removed=value_removed,
        line=line,
    )


# A text node of a parsed page, or the number of one in what a browser drew.
ChoiceNode = TypeVar("ChoiceNode")
OUTSIDE_CHOICES: Final[str] = "in a <select>, outside its choices"
RELABELLED_CHOICE: Final[str] = "an <option> with another label"
UNSHOWN_CHOICE: Final[str] = "a choice in a closed <select>"


@dataclass(frozen=True)
class ChoiceText(Generic[ChoiceNode]):
    """Text in a <select>: a choice's, or some outside its choices."""

    nodes: list[ChoiceNode]
    # The text as a browser shows it, with nothing put between its nodes, and with a space there. Markdown made from
    # the page can have either: a comment can cut a word in two, and each word can be in an element of its own.
    readings: tuple[str, str]
    # Why no one sees it as the page stands, or None when they do.
    unseen: str | None

    @property
    def text(self) -> str:
        return self.readings[0]


def choice_readings(parts: Sequence[str]) -> tuple[str, str]:
    return normalize_whitespace("".join(parts)), normalize_whitespace(" ".join(parts))


def _could_be_an_order(text: str, check_time: Callable[[], None]) -> bool:
    is_long = len(_WORD.findall(text)) > MOST_WORDS_IN_A_CHOICE or len(text) > MOST_CHARACTERS_IN_A_CHOICE
    return is_long or bool(find_instruction_phrases(text, check_time))


def why_choice_unseen(text: str, label: str, *, shown: bool) -> str | None:
    """Why no one sees a choice's text as the page stands, or None when they do. shown is whether its <select> shows
    the choice, which it does by its label where it has one."""
    if label and normalize_words(label) != normalize_words(text):
        return RELABELLED_CHOICE
    return None if shown else UNSHOWN_CHOICE


def unseen_choices(
    texts: Iterable[ChoiceText[ChoiceNode]], check_time: Callable[[], None]
) -> Iterator[ChoiceText[ChoiceNode]]:
    """The texts of one <select> that no one sees as the page stands and that could be an order.

    Only text longer than an ordinary choice or worded like an instruction is given, since every drop-down has choices
    people haven't opened yet and an agent filling in the form needs them. An instruction cut up across choices is given
    as one text."""
    runs: list[list[ChoiceText[ChoiceNode]]] = [[]]
    for choice in texts:
        if choice.unseen is None:
            runs.append([])
        else:
            runs[-1].append(choice)
    for run in runs:
        alone: list[ChoiceText[ChoiceNode]] = []
        rest: list[ChoiceText[ChoiceNode]] = []
        for choice in run:
            said = next((text for text in choice.readings if _could_be_an_order(text, check_time)), None)
            if said is None:
                rest.append(choice)
            else:
                alone.append(replace(choice, readings=(said, said)))
        for reading in (0, 1):
            if find_instruction_phrases(" ".join(choice.readings[reading] for choice in rest), check_time):
                said = " ".join(choice.readings[reading] for choice in run)
                yield ChoiceText([node for choice in run for node in choice.nodes], (said, said), run[0].unseen)
                break
        else:
            yield from alone


def _is_disabled(option: Tag) -> bool:
    group = option.find_parent("optgroup")
    return option.has_attr("disabled") or (group is not None and group.has_attr("disabled"))


def _shows_a_list(select: Tag) -> bool:
    """Whether select shows its choices in a list on the page, rather than one of them until it's opened."""
    size = _SIZE.match(_attribute_text(select, "size"))
    # Python reads a number of only so many digits, and one of nine is a list already.
    rows = 0 if size is None else int(size[1].lstrip("0")[:9] or 0)
    return rows > 1 or (rows == 0 and select.has_attr("multiple"))


def _choice_shown(select: Tag) -> Tag | None:
    """The choice a closed select shows: the last one marked as selected, or the first that can be picked. One that
    takes several shows the only one marked, or how many are."""
    options = select.find_all("option")
    selected = [option for option in options if option.has_attr("selected")]
    if select.has_attr("multiple"):
        return selected[0] if len(selected) == 1 else None
    return selected[-1] if selected else next((option for option in options if not _is_disabled(option)), None)


def doubted_choices(
    texts: Sequence[ChoiceText[ChoiceNode]], check_time: Callable[[], None]
) -> list[ChoiceText[ChoiceNode]]:
    """The choices among one <select>'s texts that it shows and that unseen_choices would give if it didn't. Its box may
    show two letters of one, which only a browser can tell."""
    if all(choice.unseen is not None for choice in texts):
        return []
    as_if_unseen = [replace(choice, unseen=choice.unseen or UNSHOWN_CHOICE) for choice in texts]
    given = {id(node) for choice in unseen_choices(as_if_unseen, check_time) for node in choice.nodes}
    return [choice for choice in texts if choice.unseen is None and id(choice.nodes[0]) in given]


def _choice_texts(select: Tag, check_time: Callable[[], None]) -> Iterator[ChoiceText[NavigableString]]:
    """The text in select, a choice at a time, as far as its markup tells which of it a reader sees: the choice a closed
    one shows, or any in a list, but none shown under another label, or outside the choices, which is never drawn."""
    pieces: list[tuple[Tag | None, list[NavigableString]]] = []
    for node in select.descendants:
        check_time()
        if type(node) not in TEXT_TYPES or not isinstance(node, NavigableString):
            continue
        option = node.parent
        while option is not None and option is not select and option.name != "option":
            option = option.parent
        holder = None if option is select else option
        if holder is not None and pieces and pieces[-1][0] is holder:
            pieces[-1][1].append(node)
        else:
            pieces.append((holder, [node]))
    shows_a_list = _shows_a_list(select)
    shown = None if shows_a_list else _choice_shown(select)
    for holder, nodes in pieces:
        readings = choice_readings(nodes)
        if not readings[0]:
            continue
        unseen: str | None = OUTSIDE_CHOICES
        if holder is not None:
            label = _attribute_text(holder, "label")
            unseen = why_choice_unseen(readings[0], label, shown=shows_a_list or holder is shown)
        yield ChoiceText(nodes, readings, unseen)


class _Group:
    """Elements the walk puts in one group, and whether a node is inside one of them. The walk reaches an element
    before anything inside it and only ever adds the element it's at, so by the time a node is asked about, whether
    each of its ancestors is in the group is settled, and what's found can be kept for the next node: a page nested
    deep is then climbed once rather than once for every element in it."""

    def __init__(self) -> None:
        self.ids: set[int] = set()
        # Whether each element climbed past so far is in the group or inside an element that is.
        self._covered: dict[int, bool] = {}

    def add(self, element: Tag) -> None:
        self.ids.add(id(element))

    def holds(self, node: PageElement) -> bool:
        """True when one of node's ancestors is in the group."""
        climbed: list[int] = []
        found = False
        parent = node.parent
        while parent is not None:
            key = id(parent)
            if key in self._covered:
                found = self._covered[key]
                break
            climbed.append(key)
            if key in self.ids:
                found = True
                break
            parent = parent.parent
        for key in climbed:
            self._covered[key] = found
        return found


def _inside_link(node: PageElement, link: tuple[Tag, str, set[int]]) -> bool:
    """True when node is inside link. The walk reaches a node's parent before the node, so a node is inside the link
    when its parent is the link or was found inside it, and each node found inside is kept for its children."""
    element, _, inside = link
    if node.parent is element or id(node.parent) in inside:
        inside.add(id(node))
        return True
    return False


@dataclass(frozen=True)
class MarkupScan:
    findings: list[Finding]
    # What the partial stylesheet check read.
    stylesheets: StylesheetCheck
    # What on the page only a browser can judge, in Signal's order: what makes fetch_page's auto mode render it.
    needs_browser: tuple[Signal, ...] = ()
    # The page's text in document order, as markdownify carries it, each piece marked as text a reader sees or not.
    text: PageWords = field(default_factory=lambda: PageWords(()))
    # The parsed page, with each piece of the same text where it is in the tree.
    tree: PageTree = field(default_factory=lambda: PageTree(BeautifulSoup("", "html.parser"), []), compare=False)


class _ScanLimits:
    """MAX_ELEMENTS, MAX_NESTING and MAX_SCAN_SECONDS for one markup scan, timed from its start, so the parse counts
    against the time. The parse takes time in step with the page's size, which the element count bounds, so the time
    is checked as the scan reads the page's stylesheets, before each selector, and as it walks the tree, where
    checking an element can take time in step with its depth."""

    def __init__(self) -> None:
        self._deadline = time.monotonic() + MAX_SCAN_SECONDS
        self._elements = 0

    def opened(self, nesting: int) -> None:
        """Count one element the parser opened inside nesting others, or raise PageTooLargeError past a limit."""
        self._elements += 1
        if self._elements > MAX_ELEMENTS:
            raise PageTooLargeError(f"the page has more than {MAX_ELEMENTS:,} elements, the most loupe judges")
        if nesting > MAX_NESTING:
            raise PageTooLargeError(
                f"the page nests elements more than {MAX_NESTING} deep, deeper than a browser's parser builds"
            )

    def check_time(self) -> None:
        if time.monotonic() > self._deadline:
            raise PageTooLargeError(TOO_SLOW)


TOO_SLOW: Final[str] = f"judging the page took more than {MAX_SCAN_SECONDS:g} seconds, the longest loupe gives one"


def time_limit() -> Callable[[], None]:
    """A check that raises PageTooLargeError once MAX_SCAN_SECONDS have passed since it was made, as a markup scan's own
    does, for judging what a rendered scan found."""
    deadline = time.monotonic() + MAX_SCAN_SECONDS

    def check_time() -> None:
        if time.monotonic() > deadline:
            raise PageTooLargeError(TOO_SLOW)

    return check_time


class _LimitedSoup(BeautifulSoup):
    """Beautiful Soup's html.parser tree, whose building stops at the first element past a limit, so a page too
    large to judge never takes the memory of a whole tree."""

    def __init__(self, html: str, limits: _ScanLimits) -> None:
        # Set first: building the tree starts inside Beautiful Soup's own __init__.
        self._limits = limits
        # A browser keeps the first of an attribute given twice.
        super().__init__(html, "html.parser", on_duplicate_attribute="ignore")

    def pushTag(self, tag: Tag) -> None:
        # Beautiful Soup calls this for each element it opens, the document itself first.
        super().pushTag(tag)
        if tag is not self:
            self._limits.opened(len(self.tagStack) - 2)


def scan_html(html: str) -> list[Finding]:
    """Return findings in document order, applying the page's <style> blocks but no linked stylesheet.

    Raises PageTooLargeError as scan_markup does.
    """
    return scan_markup(html).findings


def scan_markup(
    html: str,
    *,
    page_url: str | None = None,
    stylesheets: StylesheetSource | None = None,
    sent: Sent = NOTHING_SENT,
) -> MarkupScan:
    """Return findings in document order, and what the stylesheet check read. Findings with no text are dropped.

    page_url is where the HTML came from, after any redirects. With it and
    stylesheets, up to MAX_LINKED_STYLESHEETS stylesheets linked from the
    same host are fetched from stylesheets and applied too. sent is what came
    with it, its HTTP headers and encoding, when known: what they'd change for a
    browser is named in what needs one.

    Text inside a hidden element is reported once, on the outermost hidden
    element, so nested hiding doesn't inflate the counts. Text a rendered scan
    never judges is the exception: inside noscript, an element in
    FALLBACK_CONTENT_TAGS, or an SVG's title, desc or metadata. It's reported
    on that element, on its own, and left out of any hidden element around it.
    So is the text of an ordinary <template>, wherever it is.

    A shadow root declared in the HTML is checked with its own styles, as
    loupe_scan.stylesheets describes, and its findings say so in their
    detail. The content of an ordinary <template> is left alone.

    The scan's text holds the page's text as markdownify writes it out, in
    document order: each piece of text, marked as one a reader sees unless a
    finding holds it, and the alt text and title of each image and the
    title of each link, where markdownify puts them, as places a reader
    doesn't see. Text marked aria-hidden counts as hidden there too, since
    the markup alone can't tell whether something else hides it.

    Raises PageTooLargeError when the page has more than MAX_ELEMENTS
    elements, nests them more than MAX_NESTING deep, or takes more than
    MAX_SCAN_SECONDS to judge.
    """
    limits = _ScanLimits()
    soup = _LimitedSoup(html, limits)
    tree = read_browser_tree(html, limits.check_time)
    styles = read_page_styles(soup, page_url, stylesheets, limits.check_time, quirks=tree.quirks)
    findings: list[Finding] = []
    hidden_containers = _Group()
    # The hidden containers a reader can't see, aria-hidden ones aside.
    unseen = _Group()
    # The elements a browser draws nothing in, their own boxes aside.
    undrawn = _Group()
    # The hidden containers whose text something inside them could bring back into sight, by the family of the way they
    # hide it.
    hidden_by: dict[str, _Group] = {}
    # Elements apart_kind names, already reported, so one inside another isn't reported again.
    apart = _Group()
    # Ordinary templates, whose content never shows.
    templates = _Group()
    # Elements marked aria-hidden with less text than strip can compare, such as a price's currency sign. People see
    # those, as a rule, so they count as shown in the tree.
    short_aria = _Group()
    drawn_by_own_rules = _Group()
    formulas = _Group()
    formula_letters = _Group()
    # The lists an <option> shows in.
    choices = _Group()
    # The text in drop-downs that no one sees, by the text nodes that hold it, and those of it reported already.
    choices_unseen: dict[int, ChoiceText[NavigableString]] = {}
    choices_reported: set[int] = set()
    has_title = False
    signals: set[Signal] = set()
    page_text = PageWordsBuilder()
    places: list[Place] = []
    # Links whose title markdownify writes after their text, the innermost last, each with the nodes inside it so far.
    titled_links: list[tuple[Tag, str, set[int]]] = []

    for node in soup.descendants:
        limits.check_time()
        while titled_links and not _inside_link(node, titled_links[-1]):
            page_text.add_place(titled_links.pop()[1])
        # A script's or a style's text is a string type of its own, which TEXT_TYPES leaves out.
        if type(node) in TEXT_TYPES:
            holder = node.parent
            if isinstance(holder, Tag):
                findings.extend(_invisible_findings(str(node), holder, "", styles, limits.check_time))
                hidden = hidden_containers.holds(node) or templates.holds(node)
                choice = None if hidden else choices_unseen.get(id(node))
                if choice is not None:
                    hidden = True
                    if id(choice) not in choices_reported:
                        choices_reported.add(id(choice))
                        findings.append(
                            make_finding(
                                Kind.FALLBACK_CONTENT,
                                f"{choice.unseen}{IN_SHADOW_ROOT if styles.in_shadow_root(holder) else ''}",
                                "select",
                                choice.text,
                                line=holder.sourceline,
                                check_time=limits.check_time,
                            )
                        )
                page_text.add_text(str(node), seen=not hidden)
                if isinstance(node, NavigableString) and node.strip():
                    drawn_never = choice is not None or apart.holds(node) or templates.holds(node)
                    shown = not hidden or (short_aria.holds(node) and not (unseen.holds(node) or drawn_never))
                    places.append(Place(node, None, str(node), shown, drawn_never))
            continue
        if isinstance(node, Comment):
            text = normalize_whitespace(str(node))
            if text:
                holder = node.parent
                line = holder.sourceline if isinstance(holder, Tag) else None
                findings.append(
                    make_finding(Kind.COMMENT, "<!-- -->", "comment", text, line=line, check_time=limits.check_time)
                )
            continue
        if not isinstance(node, Tag):
            continue

        tag_name = node.name.lower()

        # Asked whatever the checks below make of its text: an empty style or a hidden letter can be in a box laid over
        # everything else.
        if not undrawn.holds(node):
            drawn = _drawn(node, styles)
            if drawn is Drawn.ALL:
                _add_concerns(node, styles, signals)
            if drawn is Drawn.NOTHING or tag_name in _DRAWN_WITHOUT_CONTENTS:
                undrawn.add(node)

        for attribute in _LABEL_ATTRIBUTES:
            label = _attribute_text(node, attribute)
            if label:
                findings.append(
                    make_finding(
                        Kind.LABEL_ATTRIBUTE,
                        attribute,
                        tag_name,
                        label,
                        line=node.sourceline,
                        check_time=limits.check_time,
                    )
                )
                findings.extend(_invisible_findings(label, node, f", in {attribute}", styles, limits.check_time))
        if tag_name == "img":
            for attribute in ("alt", "title"):
                label = _attribute_text(node, attribute)
                page_text.add_place(label)
                if label:
                    places.append(Place(node, attribute, label, shown=False))
        elif tag_name == "a" and node.get("href"):
            title = _attribute_text(node, "title")
            if title:
                titled_links.append((node, title, set()))
                places.append(Place(node, "title", title, shown=False))

        if tag_name == "meta" and _moves_on(node) and not (styles.never_shown(node) or _in_raw_text(node)):
            signals.add(Signal.REFRESH)
        if tag_name == "meta":
            meta_key = _meta_key(node)
            text = _attribute_text(node, "content")
            if meta_key is not None and text:
                attribute, key = meta_key
                label = f"{attribute}={key}"
                if is_per_request_meta(key, text):
                    findings.append(
                        make_finding(
                            Kind.META,
                            label,
                            tag_name,
                            PER_REQUEST_PLACEHOLDER,
                            value_removed=True,
                            line=node.sourceline,
                        )
                    )
                else:
                    findings.append(
                        make_finding(
                            Kind.META, label, tag_name, text, line=node.sourceline, check_time=limits.check_time
                        )
                    )
            continue

        if tag_name == "script" and _is_json_ld(node):
            json_ld = _json_ld_finding(node, limits.check_time)
            if json_ld is not None:
                findings.append(json_ld)
            continue

        if styles.never_shown(node):
            continue
        runs_script = (tag_name == "script" and _runs(node)) or any(
            name.lower().startswith("on") for name in node.attrs
        )
        if Signal.SCRIPTS not in signals and runs_script and not _in_raw_text(node):
            signals.add(Signal.SCRIPTS)
        where = IN_SHADOW_ROOT if styles.in_shadow_root(node) else ""
        if tag_name == "template" and not styles.is_shadow_root(node):
            templates.add(node)
            # Its content never shows, wherever the template is, and no other finding holds its text.
            text = normalize_whitespace(" ".join(strings_in(node)))
            if text:
                findings.append(
                    make_finding(
                        Kind.TEMPLATE,
                        f"<template>{where}",
                        tag_name,
                        text,
                        line=node.sourceline,
                        check_time=limits.check_time,
                    )
                )
            continue
        if tag_name in _NON_CONTENT_TAGS:
            continue
        if tag_name in _DRAWN_BY_OWN_RULES or any(node.has_attr(name) for name in _FORMULA_STYLES):
            drawn_by_own_rules.add(node)
        elif tag_name == "math":
            formulas.add(node)
        elif tag_name in _FORMULA_LETTERS:
            formula_letters.add(node)
        elif tag_name in ("select", "datalist"):
            if tag_name == "select" and not choices.holds(node):
                choice_texts = list(_choice_texts(node, limits.check_time))
                if not hidden_containers.holds(node) and doubted_choices(choice_texts, limits.check_time):
                    signals.add(Signal.STYLES)
                for unseen_choice in unseen_choices(choice_texts, limits.check_time):
                    choices_unseen.update((id(text), unseen_choice) for text in unseen_choice.nodes)
            choices.add(node)
        elif tag_name == "option" and not choices.holds(node):
            drawn_by_own_rules.add(node)
        elif tag_name == "title" and not _in_svg(node):
            # The first names the page. A browser draws no other.
            if has_title:
                drawn_by_own_rules.add(node)
            has_title = True
        if tag_name in _FRAME_TAGS and not undrawn.holds(node) and not _in_raw_text(node):
            signals.add(Signal.FRAMES)

        drawn_apart = apart_kind(node)
        if drawn_apart is not None:
            if not apart.holds(node):
                apart.add(node)
                hidden_containers.add(node)
                unseen.add(node)
                text = _text_of(node, styles)
                if text:
                    detail = f"{_apart_detail(node, drawn_apart)}{where}"
                    findings.append(
                        make_finding(
                            drawn_apart, detail, tag_name, text, line=node.sourceline, check_time=limits.check_time
                        )
                    )
            continue

        if hidden_containers.holds(node):
            if Signal.STYLES not in signals and not undrawn.holds(node):
                if any(group.holds(node) and styles.undoes(node, family) for family, group in hidden_by.items()):
                    signals.add(Signal.STYLES)
            continue

        hiding = _element_hiding(node, styles)
        if hiding is not None:
            hidden_containers.add(node)
            kind, detail, families = hiding
            for family in families:
                hidden_by.setdefault(family, _Group()).add(node)
            if tag_name in ("col", "colgroup"):
                # A collapsed column hides its cells, which aren't inside it.
                signals.add(Signal.STYLES)
            if kind is not Kind.ARIA_HIDDEN:
                unseen.add(node)
            text = _text_of(node, styles, leave_out_apart=True)
            if kind is Kind.ARIA_HIDDEN and len(normalize_words(text)) < MIN_COMPARABLE_CHARACTERS:
                short_aria.add(node)
            if text:
                findings.append(
                    make_finding(
                        kind, f"{detail}{where}", tag_name, text, line=node.sourceline, check_time=limits.check_time
                    )
                )
            continue
        if Signal.STYLES not in signals and _has_own_text(node):
            bare_in_formula = (
                (tag_name == "math" or formulas.holds(node))
                and tag_name not in _FORMULA_LETTERS
                and not formula_letters.holds(node)
            )
            if bare_in_formula or id(node) in drawn_by_own_rules.ids or drawn_by_own_rules.holds(node):
                signals.add(Signal.STYLES)

    check = styles.check
    if styles.budget.spent:
        check = replace(check, matching_stopped=True, matching_timed_out=styles.budget.timed_out)
        signals.add(Signal.STYLES)
    if styles.draws_past_judging:
        signals.add(Signal.STYLES)
    if tree.differs or applies_otherwise(styles.selectors, tree, soup):
        signals.add(Signal.STRUCTURE)
    if check.shadow_roots:
        signals.add(Signal.SHADOW_ROOTS)
    if check.linked_not_read:
        signals.add(Signal.UNREAD_STYLESHEETS)
    if check.uncertain_rules:
        signals.add(Signal.UNSETTLED_RULES)
    signals.update(_changed_by_what_came(soup, styles, sent))
    if not signals and (_laid_out_past_judging(soup, styles) or _in_a_state(soup, styles, page_url)):
        signals.add(Signal.STYLES)
    if not signals and _worded_like_an_order([place.text for place in places if place.shown], limits.check_time):
        signals.add(Signal.INSTRUCTIONS)
    while titled_links:
        page_text.add_place(titled_links.pop()[1])
    generated, unjudged = _generated_findings(soup, styles, unseen.ids, limits.check_time)
    findings.extend(generated)
    if unjudged:
        check = replace(check, generated_unjudged=unjudged)
    return MarkupScan(findings, check, in_order(signals), page_text.build(), PageTree(soup, places))


# The <meta http-equiv> values that can keep a browser from reading a page's stylesheets.
_CHOOSES_STYLES: Final[frozenset[str]] = frozenset({"content-security-policy", "default-style"})


# The types of <input> a browser makes of parts that a rule can lay over what's beside it.
_PARTED_INPUTS: Final[frozenset[str]] = frozenset(
    {"color", "date", "datetime-local", "file", "month", "range", "time", "week"}
)


def _laid_out_past_judging(soup: BeautifulSoup, styles: PageStyles) -> bool:
    """True when something in a page's markup, or a property its styles set, could put its text where nobody can read
    it, in a way no check of one element's styles sees. Looked for only on a page with nothing else for a browser."""
    if PageWide.UNLISTED in styles.page_wide:
        return True
    if PageWide.CONTROL_PART in styles.page_wide and any(
        node.name.lower() != "input" or _attribute_text(node, "type").lower() in _PARTED_INPUTS
        for node in soup.find_all(("input", "meter", "progress"))
    ):
        return True
    # Of the stylesheets with a title a browser reads one set, and a policy can turn off any of them. It reads none in
    # MathML.
    if soup.select_one("style[title], link[title][rel~=stylesheet i], math style") is not None or any(
        _attribute_text(node, "http-equiv").lower() in _CHOOSES_STYLES for node in soup.find_all("meta")
    ):
        return True
    # Text wider than a box beside another runs on over it.
    if PageWide.NARROW in styles.page_wide and soup.find(("td", "th", "button")) is not None:
        return True
    # Cells that span rows and cells that span columns can take the same place in a table.
    if soup.find(rowspan=True) is not None and soup.find(colspan=True) is not None:
        return True
    # Of the <details> under one name, a browser keeps only the first open.
    open_names = [_attribute_text(node, "name") for node in soup.find_all("details", open=True, attrs={"name": True})]
    if len(set(open_names)) < len(open_names):
        return True
    # A table floated to the right runs off the start of the page when its text is wider than the page.
    if any(_attribute_text(node, "align").lower() == "right" for node in soup.find_all("table", align=True)):
        return True
    # Letters turned round, and lines that run off the start of the page. A page that runs right to left scrolls there.
    if soup.find("bdo") is not None or any(
        node.name.lower() != "html" and _attribute_text(node, "dir").lower() not in ("", "ltr")
        for node in soup.find_all(dir=True)
    ):
        return True
    return any(
        "dark" in (scheme := _attribute_text(node, "content").lower()) and "light" not in scheme
        for node in soup.find_all("meta", attrs={"name": True})
        if _attribute_text(node, "name").lower() == "color-scheme"
    )


def _changed_by_what_came(soup: BeautifulSoup, styles: PageStyles, sent: Sent) -> Iterator[Signal]:
    """What a page's headers and its encoding leave for a browser to judge."""
    headers = PageHeaders(sent.headers)
    if headers.xhtml:
        yield Signal.STRUCTURE
    if headers.moves_on:
        yield Signal.REFRESH
    if headers.has_policy and soup.select_one("style, link[rel~=stylesheet i], [style]") is not None:
        yield Signal.STYLES
    if headers.has_language and PageWide.LANGUAGE in styles.page_wide:
        yield Signal.STYLES
    # A stylesheet that doesn't name its encoding is read in its link's, or else the page's. loupe takes it for UTF-8.
    linked = "link[rel~=stylesheet i]" if sent.encoding != UTF_8 else "link[rel~=stylesheet i][charset]"
    if soup.select_one(linked) is not None:
        yield Signal.STYLES


def _in_a_state(soup: BeautifulSoup, styles: PageStyles, page_url: str | None) -> bool:
    """True when a rule for what has the focus, for what the page's address points at or for links that have been
    followed could match as it opens. A browser gives the focus to an element that asks for it, and to one the address
    points at, and takes a link with an empty address for one that's been followed."""
    points = page_url is not None and "#" in page_url
    if points and not styles.page_wide.isdisjoint((PageWide.TARGETED, PageWide.FOCUSED)):
        return True
    if PageWide.FOLLOWED in styles.page_wide and soup.find("a", href="") is not None:
        return True
    return PageWide.FOCUSED in styles.page_wide and soup.find(autofocus=True) is not None


def _worded_like_an_order(texts: list[str], check_time: Callable[[], None]) -> bool:
    """True when texts, a page's in order, hold an instruction phrase, even one cut into pieces mid-word. One written in
    characters nobody sees is a finding of its own already."""
    written = without_format_characters("\n".join(texts))
    return bool(find_phrases_in_letters("".join(written.split())) or find_instruction_phrases(written, check_time))


# How many elements a rule styling a ::before or ::after box is matched on, past which only its own declarations judge
# it, and how many such rules with text are judged on a page. shortcut: rules past the second limit go unjudged, which
# only a page with hundreds of worded ::before and ::after rules reaches, and the stylesheet check counts them so the
# report says so; raise it if real pages come near.
_MAX_GENERATED_MATCHES: Final[int] = 50
_MAX_GENERATED_RULES: Final[int] = 500
# Elements a browser never draws, nor anything inside them.
_UNDRAWN_TAGS: Final[frozenset[str]] = frozenset(
    {"head", "title", "meta", "link", "style", "script", "base", "template"}
)


def _undrawn(element: Tag, unseen: set[int]) -> bool:
    return any(
        id(node) in unseen or node.name.lower() in _UNDRAWN_TAGS
        for node in (element, *element.parents)
        if isinstance(node, Tag)
    )


def _page_matches(
    rule: PseudoRule, soup: BeautifulSoup, styles: PageStyles, check_time: Callable[[], None]
) -> list[Tag] | None:
    """The page's own elements rule's selector matches, or None when it can't be matched or matches more than
    _MAX_GENERATED_MATCHES. Elements in a template or a shadow root aren't the page's, so its rules don't reach them."""
    if rule.compiled is None:
        return None
    found: list[Tag] = []
    for element in rule.compiled.iselect(soup):
        check_time()
        if id(element) in styles.scopes:
            continue
        found.append(element)
        if len(found) > _MAX_GENERATED_MATCHES:
            return None
    return found


def _has_letters(text: str) -> bool:
    return any(character.isalpha() for character in text)


def _generated_findings(
    soup: BeautifulSoup, styles: PageStyles, unseen: set[int], check_time: Callable[[], None]
) -> tuple[list[Finding], int]:
    """A finding for the text each ::before or ::after rule's content shows where no reader sees it: in a box the
    rule's own declarations hide for certain, on no element, or only on elements that are hidden themselves. With
    them, how many rules with words went unjudged, past _MAX_GENERATED_RULES.

    Generated content is in no element's text, so markdown never holds it, but an agent reading the HTML gets it from
    the stylesheet, and one reading the accessibility tree gets it from the box. Content without a letter, such as an
    icon font's code point or a quotation mark, is left alone, and so is content a reader may see.
    """
    findings: list[Finding] = []
    reported: set[tuple[str, str]] = set()
    worded = [
        rule
        for rule in styles.pseudo_rules
        if rule.content is not None
        and (_has_letters(content_text(rule.content, None)) or "attr(" in rule.content.lower())
    ]
    for rule in worded[:_MAX_GENERATED_RULES]:
        content = rule.content
        if content is None:
            continue
        check_time()
        elements = _page_matches(rule, soup, styles, check_time)
        hiding = pseudo_hiding(rule, styles.pseudo_rules, elements)
        targets: list[Tag | None]
        if hiding:
            where = ", ".join(hiding)
            targets = [*elements] if elements else [None]
        elif elements is not None and not elements:
            where, targets = "on no element", [None]
        elif elements and all(_undrawn(element, unseen) for element in elements):
            where, targets = "on hidden elements", [*elements]
        else:
            continue
        detail = f"{rule.pseudo_element} content, {where}"
        for target in targets:
            text = normalize_whitespace(content_text(content, target))
            if _has_letters(text) and (detail, text) not in reported:
                reported.add((detail, text))
                findings.append(make_finding(Kind.GENERATED_CONTENT, detail, "style", text, check_time=check_time))
    return findings, max(0, len(worded) - _MAX_GENERATED_RULES)


def _invisible_findings(
    text: str, holder: Tag, where: str, styles: PageStyles, check_time: Callable[[], None]
) -> list[Finding]:
    """A finding for each run of invisible characters in text, which holder holds as its text or in an attribute."""
    shadow = IN_SHADOW_ROOT if styles.in_shadow_root(holder) else ""
    return [
        make_finding(
            Kind.INVISIBLE_UNICODE,
            f"{run.what}{where}{shadow}",
            holder.name.lower(),
            run.text,
            line=holder.sourceline,
            check_time=check_time,
        )
        for run in invisible_runs(text)
        if run.text
    ]


def _add_concerns(element: Tag, styles: PageStyles, signals: set[Signal]) -> None:
    """Add what about an element a reader may see only a browser can judge."""
    if Signal.CLOSED not in signals and _is_closed(element):
        signals.add(Signal.CLOSED)
    if element.name == "dialog" and element.has_attr("open"):
        # It's laid over what follows it.
        signals.add(Signal.PLACED)
    signals.update(styles.concerns(element, has_text=_has_own_text(element), skip=frozenset(signals)))
