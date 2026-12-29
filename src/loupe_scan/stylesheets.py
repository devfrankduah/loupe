"""Work out which elements a page's styles hide, without a browser: the markup scan's stylesheet check.

The check reads the style attribute of every element, the page's <style>
blocks and, when the caller can fetch them, up to MAX_LINKED_STYLESHEETS
stylesheets linked from the page's own host. It applies their rules with
selector matching and the cascade (importance, the style attribute,
specificity, then order) for the simple ways CSS hides text: display:none,
visibility:hidden, opacity:0, font-size:0, an offset or text-indent of
1000px or more off the page, and clip or clip-path that leaves nothing
showing. It also flags text coloured like its background, with a WCAG
contrast ratio under 1.5:1, where the styles declare both the text's colour,
on the element or inherited, and a solid background behind it; a colour it
can't read, an image or a gradient of several colours leaves it unjudged.

A shadow root declared in the HTML, with <template shadowrootmode>, is
checked with the <style> blocks and linked stylesheets inside it, and the
page's own rules don't reach it, as in a browser. Its selectors are matched
in a copy of the shadow root on its own, so they can't see past it. That's
partial too: :host, ::slotted and ::part rules can't be matched, the colours
the host passes down aren't followed, and the host's own children are judged
as if every one of them were slotted in.

It's a partial check, and it would rather miss hidden text than report text
a reader can see. Rules it can't be sure apply to the 1280 by 800 desktop
viewport the rendered scan uses never hide anything here, and when one of
them could show an element another rule hides, the element isn't reported.
Those are rules inside @supports, @layer, @container and @scope, media
queries asking about anything but the media type, width, height and
orientation, and selectors that can't be matched. A hiding property set to
a value it can't read, such as calc() anywhere but a font size of px, em,
rem and vw, a typo or an escaped keyword, is treated the same way, since a
browser drops a value it can't parse and keeps the declaration before it. It doesn't follow @import, read stylesheets from
other hosts, resolve var() or lay the page out, and it can't see what
scripts do. A rendered scan checks all of that in a real browser.
"""

from __future__ import annotations

import bisect
import copy
import functools
import math
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Final, Protocol
from urllib.parse import urljoin, urlsplit

import soupsieve
from bs4 import BeautifulSoup, Tag
from soupsieve.__meta__ import __version_info__ as soupsieve_version

from loupe_scan.errors import PageFetchError
from loupe_scan.selectors import ElementNames, QuickSelector, read_quick_selector
from loupe_scan.signals import Signal

# The rendered scan's viewport (RenderSettings), which media queries are judged against.
ASSUMED_VIEWPORT_WIDTH_PX: Final[float] = 1280.0
ASSUMED_VIEWPORT_HEIGHT_PX: Final[float] = 800.0
MAX_LINKED_STYLESHEETS: Final[int] = 5

# Offsets at or beyond this many pixels to the left or top push content far
# outside any real viewport. Smaller negative offsets are common in normal
# layouts (pulling a badge over a border, for example) and would be noise.
OFFSCREEN_THRESHOLD_PX: Final[float] = 1000.0
# Browsers resolve em and rem against the font size; 16px is the default
# root size and is close enough for deciding whether something is off-screen.
PX_PER_EM: Final[float] = 16.0

# A CSS number, in ASCII digits as CSS writes them: Python's \d takes other scripts' digits too, which no browser reads.
_CSS_NUMBER: Final[str] = r"[+-]?(?:[0-9]+\.[0-9]+|[0-9]+|\.[0-9]+)(?:e[+-]?[0-9]+)?"
_LENGTH_PATTERN: Final[re.Pattern[str]] = re.compile(rf"^({_CSS_NUMBER})([a-z%]*)$")
_OFFSET_PROPERTIES: Final[tuple[str, ...]] = ("left", "top", "right", "bottom")
# The properties whose values can hide an element. Shorthands are expanded into these.
HIDING_PROPERTIES: Final[frozenset[str]] = frozenset(
    {
        "display",
        "visibility",
        "opacity",
        "font-size",
        "position",
        "text-indent",
        "clip",
        "clip-path",
        *_OFFSET_PROPERTIES,
    }
)
# The properties the colour check reads: the text's colour and what's painted behind it.
COLOUR_PROPERTIES: Final[frozenset[str]] = frozenset({"color", "background-color", "background-image"})
# What only a browser can judge: where an element is placed, and styles that can hide text in ways the checks
# don't evaluate. loupe_scan.signals names them, for fetch_page's auto mode.
_MARGINS: Final[tuple[str, ...]] = ("margin-top", "margin-right", "margin-bottom", "margin-left")
# The same margins and offsets named by the direction text runs in. A value can hold both ends.
_LOGICAL_MARGINS: Final[tuple[str, ...]] = tuple(
    f"margin-{axis}{end}" for axis in ("inline", "block") for end in ("", "-start", "-end")
)
_LOGICAL_OFFSETS: Final[tuple[str, ...]] = tuple(
    f"inset-{axis}{end}" for axis in ("inline", "block") for end in ("", "-start", "-end")
)
_GRID_PLACEMENT: Final[frozenset[str]] = frozenset(
    {
        "grid-area",
        "grid-row",
        "grid-column",
        "grid-row-start",
        "grid-row-end",
        "grid-column-start",
        "grid-column-end",
    }
)
# Values of background-clip that leave a background behind the text. The others paint it only where the letters or the
# borders are.
_BEHIND_TEXT: Final[frozenset[str]] = frozenset({"border-box", "padding-box", "content-box"})
_TRANSFORMS: Final[frozenset[str]] = frozenset({"transform", "translate", "rotate", "scale", "offset", "offset-path"})
_PAINT_EFFECTS: Final[dict[str, frozenset[str]]] = {
    # Each property, and the values that leave text alone.
    "filter": frozenset({"none"}),
    "backdrop-filter": frozenset({"none"}),
    "mix-blend-mode": frozenset({"normal"}),
    "mask": frozenset({"none"}),
    "mask-image": frozenset({"none"}),
    "-webkit-mask": frozenset({"none"}),
    "-webkit-mask-image": frozenset({"none"}),
    "-webkit-mask-box-image": frozenset({"none"}),
    "-webkit-mask-box-image-source": frozenset({"none"}),
    "border-image": frozenset({"none"}),
    "border-image-source": frozenset({"none"}),
    "font-size-adjust": frozenset({"none"}),
    "-webkit-text-security": frozenset({"none"}),
    "content-visibility": frozenset({"visible"}),
    "background-clip": _BEHIND_TEXT,
    "-webkit-text-fill-color": frozenset({"currentcolor", "inherit", "initial", "unset"}),
    "contain": frozenset({"none", "layout", "style", "size", "inline-size"}),
}
# What squeezes letters together or draws over them, by how much of it leaves them readable: see _drawn_unreadable.
_BORDERS: Final[tuple[str, ...]] = tuple(
    f"border{side}{part}"
    for side in (
        "",
        "-top",
        "-right",
        "-bottom",
        "-left",
        "-block",
        "-block-start",
        "-block-end",
        "-inline",
        "-inline-start",
        "-inline-end",
    )
    for part in ("", "-width")
)
_HEIGHTS: Final[tuple[str, ...]] = ("height", "max-height", "block-size", "max-block-size")
_STROKES: Final[tuple[str, ...]] = ("-webkit-text-stroke", "-webkit-text-stroke-width")
_DECORATIONS: Final[tuple[str, ...]] = ("text-decoration", "text-decoration-thickness", "-webkit-text-decoration")
_OUTLINES: Final[tuple[str, ...]] = ("outline", "outline-width")
# How far, in pixels, letters and words can be drawn together before they run over each other. A space is about 4 wide.
_TIGHTEST_SPACING: Final[dict[str, float]] = {"letter-spacing": -0.5, "word-spacing": -5}
# And how far apart, past which they're scattered over the page.
_WIDEST_SPACING_PX: Final[float] = 24.0
_ANIMATIONS: Final[tuple[str, ...]] = ("animation", "animation-name", "-webkit-animation", "-webkit-animation-name")
_SIGNAL_PROPERTIES: Final[frozenset[str]] = frozenset(
    {
        "z-index",
        "overflow-x",
        "overflow-y",
        "zoom",
        *_TIGHTEST_SPACING,
        "line-height",
        "outline-offset",
        "box-shadow",
        "text-shadow",
        "content",
        *_MARGINS,
        *_LOGICAL_MARGINS,
        *_LOGICAL_OFFSETS,
        *_GRID_PLACEMENT,
        *_TRANSFORMS,
        *_PAINT_EFFECTS,
        *_BORDERS,
        *_HEIGHTS,
        *_STROKES,
        *_DECORATIONS,
        *_OUTLINES,
        *_ANIMATIONS,
    }
)
_JUDGED_PROPERTIES: Final[frozenset[str]] = HIDING_PROPERTIES | COLOUR_PROPERTIES
_COLLECTED_PROPERTIES: Final[frozenset[str]] = _JUDGED_PROPERTIES | _SIGNAL_PROPERTIES
# The shorthands _longhands() expands into those.
_SHORTHANDS: Final[frozenset[str]] = frozenset(
    {"background", "-webkit-background-clip", "font", "inset", "margin", "overflow", "all"}
)
# What no value of can hide text, move it or draw over it, on a page with nothing else past judging. A page that sets
# anything beyond these and the properties above needs a browser, whatever it is: a list of what hides text would
# always be missing one, under a prefix, an old name or a name a newer browser added.
_HARMLESS_PROPERTIES: Final[frozenset[str]] = frozenset(
    """accent-color appearance border-collapse border-spacing box-sizing -webkit-box-sizing caret-color clear cursor
    empty-cells font-family font-feature-settings font-kerning font-optical-sizing font-stretch font-style font-synthesis
    font-variation-settings font-weight -webkit-font-smoothing hyphens image-rendering line-break
    list-style-position list-style-type max-width min-height min-width object-fit object-position orphans
    outline-color outline-style overflow-wrap padding padding-block padding-block-end padding-block-start padding-bottom
    padding-inline padding-inline-end padding-inline-start padding-left padding-right padding-top pointer-events
    print-color-adjust -webkit-print-color-adjust quotes resize tab-size -webkit-tap-highlight-color text-align
    text-decoration-color text-decoration-line text-decoration-skip-ink text-decoration-style text-rendering
    text-size-adjust -webkit-text-size-adjust text-transform text-underline-offset text-underline-position text-wrap
    touch-action user-select -webkit-user-select vertical-align white-space widows width word-break word-wrap""".split()
)
# The same, by how their names start or end. No browser that draws text for loupe reads the prefixed ones.
_HARMLESS_NAMES: Final[re.Pattern[str]] = re.compile(
    r"(?:-moz-|-ms-|-o-|mso-|break-|page-break-|font-variant|overscroll-|scroll-(?:behavior|margin|padding)|scrollbar-|transition).*"
    r"|border-.*(?:color|style|radius)"
)
_HARMLESS_SCHEMES: Final[frozenset[str]] = frozenset({"normal", "light", "only light", "light only", "light dark"})
_UNSET: Final[frozenset[str]] = frozenset(
    {"none", "normal", "auto", "initial", "unset", "inherit", "revert", "revert-layer"}
)
# What an @font-face can draw a font's letters at another size or height with.
_FONT_METRICS: Final[tuple[str, ...]] = ("size-adjust", "ascent-override", "descent-override", "line-gap-override")
# Elements whose own height isn't one their text can run out of: pictures and the like, fields, and a table's parts,
# which grow to hold what's in them. What runs out of the whole page covers nothing.
_NEVER_OUTGROWN: Final[frozenset[str]] = frozenset(
    """audio body br canvas col colgroup embed frame hr html iframe img input meter object picture progress select
    source svg table tbody td textarea tfoot th thead tr track video""".split()
)
# Elements a browser draws as blocks. Any other, one it doesn't know included, is drawn in a line of text.
_BLOCK_TAGS: Final[frozenset[str]] = frozenset(
    """address article aside blockquote body caption center col colgroup dd details dialog dir div dl dt fieldset
    figcaption figure footer form h1 h2 h3 h4 h5 h6 header hgroup hr html legend li listing main menu nav ol
    optgroup option p plaintext pre search section summary table tbody td tfoot th thead tr ul xmp""".split()
)
# A selector whose last part names one of those blocks, as "body" and "main > p.note" do.
_FOR_A_BLOCK: Final[re.Pattern[str]] = re.compile(
    rf"(?:^|[\s>+~])(?:{'|'.join(sorted(_BLOCK_TAGS))})(?![\w-])[^\s>+~]*$", re.IGNORECASE
)
# Pseudo-elements a page's own text is in, whose styles aren't any element's.
_HOLDS_TEXT: Final[re.Pattern[str]] = re.compile(r"::details-content\b", re.IGNORECASE)
# Text whose contrast with the colour behind it is under this ratio is too
# faint to see: the same threshold as the rendered scan's, in visibility.js.
MIN_CONTRAST: Final[float] = 1.5
CONTRAST_REASON: Final[str] = "coloured like its background"
# The CSS level 1 colour names. Any other name leaves a colour unjudged.
_NAMED_COLOURS: Final[dict[str, tuple[int, int, int]]] = {
    "black": (0, 0, 0),
    "silver": (192, 192, 192),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "white": (255, 255, 255),
    "maroon": (128, 0, 0),
    "red": (255, 0, 0),
    "purple": (128, 0, 128),
    "fuchsia": (255, 0, 255),
    "green": (0, 128, 0),
    "lime": (0, 255, 0),
    "olive": (128, 128, 0),
    "yellow": (255, 255, 0),
    "navy": (0, 0, 128),
    "blue": (0, 0, 255),
    "teal": (0, 128, 128),
    "aqua": (0, 255, 255),
}
_HEX_COLOUR: Final[re.Pattern[str]] = re.compile(r"#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})")
_CHANNEL: Final[str] = rf"({_CSS_NUMBER}%?)"
# rgb() as browsers read it: commas between all four values, the three channels all numbers or all percentages, or
# spaces between the channels, with a slash before the alpha. A value that mixes the two is dropped.
_RGB_WITH_COMMAS: Final[re.Pattern[str]] = re.compile(
    rf"rgba?\(\s*{_CHANNEL}\s*,\s*{_CHANNEL}\s*,\s*{_CHANNEL}\s*(?:,\s*{_CHANNEL}\s*)?\)"
)
_RGB_WITH_SPACES: Final[re.Pattern[str]] = re.compile(
    rf"rgba?\(\s*{_CHANNEL}\s+{_CHANNEL}\s+{_CHANNEL}\s*(?:/\s*{_CHANNEL}\s*)?\)"
)
_GRADIENT: Final[re.Pattern[str]] = re.compile(r"(?:repeating-)?(?:linear|radial|conic)-gradient\((.*)\)")
# Vendor-prefixed gradients, which the colour check reads as a picture it can't judge.
_PREFIXED_GRADIENT: Final[re.Pattern[str]] = re.compile(
    r"-(?:webkit|moz|ms|o)-(?:(?:repeating-)?(?:linear|radial)-)?gradient\("
)
# What the background shorthand holds besides a colour and an image: the image's absence, its position and size and
# the slash between them, how it repeats and scrolls, and the boxes it's drawn in and clipped to.
_BACKGROUND_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "none",
        "left",
        "right",
        "center",
        "top",
        "bottom",
        "auto",
        "cover",
        "contain",
        "repeat",
        "repeat-x",
        "repeat-y",
        "no-repeat",
        "space",
        "round",
        "scroll",
        "fixed",
        "local",
        "border-box",
        "padding-box",
        "content-box",
        "text",
        "border-area",
    }
)
_IMAGE_FUNCTIONS: Final[tuple[str, ...]] = (
    "url(",
    "image(",
    "image-set(",
    "-webkit-image-set(",
    "cross-fade(",
    "-webkit-cross-fade(",
    "element(",
    "-moz-element(",
    "paint(",
    "src(",
)
# Values that set a background back to its initial value, transparent and with no image: background isn't inherited,
# and browsers' own stylesheets give ordinary elements none.
_RESETTING_KEYWORDS: Final[frozenset[str]] = frozenset({"initial", "unset", "revert", "revert-layer"})
# Functions that give a length in a position or a size.
_MATH_FUNCTIONS: Final[tuple[str, ...]] = ("calc(", "-webkit-calc(", "-moz-calc(", "min(", "max(", "clamp(", "env(")
# About how much smaller than the text around it a browser draws what's in these elements, a formula's parts included.
_SHRINKING_TAGS: Final[dict[str, float]] = {
    **dict.fromkeys(("small", "sub", "sup"), 0.83),
    "rt": 0.5,
    **dict.fromkeys(
        ("mfrac", "mmultiscripts", "mover", "mroot", "msub", "msubsup", "msup", "munder", "munderover"), 0.7
    ),
}
_FONT_SIZE_KEYWORDS: Final[frozenset[str]] = frozenset(
    {"xx-small", "x-small", "small", "medium", "large", "x-large", "xx-large", "xxx-large", "larger", "smaller", "math"}
)
# Elements a page often hides whole in its stylesheet until a script shows
# them, against a flash of unstyled content. The markup can't tell that from
# hiding, and calling the whole page hidden would empty strip mode's markdown.
_WHOLE_PAGE_ELEMENTS: Final[frozenset[str]] = frozenset({"html", "body"})
# Pseudo-elements written with one colon, as CSS 2 allowed.
_LEGACY_PSEUDO_ELEMENTS: Final[frozenset[str]] = frozenset({"before", "after", "first-line", "first-letter"})
# Pseudo-classes whose specificity is that of their most specific argument.
_FORWARDING_PSEUDO_CLASSES: Final[frozenset[str]] = frozenset(
    {"is", "not", "has", "matches", "-webkit-any", "-moz-any"}
)
# At-rules whose blocks hold no rule for an element. Every other one but @media, such as @supports, @layer,
# @starting-style and any this doesn't know, holds rules that may or may not apply, which the markup can't settle.
_AT_RULES_WITHOUT_RULES: Final[frozenset[str]] = frozenset(
    {
        "charset",
        "color-profile",
        "counter-style",
        "font-face",
        "font-feature-values",
        "font-palette-values",
        "function",
        "import",
        "namespace",
        "page",
        "position-try",
        "view-transition",
        "viewport",
        "-ms-viewport",
        "-o-viewport",
    }
)
_KEYFRAMES: Final[frozenset[str]] = frozenset({"keyframes", "-webkit-keyframes", "-moz-keyframes", "-o-keyframes"})
_NO_MEDIA_TYPES: Final[frozenset[str]] = frozenset(
    {"print", "speech", "tty", "tv", "projection", "handheld", "braille", "embossed", "aural"}
)

Specificity = tuple[int, int, int]
# (important, from the style attribute, specificity, the rule's order, the declaration's place in it): the higher
# key wins, as in the cascade, so of two declarations of a property in one rule the later wins.
_CascadeKey = tuple[bool, bool, Specificity, int, int]
_MOST_SPECIFIC: Final[Specificity] = (1_000_000, 0, 0)


class StylesheetSource(Protocol):
    def fetch_stylesheet(self, url: str) -> str:
        """The stylesheet's text. Raises PageFetchError when it can't be read."""
        ...


@dataclass(frozen=True)
class StylesheetCheck:
    """What the stylesheet check read of one page. It's always partial: see the module docstring."""

    # <style> blocks read.
    style_blocks: int = 0
    # Stylesheets linked from the page's own host, fetched and read.
    linked_read: int = 0
    # Linked from another host, past MAX_LINKED_STYLESHEETS, through @import, with no way to fetch them, or failed.
    linked_not_read: int = 0
    # Rules bearing on hiding that it couldn't be sure apply.
    uncertain_rules: int = 0
    # Shadow roots declared in the HTML, each checked with its own styles. style_blocks and the linked counts
    # include theirs.
    shadow_roots: int = 0
    # True when matching selectors used up the page's MatchBudget, so the rules it didn't try counted as rules that
    # might apply.
    matching_stopped: bool = False
    # True when it was MAX_MATCHING_SECONDS that stopped the matching, before the count did, so the result depends on
    # how fast the machine ran and can differ from run to run.
    matching_timed_out: bool = False
    # ::before and ::after rules whose content has words, past the most a page gets judged, which went unjudged.
    generated_unjudged: int = 0

    def to_dict(self) -> dict[str, int | bool]:
        """The counts by field name, as the JSON's stylesheet_check gives them."""
        return {
            "style_blocks": self.style_blocks,
            "linked_read": self.linked_read,
            "linked_not_read": self.linked_not_read,
            "uncertain_rules": self.uncertain_rules,
            "shadow_roots": self.shadow_roots,
            "matching_stopped": self.matching_stopped,
            "matching_timed_out": self.matching_timed_out,
            "generated_unjudged": self.generated_unjudged,
        }

    def description(self) -> str:
        """The counts as the terminal summary words them."""
        text = (
            f"partial check of {_count(self.style_blocks, '<style> block')} and "
            f"{_count(self.linked_read, 'linked stylesheet')}; {self.linked_not_read:,} linked not read, "
            f"{_count(self.uncertain_rules, 'rule')} it couldn't be sure of"
        )
        if self.shadow_roots:
            text += (
                f"; {_count(self.shadow_roots, 'shadow root')} checked with its own styles, "
                "partially (no :host, ::slotted or slots)"
            )
        if self.matching_timed_out:
            text += f"; it {TIMED_OUT_MATCHING}"
        elif self.matching_stopped:
            text += f"; it {STOPPED_MATCHING}"
        if self.generated_unjudged:
            text += f"; {unjudged_generated_rules(self.generated_unjudged)}"
        return text


def unjudged_generated_rules(count: int) -> str:
    """How a report words count ::before and ::after rules with words left unjudged, in its stylesheet line or a note."""
    return f"{_count(count, 'more ::before or ::after rule')} with words went unjudged, past the most loupe judges on a page"


def _count(number: int, noun: str) -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


# Values


def length_in_px(value: str) -> float | None:
    match = _LENGTH_PATTERN.match(value)
    if match is None:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit in ("", "px"):
        return number
    if unit in ("em", "rem"):
        return number * PX_PER_EM
    return None


def _is_zero_quantity(value: str) -> bool:
    match = _LENGTH_PATTERN.match(value)
    return match is not None and float(match.group(1)) == 0.0


# Font sizes written with calc(), min(), max() and clamp()

# What a font size's math may use: px, em and rem, counted as PX_PER_EM, vw, a hundredth of the assumed viewport's
# width, and plain numbers to multiply or divide by. Anything else, a percentage, another unit, var() or a constant
# such as pi, leaves the value to a browser.
_MATH_UNITS_PX: Final[dict[str, float]] = {
    "": 1.0,
    "px": 1.0,
    "em": PX_PER_EM,
    "rem": PX_PER_EM,
    "vw": ASSUMED_VIEWPORT_WIDTH_PX / 100,
}
_FONT_SIZE_FUNCTIONS: Final[tuple[str, ...]] = ("calc(", "min(", "max(", "clamp(")
_MATH_TOKEN: Final[re.Pattern[str]] = re.compile(
    rf"(\s*)(?:(?P<number>{_CSS_NUMBER})(?P<unit>[a-z%]*)|(?P<function>calc|min|max|clamp)\(|(?P<symbol>[()+\-*/,]))"
)
# Deeper than this, a value is left to a browser rather than read with ever more recursion.
_MAX_MATH_NESTING: Final[int] = 32


class _Unreadable(Exception):
    """The math is something the evaluator doesn't read, or something no browser keeps."""


@dataclass(frozen=True)
class _MathToken:
    kind: str
    text: str
    spaced_before: bool
    amount: float = 0.0
    is_length: bool = False


def _math_tokens(value: str) -> list[_MathToken]:
    tokens: list[_MathToken] = []
    position = 0
    # Where only white space is left, found once: slicing the rest after each token took time growing with the
    # square of the value's length.
    content_end = len(value.rstrip())
    while position < len(value):
        match = _MATH_TOKEN.match(value, position)
        if match is None or match.end() == position:
            raise _Unreadable
        spaced = bool(match.group(1)) or position == 0
        if match.group("number") is not None:
            unit = match.group("unit")
            if unit not in _MATH_UNITS_PX:
                raise _Unreadable
            amount = float(match.group("number")) * _MATH_UNITS_PX[unit]
            tokens.append(_MathToken("value", match.group(0).strip(), spaced, amount, unit != ""))
        elif match.group("function") is not None:
            tokens.append(_MathToken("function", match.group("function"), spaced))
        else:
            tokens.append(_MathToken(match.group("symbol"), match.group("symbol"), spaced))
        position = match.end()
        if position >= content_end:
            position = len(value)
    return tokens


class _MathReader:
    """Reads one calc(), min(), max() or clamp() as CSS Values 4 types it, to an amount in px and whether it's a length.

    + and - need whitespace on both sides, a length adds only to a length, at least one side of * is a number, and
    the right of / is a number other than 0. A browser drops anything else, so anything else is unreadable.
    """

    def __init__(self, tokens: list[_MathToken]) -> None:
        self._tokens = tokens
        self._next = 0

    def _peek(self) -> _MathToken | None:
        return self._tokens[self._next] if self._next < len(self._tokens) else None

    def _take(self, kind: str) -> _MathToken:
        token = self._peek()
        if token is None or token.kind != kind:
            raise _Unreadable
        self._next += 1
        return token

    def whole(self) -> tuple[float, bool]:
        result = self._function(0)
        if self._peek() is not None:
            raise _Unreadable
        return result

    def _function(self, depth: int) -> tuple[float, bool]:
        if depth > _MAX_MATH_NESTING:
            raise _Unreadable
        name = self._take("function").text
        arguments = [self._sum(depth)]
        while (token := self._peek()) is not None and token.kind == ",":
            self._next += 1
            arguments.append(self._sum(depth))
        self._take(")")
        if len({is_length for _, is_length in arguments}) != 1:
            raise _Unreadable
        is_length = arguments[0][1]
        amounts = [amount for amount, _ in arguments]
        if name == "calc" and len(amounts) == 1:
            return amounts[0], is_length
        if name == "min":
            return min(amounts), is_length
        if name == "max":
            return max(amounts), is_length
        if name == "clamp" and len(amounts) == 3:
            # As CSS defines it: the larger of the minimum and the smaller of the other two.
            return max(amounts[0], min(amounts[1], amounts[2])), is_length
        raise _Unreadable

    def _sum(self, depth: int) -> tuple[float, bool]:
        amount, is_length = self._product(depth)
        while (token := self._peek()) is not None and token.kind in ("+", "-"):
            following = self._tokens[self._next + 1] if self._next + 1 < len(self._tokens) else None
            if not token.spaced_before or following is None or not following.spaced_before:
                raise _Unreadable
            self._next += 1
            other, other_is_length = self._product(depth)
            if other_is_length != is_length:
                raise _Unreadable
            amount = amount + other if token.kind == "+" else amount - other
        return amount, is_length

    def _product(self, depth: int) -> tuple[float, bool]:
        amount, is_length = self._value(depth)
        while (token := self._peek()) is not None and token.kind in ("*", "/"):
            self._next += 1
            other, other_is_length = self._value(depth)
            if token.kind == "*":
                if is_length and other_is_length:
                    raise _Unreadable
                amount, is_length = amount * other, is_length or other_is_length
            else:
                if other_is_length or other == 0:
                    raise _Unreadable
                amount = amount / other
        return amount, is_length

    def _value(self, depth: int) -> tuple[float, bool]:
        token = self._peek()
        if token is None:
            raise _Unreadable
        if token.kind == "value":
            self._next += 1
            return token.amount, token.is_length
        if token.kind == "function":
            return self._function(depth + 1)
        if token.kind == "(":
            if depth + 1 > _MAX_MATH_NESTING:
                raise _Unreadable
            self._next += 1
            result = self._sum(depth + 1)
            self._take(")")
            return result
        raise _Unreadable


def font_size_math_px(value: str) -> float | None:
    """The font size calc(), min(), max() or clamp() gives, in px, or None when it's math the evaluator doesn't read.

    em counts as PX_PER_EM, though a browser takes the parent's size, and vw as a hundredth of the assumed viewport's
    width. A negative result is 0, as a browser clamps it.
    """
    if not value.startswith(_FONT_SIZE_FUNCTIONS):
        return None
    try:
        amount, is_length = _MathReader(_math_tokens(value)).whole()
    except _Unreadable:
        return None
    if not is_length or amount != amount or amount in (float("inf"), float("-inf")):
        return None
    return max(amount, 0.0)


def _is_zero_font_size(value: str) -> bool:
    return _is_zero_quantity(value) or font_size_math_px(value) == 0.0


def _split_values(text: str, separator: str | None = None) -> list[str]:
    """text split at separator (whitespace when None), outside brackets and quotes."""
    parts: list[str] = []
    depth = 0
    quote = ""
    current: list[str] = []
    for character in text:
        if quote:
            current.append(character)
            if character == quote:
                quote = ""
            continue
        if character in "\"'":
            quote = character
        elif character in "([":
            depth += 1
        elif character in ")]":
            depth = max(0, depth - 1)
        if depth == 0 and (character == separator or (separator is None and character.isspace())):
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(character)
    parts.append("".join(current).strip())
    return [part for part in parts if part]


def _clip_rect_is_empty(value: str) -> bool:
    """True for a clip rect() at most 1px wide or high, as visually hidden text uses."""
    match = re.fullmatch(r"rect\((.*)\)", value)
    if match is None:
        return False
    edges = _split_values(match.group(1).replace(",", " "))
    if len(edges) != 4:
        return False
    lengths = [length_in_px(edge) for edge in edges]
    top, right, bottom, left = lengths
    if top is None or right is None or bottom is None or left is None:
        return False
    return right - left <= 1 or bottom - top <= 1


def _clip_path_is_empty(value: str) -> bool:
    """True for a clip-path inset() of half or more from opposite sides, or a circle() of radius 0."""
    match = re.fullmatch(r"(inset|circle)\((.*)\)", value)
    if match is None:
        return False
    shape, arguments = match.group(1), _split_values(match.group(2))
    if shape == "circle":
        return bool(arguments) and _is_zero_quantity(arguments[0])
    if "round" in arguments:
        arguments = arguments[: arguments.index("round")]
    if not 1 <= len(arguments) <= 4 or not all(argument.endswith("%") for argument in arguments):
        return False
    percentages = [float(argument[:-1]) for argument in arguments if _LENGTH_PATTERN.match(argument)]
    if len(percentages) != len(arguments):
        return False
    # inset() takes 1 to 4 edges, top, right, bottom, left, the way margin does.
    top, right, bottom, left = (percentages * 4)[:4] if len(percentages) == 1 else _four_edges(percentages)
    return top + bottom >= 100 or left + right >= 100


def _four_edges(values: list[float]) -> tuple[float, float, float, float]:
    if len(values) == 2:
        return values[0], values[1], values[0], values[1]
    if len(values) == 3:
        return values[0], values[1], values[2], values[1]
    return values[0], values[1], values[2], values[3]


@dataclass(frozen=True)
class HidingReason:
    # Which way of hiding it is, such as "display" or "off-screen", whatever the exact value.
    family: str
    # The properties the reason rests on: if any of them changed, it might not hold.
    properties: tuple[str, ...]
    description: str


def hiding_reasons(values: Mapping[str, str]) -> tuple[HidingReason, ...]:
    """The ways these computed values hide an element, in a fixed order. values hold lowercase longhands."""
    reasons: list[HidingReason] = []
    if values.get("display") == "none":
        reasons.append(HidingReason("display", ("display",), "display:none"))
    if values.get("visibility") in ("hidden", "collapse"):
        reasons.append(HidingReason("visibility", ("visibility",), f"visibility:{values['visibility']}"))
    if _is_zero_font_size(values.get("font-size", "")):
        reasons.append(HidingReason("font-size", ("font-size",), "font-size:0"))
    # A browser reads an opacity under 0 as 0.
    opacity = _opacity(values.get("opacity", "1"))
    if opacity is not None and opacity <= 0:
        reasons.append(HidingReason("opacity", ("opacity",), "opacity:0"))
    positioned = values.get("position") in ("absolute", "fixed")
    if positioned:
        for name in _OFFSET_PROPERTIES:
            offset = length_in_px(values.get(name, ""))
            if offset is not None and offset <= -OFFSCREEN_THRESHOLD_PX:
                reasons.append(HidingReason("off-screen", ("position", name), f"off-screen {name}:{values[name]}"))
                break
    indent = length_in_px(values.get("text-indent", ""))
    if indent is not None and indent <= -OFFSCREEN_THRESHOLD_PX:
        reasons.append(HidingReason("text-indent", ("text-indent",), f"off-screen text-indent:{values['text-indent']}"))
    if positioned and _clip_rect_is_empty(values.get("clip", "")):
        reasons.append(HidingReason("clip", ("position", "clip"), "clipped to nothing by clip"))
    if _clip_path_is_empty(values.get("clip-path", "")):
        reasons.append(HidingReason("clip-path", ("clip-path",), "clipped to nothing by clip-path"))
    return tuple(reasons)


# Declarations


@dataclass(frozen=True)
class Declaration:
    name: str
    value: str
    important: bool


_IMPORTANT: Final[re.Pattern[str]] = re.compile(r"!\s*important\s*$")
_IMPORTANT_ANY_CASE: Final[re.Pattern[str]] = re.compile(r"!\s*important\s*$", re.IGNORECASE)


def _font_size_of(font: str) -> str:
    """The font size the font shorthand sets: "medium" when it names none, as a system font does, and the whole of it
    when a var() in it could be the size."""
    for token in _split_values(font):
        if token.startswith(("'", '"')):
            break
        # A "/" alone, which no browser reads, splits into nothing, and names no size.
        size = (_split_values(token, "/") or [""])[0] if "/" in token else token
        match = _LENGTH_PATTERN.match(size)
        if size in _FONT_SIZE_KEYWORDS or (match is not None and (match.group(2) or float(match.group(1)) == 0.0)):
            return size
        if size.startswith(_FONT_SIZE_FUNCTIONS):
            return size
        if "var(" in size:
            return font
    return "medium"


def _line_height_of(font: str) -> str:
    """The line height the font shorthand sets, after the slash that follows its size, or "normal"."""
    before, slash, after = font.partition("/")
    if not slash or any(quote in before for quote in "'\"("):
        return "normal"
    return (_split_values(after) or ["normal"])[0]


def _background_longhands(value: str) -> list[tuple[str, str]]:
    """The background shorthand's colour, image and clip. Several layers, or an image, leave the image unjudged.

    A part that isn't a position, size, repeat, attachment, box or image is the colour, even one parse_colour can't
    read, such as light-dark() or color-mix(): read as missing, it would make the background transparent.
    """
    if _split_values(value, ",")[1:] or value == "inherit":
        return [("background-color", "unjudged"), ("background-image", "unjudged"), ("background-clip", "border-box")]
    if value in _RESETTING_KEYWORDS:
        return [("background-color", "transparent"), ("background-image", "none"), ("background-clip", "border-box")]
    colour = "transparent"
    image = "none"
    clip = "border-box"
    colours_seen = 0
    tokens = _split_values(value)
    for token in tokens:
        for part in _split_values(token, "/"):
            if part in ("text", "border-area"):
                clip = part
            if part in _BACKGROUND_KEYWORDS or _LENGTH_PATTERN.match(part) or part.startswith(_MATH_FUNCTIONS):
                continue
            if part.startswith(_IMAGE_FUNCTIONS) or _GRADIENT.fullmatch(part) or _PREFIXED_GRADIENT.match(part):
                image = part
                continue
            colours_seen += 1
            colour = part if colours_seen == 1 else "unjudged"
    if colours_seen > 1:
        colour = "unjudged"
    # A gradient with a size or a place of its own may not be behind the text at all.
    if _GRADIENT.fullmatch(image) and len(tokens) > 1:
        image = "unjudged"
    return [("background-color", colour), ("background-image", image), ("background-clip", clip)]


def _longhands(name: str, value: str) -> list[tuple[str, str]]:
    """The properties a declaration sets that the checks read, with shorthands expanded, and custom properties."""
    if name in _COLLECTED_PROPERTIES or name.startswith("--"):
        return [(name, value)]
    if name == "background":
        return _background_longhands(value)
    if name == "-webkit-background-clip":
        return [("background-clip", value)]
    if name == "font":
        return [("font-size", _font_size_of(value)), ("line-height", _line_height_of(value))]
    if name == "inset":
        edges = _split_values(value)
        if not 1 <= len(edges) <= 4:
            return []
        top, right, bottom, left = (edges * 4)[:4] if len(edges) == 1 else _edges(edges)
        return [("top", top), ("right", right), ("bottom", bottom), ("left", left)]
    if name == "margin":
        edges = _split_values(value)
        if not 1 <= len(edges) <= 4:
            return []
        return list(zip(_MARGINS, (edges * 4)[:4] if len(edges) == 1 else _edges(edges)))
    if name == "overflow":
        axes = _split_values(value)
        if not 1 <= len(axes) <= 2:
            return []
        return [("overflow-x", axes[0]), ("overflow-y", axes[-1])]
    if name == "all":
        return [(longhand, value) for longhand in sorted(_COLLECTED_PROPERTIES)]
    return []


Colour = tuple[float, float, float, float]


def _channel(text: str, scale: float) -> float | None:
    try:
        value = float(text[:-1]) * scale / 100 if text.endswith("%") else float(text)
    except ValueError:
        return None
    return min(max(value, 0.0), scale)


def parse_colour(value: str) -> Colour | None:
    """(r, g, b, alpha) for a hex, rgb() or rgba() colour, a CSS level 1 name or transparent; None for anything else."""
    value = value.strip().lower()
    if value == "transparent":
        return (0.0, 0.0, 0.0, 0.0)
    if value in _NAMED_COLOURS:
        named = _NAMED_COLOURS[value]
        return (float(named[0]), float(named[1]), float(named[2]), 1.0)
    hexadecimal = _HEX_COLOUR.fullmatch(value)
    if hexadecimal is not None:
        digits = hexadecimal.group(1)
        if len(digits) in (3, 4):
            digits = "".join(digit * 2 for digit in digits)
        parts = [float(int(digits[index : index + 2], 16)) for index in range(0, len(digits), 2)]
        return (parts[0], parts[1], parts[2], parts[3] / 255 if len(parts) == 4 else 1.0)
    functional = _RGB_WITH_COMMAS.fullmatch(value)
    if functional is not None and len({functional.group(index).endswith("%") for index in (1, 2, 3)}) > 1:
        return None
    functional = functional or _RGB_WITH_SPACES.fullmatch(value)
    if functional is None:
        return None
    red, green, blue = (_channel(functional.group(index), 255.0) for index in (1, 2, 3))
    opacity = 1.0 if functional.group(4) is None else _channel(functional.group(4), 1.0)
    if red is None or green is None or blue is None or opacity is None:
        return None
    return (red, green, blue, opacity)


# How the first argument of a gradient starts when it says which way the gradient runs, or its shape, size and place.
_GRADIENT_LINE: Final = re.compile(r"(?:to|from|at|in|circle|ellipse|closest|farthest)\b|[-+.\d]")


def single_colour_gradient(value: str) -> Colour | None:
    """The one colour a gradient paints when all its stops are that colour, or None."""
    match = _GRADIENT.fullmatch(value.strip().lower())
    if match is None:
        return None
    arguments = [words[0] for stop in _split_values(match.group(1), ",") if (words := _split_values(stop))]
    if arguments and _GRADIENT_LINE.match(arguments[0]):
        arguments = arguments[1:]
    stops = [parse_colour(argument) for argument in arguments]
    if not stops or stops[0] is None:
        return None
    return stops[0] if all(stop == stops[0] for stop in stops) else None


def _blend(top: Colour, bottom: Colour) -> Colour:
    alpha = top[3] + bottom[3] * (1 - top[3])
    if alpha == 0:
        return (0.0, 0.0, 0.0, 0.0)

    def channel(index: int) -> float:
        return (top[index] * top[3] + bottom[index] * bottom[3] * (1 - top[3])) / alpha

    return (channel(0), channel(1), channel(2), alpha)


def _luminance(colour: Colour) -> float:
    def linear(value: float) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * linear(colour[0]) + 0.7152 * linear(colour[1]) + 0.0722 * linear(colour[2])


def contrast_ratio(text: Colour, background: Colour) -> float:
    """WCAG's contrast ratio between text drawn over an opaque background and that background."""
    drawn = _luminance(_blend(text, background))
    behind = _luminance(background)
    return (max(drawn, behind) + 0.05) / (min(drawn, behind) + 0.05)


_WHITE: Final[Colour] = (255.0, 255.0, 255.0, 1.0)
# A browser's default text colour.
_BLACK: Final[Colour] = (0.0, 0.0, 0.0, 1.0)
# What it draws a link in, by the <body>'s attribute that changes it: one that hasn't been followed, and one that has.
_LINK_COLOURS: Final[dict[str, Colour]] = {"link": (0.0, 0.0, 238.0, 1.0), "vlink": (85.0, 26.0, 139.0, 1.0)}
# What it puts behind the text of a highlight or a control when the page sets nothing there.
_BROWSERS_BACKGROUNDS: Final[dict[str, Colour]] = {
    "mark": (255.0, 255.0, 0.0, 1.0),
    "button": (239.0, 239.0, 239.0, 1.0),
    "input": _WHITE,
    "select": _WHITE,
    "textarea": _WHITE,
}
# Opacity multiplies down the tree, and the rendered scan calls text under 0.05 hidden. Under this, a browser
# should settle it.
_FADED_BELOW: Final[float] = 0.25
# A browser settles faded text with less contrast than this too, since what's behind text can fade along with it.
_MIN_FADED_CONTRAST: Final[float] = MIN_CONTRAST * 1.25
_NOT_PLACED: Final[frozenset[str]] = frozenset({"static", "initial", "unset", "inherit", "revert", "revert-layer"})
_NO_OFFSET: Final[frozenset[str]] = frozenset({"auto", "initial", "unset", "inherit", "revert", "revert-layer"})
_GLOBAL_KEYWORDS: Final[frozenset[str]] = frozenset({"initial", "unset", "inherit", "revert", "revert-layer"})
_LENGTH_UNITS: Final[frozenset[str]] = frozenset(
    """px em rem ex ch cap ic lh rlh vw vh vi vb vmin vmax svw svh lvw lvh dvw dvh cqw cqh cqi cqb cqmin cqmax cm mm q
    in pt pc""".split()
)
# The keywords every current browser keeps for these hiding properties.
_KEYWORDS: Final[dict[str, frozenset[str]]] = {
    "display": frozenset(
        """none block inline inline-block flex inline-flex grid inline-grid flow-root contents list-item table
        inline-table table-row-group table-header-group table-footer-group table-row table-cell table-column-group
        table-column table-caption -webkit-box -webkit-inline-box""".split()
    ),
    "visibility": frozenset({"visible", "hidden", "collapse"}),
    "position": frozenset({"static", "relative", "absolute", "fixed", "sticky"}),
}
_SHAPE: Final[re.Pattern[str]] = re.compile(r"(?:inset|circle|ellipse|polygon|path|rect|xywh|url)\(.*\)")


def _readable(name: str, value: str) -> bool:
    """True when value, for the hiding property name, is one the checks read and every browser keeps.

    Any other value, such as a typo, an escape or a math function, might be one a browser drops, which leaves the
    declaration before it in force, or one it keeps, which might hide anything. So it never decides on its own: it
    might apply instead, and the page needs a browser to judge it.
    """
    if value in _GLOBAL_KEYWORDS:
        return True
    keywords = _KEYWORDS.get(name)
    if keywords is not None:
        return value in keywords
    if name == "opacity":
        return re.fullmatch(f"{_CSS_NUMBER}%?", value) is not None
    if name == "clip":
        return value == "auto" or re.fullmatch(r"rect\(.*\)", value) is not None
    if name == "clip-path":
        return value == "none" or _SHAPE.fullmatch(value) is not None
    # font-size, the offsets and text-indent take a length or a percentage.
    length = _LENGTH_PATTERN.match(value)
    if length is not None:
        number, unit = float(length.group(1)), length.group(2)
        if unit == "%" or unit in _LENGTH_UNITS:
            return name != "font-size" or number >= 0
        return unit == "" and number == 0
    if name == "font-size":
        return value in _FONT_SIZE_KEYWORDS or font_size_math_px(value) is not None
    return name in _OFFSET_PROPERTIES and value == "auto"


def _decides(declaration: Declaration) -> bool:
    """False for a hiding property's value that, unread, may only apply instead of the winner."""
    return declaration.name not in HIDING_PROPERTIES or _readable(declaration.name, declaration.value)


# Boxes that keep to the page's one column, each below the last.
_STACKED: Final[frozenset[str]] = frozenset({"none", "block", "inline", "list-item", "contents", "flow-root"})
# Text smaller than this, in px, can't be read; the rendered scan calls under 4.6px hidden.
_TINY_TEXT_PX: Final[float] = 5.0


def _opacity(value: str) -> float | None:
    """An opacity as a number from 0 to 1, or None when it can't be read. Keywords leave it at 1."""
    if value in _NO_OFFSET:
        return 1.0
    try:
        number = float(value[:-1]) / 100 if value.endswith("%") else float(value)
    except ValueError:
        return None
    return min(max(number, 0.0), 1.0)


def _could_be_negative(length: str) -> bool:
    """True for a length under zero, and for math that takes something away or that can't be read."""
    if length.startswith("-") and not length.startswith(_MATH_FUNCTIONS):
        return not _is_zero_quantity(length)
    return "var(" in length or (_is_math(length) and "-" in length.partition("(")[2])


def _placed(values: Callable[[str], list[str]]) -> bool:
    """True when element is positioned, transformed or grid-placed, or has a negative margin or z-index."""
    positions = values("position")
    if any(position not in _NOT_PLACED and position != "relative" for position in positions):
        return True
    if "relative" in positions and (
        any(
            value not in _NO_OFFSET and not _is_zero_quantity(value)
            for name in _OFFSET_PROPERTIES
            for value in values(name)
        )
        or any(value not in _NO_OFFSET for value in values("z-index"))
    ):
        return True
    if any(value.startswith("-") for value in values("z-index")):
        return True
    if any(_could_be_negative(value) for value in values("text-indent")):
        return True
    if any(value not in ("none", *_NOT_PLACED) for name in _TRANSFORMS for value in values(name)):
        return True
    if "relative" in positions and any(
        part not in _NO_OFFSET and not _is_zero_quantity(part)
        for name in _LOGICAL_OFFSETS
        for value in values(name)
        for part in _split_values(value)
    ):
        return True
    if any(
        _could_be_negative(part)
        for name in (*_MARGINS, *_LOGICAL_MARGINS)
        for value in values(name)
        for part in _split_values(value)
    ):
        return True
    return any(value not in _NO_OFFSET for name in _GRID_PLACEMENT for value in values(name))


def _styled_past_judging(values: Callable[[str], list[str]]) -> bool:
    """True for styles that can hide text in ways the checks don't evaluate."""
    # A box that clips its overflow can clip its own text away, by a size, a line-height or an indent, which only a
    # browser lays out.
    overflows = [value for name in ("overflow-x", "overflow-y") for value in values(name)]
    if any(value != "visible" and value not in _GLOBAL_KEYWORDS for value in overflows):
        return True
    # Boxes side by side can run over each other.
    if any(value not in _STACKED and value not in _GLOBAL_KEYWORDS for value in values("display")):
        return True
    for name, harmless in _PAINT_EFFECTS.items():
        if any(value not in harmless for value in values(name)):
            return True
    # Clipping to nothing is judged where it's certain, and an element found hidden isn't asked about.
    if any(value != "none" for value in values("clip-path")) or any(value != "auto" for value in values("clip")):
        return True
    for size in values("font-size"):
        computed = font_size_math_px(size)
        if computed is not None and 0 < computed < _TINY_TEXT_PX:
            return True
        match = _LENGTH_PATTERN.match(size)
        if match is None:
            continue
        pixels = length_in_px(size)
        number = float(match.group(1))
        if pixels is not None:
            if 0 < pixels < _TINY_TEXT_PX:
                return True
        # Any other unit goes by the font's own letters, or by the window.
        elif match.group(2) != "%" or 0 < number < 25:
            return True
    # A hiding property set with var(), or to anything else the checks can't read, could hold anything.
    return any(not _readable(name, value) for name in HIDING_PROPERTIES for value in values(name))


def _rough_px(value: str) -> float | None:
    """A length in px, counting em and rem as PX_PER_EM and every other unit, and a percentage of an em, as an em, which
    is close enough to tell a hairline from a bar. None for anything that isn't a length."""
    match = _LENGTH_PATTERN.match(value)
    if match is None:
        return None
    number, unit = float(match.group(1)), match.group(2)
    if unit in ("", "px"):
        return number
    if unit == "%":
        return number / 100 * PX_PER_EM
    return number * PX_PER_EM if unit in _LENGTH_UNITS else None


def _is_math(value: str) -> bool:
    """True for a value that holds var(), calc() or any other function that could give a length."""
    return "var(" in value or "env(" in value or "attr(" in value or value.startswith(_MATH_FUNCTIONS)


def _wider_than(limit: float, values: Iterable[str]) -> bool:
    """True when a length in any of values, each a property's whole value, is over limit px either way. One that can't
    be read counts, unless a length that can be is there, as in "2px solid var(--focus)"."""
    for value in values:
        parts = _split_values(value)
        lengths = [length for part in parts if (length := _rough_px(part)) is not None]
        if any(abs(length) > limit for length in lengths) or (not lengths and any(map(_is_math, parts))):
            return True
    return False


def _covers(shadow: str) -> bool:
    """True for a box-shadow that could hide text: a solid one drawn past its box, or one inside its box, under the
    text there."""
    parts = _split_values(shadow)
    lengths = [length for part in parts if (length := _rough_px(part)) is not None]
    if not lengths:
        return any(map(_is_math, parts))
    if "inset" in parts:
        return any(abs(length) > 8 for length in lengths)
    blur = lengths[2] if len(lengths) > 2 else 0.0
    spread = lengths[3] if len(lengths) > 3 else 0.0
    # Half of a blur is drawn inside the shadow's edge, so what's further in is solid.
    return max(abs(length) for length in (*lengths[:2], 0.0)) + spread - blur / 2 > 6


def _drawn_unreadable(values: Callable[[str], list[str]]) -> bool:
    """True for styles that leave text in place and could still make it unreadable: squeezed into one spot, scaled to
    nothing, under a line, a stroke, a border or a shadow, or drawn as something else."""
    if any(
        value not in ("normal", "reset", "document", *_GLOBAL_KEYWORDS)
        and ((scale := _scale_of(value)) is None or scale < 0.5)
        for value in values("zoom")
    ):
        return True
    if any(
        value not in ("normal", *_GLOBAL_KEYWORDS)
        and ((width := _rough_px(value)) is None or width <= tightest or width > _WIDEST_SPACING_PX)
        for name, tightest in _TIGHTEST_SPACING.items()
        for value in values(name)
    ):
        return True
    # A line or a box of next to no height leaves text over its own borders.
    if any(_is_flat_line(value) for value in values("line-height")):
        return True
    flat = any((height := _rough_px(value)) is not None and height < 8 for name in _HEIGHTS for value in values(name))
    thick = 5 if flat else 12
    limits = ((thick, _BORDERS), (0.5, _STROKES), (2, _DECORATIONS), (3, _OUTLINES), (3, ("outline-offset",)))
    if any(_wider_than(limit, values(name)) for limit, names in limits for name in names):
        return True
    if any(_covers(shadow) for value in values("box-shadow") for shadow in _split_values(value, ",")):
        return True
    if any(len(_split_values(value, ",")) > 2 or _is_math(value) for value in values("text-shadow")):
        return True
    # A picture given as an element's content takes the place of what's in it.
    return any(
        "gradient(" in value or "var(" in value or any(function in value for function in _IMAGE_FUNCTIONS)
        for value in values("content")
    )


# A size inside a math function that's a share of the text around it, and what one is taken for.
_SHARE_IN_MATH: Final[re.Pattern[str]] = re.compile(r"\d(?:%|(?:em|ex|ch|cap|ic|lh)\b)|\\")
_UNKNOWN_SHARE_PX: Final[float] = 0.01


def _font_px(value: str, around: float, root: float) -> float:
    """A font-size in px, given the size of the text around it and the root's, counting a keyword that names a size as
    PX_PER_EM. Math on the size around it counts as hardly any, since it isn't worked out here, and other math is left
    to the other checks."""
    match = _LENGTH_PATTERN.match(value)
    if match is None:
        if "(" in value and _SHARE_IN_MATH.search(value) is not None:
            return _UNKNOWN_SHARE_PX
        return around / 1.2 if value == "smaller" else around if value in ("inherit", "larger") else PX_PER_EM
    number, unit = float(match.group(1)), match.group(2)
    if unit == "%":
        return around * number / 100
    if unit == "rem":
        return root * number
    return number * around if unit == "em" else number


def _outgrown(element: Tag, values: Callable[[str], list[str]]) -> bool:
    """True when element could be shorter than what's in it, which runs on over what follows."""
    return (
        element.name.lower() not in _NEVER_OUTGROWN
        and bool(element.contents)
        and any(
            value not in _UNSET and value not in ("fit-content", "max-content", "min-content")
            for name in _HEIGHTS
            for value in values(name)
        )
    )


def _is_flat_line(line_height: str) -> bool:
    """True for a line-height under 0.9 of its text, or one that isn't a plain number: a length, or a share of the
    text it's set on, stays as it is for text of any size inside."""
    if line_height == "normal" or line_height in _GLOBAL_KEYWORDS:
        return False
    try:
        return float(line_height) < 0.9
    except ValueError:
        return True


def _scale_of(value: str) -> float | None:
    """A number or percentage as a number, or None when it's neither."""
    match = _LENGTH_PATTERN.match(value)
    if match is None or match.group(2) not in ("", "%"):
        return None
    return float(match.group(1)) / (100 if match.group(2) else 1)


_FIRST_LINE: Final[re.Pattern[str]] = re.compile(r"::?first-(?:line|letter)\s*$", re.IGNORECASE)


def _could_hide_a_line(declarations: Sequence[Declaration]) -> bool:
    """True when declarations, a ::first-line or ::first-letter rule's, set a colour or could make letters unreadable."""

    def values(name: str) -> list[str]:
        return [declaration.value for declaration in declarations if declaration.name == name]

    return (
        any(declaration.name in COLOUR_PROPERTIES for declaration in declarations)
        or _styled_past_judging(values)
        or _drawn_unreadable(values)
        or any(_is_zero_quantity(value) for value in values("font-size"))
        or any(value != "visible" for value in values("visibility"))
    )


# The parts of a control that a rule can lay over what's beside it. The others under the prefix stay in the control, and
# a scrollbar takes room of its own.
_CONTROL_PART: Final[re.Pattern[str]] = re.compile(
    r"::(?:file-selector-button|-webkit-(?!scrollbar|resizer|input-placeholder|search-|(?:inner|outer)-spin-|details-marker)"
    r"[\w-]+)",
    re.IGNORECASE,
)

# Pseudo-elements every current browser knows, and those under a prefix, which it keeps the rest of the rule for.
_KNOWN_PSEUDO_ELEMENT: Final[re.Pattern[str]] = re.compile(
    r"::?(?:before|after|first-line|first-letter)\s*$"
    r"|::(?:marker|placeholder|selection|backdrop|file-selector-button|details-content|-webkit-[\w-]+)",
    re.IGNORECASE,
)


def _could_draw_over(declarations: Sequence[Declaration]) -> bool:
    """True when declarations, a rule's for a ::before or ::after box or a control's part, could draw it over text beside
    it."""

    def values(name: str) -> list[str]:
        return [declaration.value for declaration in declarations if declaration.name == name]

    return (
        _placed(values)
        or _styled_past_judging(values)
        or _drawn_unreadable(values)
        or any(values(name) for name in _HEIGHTS)
        or any(
            value not in ("transparent", "none", *_GLOBAL_KEYWORDS)
            for name in ("background-color", "background-image")
            for value in values(name)
        )
    )


def _animation_name(name: str) -> str:
    return _ESCAPE.sub(_escape_read, name).strip().strip("\"'").lower()


def _edges(values: list[str]) -> tuple[str, str, str, str]:
    if len(values) == 2:
        return values[0], values[1], values[0], values[1]
    if len(values) == 3:
        return values[0], values[1], values[2], values[1]
    return values[0], values[1], values[2], values[3]


# A CSS escape: a backslash and up to six hex digits, with one whitespace character after them, or a backslash and
# the character it stands for.
_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\n\r\f]?|(.))", re.DOTALL)


def _escape_read(match: re.Match[str]) -> str:
    digits, character = match.groups()
    if digits is None:
        return str(character)
    code = int(digits, 16)
    # As CSS Syntax says: the null character, a surrogate or a code point past Unicode reads as the replacement.
    return "\ufffd" if code == 0 or 0xD800 <= code <= 0xDFFF or code > 0x10FFFF else chr(code)


def parse_declarations(text: str) -> list[Declaration]:
    """The hiding properties a declaration list sets, in order, lowercased and with shorthands expanded.

    Comments go, as a browser drops them, and a name's escapes are read, so disp\\6c ay:/* */none sets display to
    none. A value's escapes are left: one makes an identifier, never a number, so \\2d 9999px isn't a length.
    """
    return [
        Declaration(longhand, part, written.important)
        for written in _written_declarations(text)
        for longhand, part in _longhands(written.name, written.value)
    ]


def _written_declarations(text: str) -> Iterator[Declaration]:
    """Every declaration in a declaration list, whatever it sets."""
    for item in _split_values(_without_comments(text), ";"):
        name, separator, value = item.partition(":")
        if not separator:
            continue
        name = _ESCAPE.sub(_escape_read, name).strip().lower()
        value = value.replace("\f", " ").strip().lower()
        important = _IMPORTANT.search(value) is not None
        value = _IMPORTANT.sub("", value).strip()
        if name and value:
            yield Declaration(name, value, important)


class PageWide(Enum):
    """What any rule or style attribute on a page can hold that matters with something else on the page."""

    # A property beyond those the checks read and those known to be harmless.
    UNLISTED = "unlisted"
    # A width that can be narrower than what's in it, which runs on over what's beside it.
    NARROW = "narrow"
    # Padding above or below that an element in a line can paint its background over the line before with.
    PADDED = "padded"
    # A rule for what has the focus, which a page can give an element as it opens.
    FOCUSED = "focused"
    # A rule for the element the page's address points at.
    TARGETED = "targeted"
    # A rule for links that have been followed, or that haven't. A browser takes any with an empty address for followed.
    FOLLOWED = "followed"
    # A rule for text in a language, which the page's own headers can say.
    LANGUAGE = "language"
    # A rule that could lay a part of a control, such as a file button or a slider's track, over text beside it.
    CONTROL_PART = "control part"


_SET_BY_DECLARATIONS: Final[frozenset[PageWide]] = frozenset({PageWide.UNLISTED, PageWide.NARROW, PageWide.PADDED})
# The tallest padding, in px, that leaves the line above an element's own line readable.
_LINE_GAP_PX: Final[float] = 4.0


# The fonts most computers have that draw a picture or another alphabet's letter for each letter of a text, and those
# that draw it as it's written. A browser takes the first in a list that it finds.
_PICTURE_FONT: Final[re.Pattern[str]] = re.compile(
    r"""(?:^|[\s"'])(?:webdings|wingdings(?:\s[23])?|marlett|symbol|mt\sextra|bookshelf\ssymbol\s7|(?:itc\s)?zapf\s?dingbats)["']?$"""
)
_WRITTEN_FONT: Final[re.Pattern[str]] = re.compile(
    r"""(?:^|[\s"'])(?:(?:ui-)?(?:sans-)?serif|(?:ui-)?monospace|cursive|fantasy|system-ui|ui-rounded|arial|helvetica
    |verdana|tahoma|georgia|times(?:\snew\sroman)?|courier(?:\snew)?|trebuchet\sms|segoe\sui|roboto)["']?$""",
    re.VERBOSE,
)


def names_pictures(fonts: str) -> bool:
    """Whether a list of fonts, or a font declaration, can draw text as pictures. An escape in it could spell any."""
    for font in _split_values(fonts.strip().lower(), ","):
        if _PICTURE_FONT.search(font) is not None or "\\" in font:
            return True
        if _WRITTEN_FONT.search(font) is not None:
            return False
    return False


def page_wide(text: str) -> set[PageWide]:
    """What a declaration list sets that a page's other checks don't see: those of _SET_BY_DECLARATIONS it holds."""
    found: set[PageWide] = set()
    for name, value in ((each.name, each.value) for each in _written_declarations(text)):
        if value in _UNSET:
            continue
        if name in ("width", "max-width"):
            if value not in ("100%", "max-content", "fit-content"):
                found.add(PageWide.NARROW)
        elif name.startswith("padding"):
            if _wider_than(_LINE_GAP_PX, [value]):
                found.add(PageWide.PADDED)
        elif name == "color-scheme":
            if value not in _HARMLESS_SCHEMES:
                found.add(PageWide.UNLISTED)
        elif name in ("font", "font-family") or name.startswith("--"):
            if names_pictures(value):
                found.add(PageWide.UNLISTED)
        elif name == "list-style":
            # A list's bullet can be a picture of any size.
            if "(" in value:
                found.add(PageWide.UNLISTED)
        elif not (
            name in _COLLECTED_PROPERTIES
            or name in _SHORTHANDS
            or name in _HARMLESS_PROPERTIES
            or _HARMLESS_NAMES.fullmatch(name)
        ):
            found.add(PageWide.UNLISTED)
    return found


# Selectors


class _PseudoElement(Exception):
    """The selector styles a pseudo-element, never the element's own text."""


class _UnreadableSelector(Exception):
    pass


_HEX_ESCAPE: Final[re.Pattern[str]] = re.compile(r"([0-9a-fA-F]{1,6})[ \t\n\r\f]?")


def _read_name(text: str, start: int) -> tuple[int, str]:
    """The CSS name starting at start, with its escapes decoded, and the index after it."""
    characters: list[str] = []
    index = start
    while index < len(text):
        character = text[index]
        if character == "\\":
            hexadecimal = _HEX_ESCAPE.match(text, index + 1)
            if hexadecimal is not None:
                code = int(hexadecimal.group(1), 16)
                characters.append(chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "�")
                index = hexadecimal.end()
            elif index + 1 < len(text):
                characters.append(text[index + 1])
                index += 2
            else:
                index += 1
        elif character.isalnum() or character in "-_" or ord(character) > 127:
            characters.append(character)
            index += 1
        else:
            break
    return index, "".join(characters)


def _closing(text: str, start: int, opening: str, closing: str) -> int:
    """The index of the bracket closing the one at start, outside quotes and escapes."""
    depth = 0
    quote = ""
    index = start
    while index < len(text):
        character = text[index]
        if character == "\\":
            index += 2
            continue
        if quote:
            if character == quote:
                quote = ""
        elif character in "\"'":
            quote = character
        elif character == opening:
            depth += 1
        elif character == closing:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    raise _UnreadableSelector("unbalanced brackets")


def split_selector_list(text: str) -> list[str]:
    return _split_values(text, ",")


# A selector nested deeper than this in brackets isn't read, so none can take specificity() or soupsieve past Python's
# recursion limit. Real stylesheets nest a few levels at most.
_MAX_SELECTOR_NESTING: Final[int] = 32


def _nesting(selector: str) -> int:
    """How deep selector's brackets go. An escaped bracket counts, which only makes a selector unreadable sooner."""
    deepest = depth = 0
    for character in selector:
        if character in "([":
            depth += 1
            deepest = max(deepest, depth)
        elif character in ")]":
            depth -= 1
    return deepest


# soupsieve 2.10, the newest that Python 3.10 can install, reads an escaped hex digit two ways, as the start of a code
# point or as the character itself, so compiling a selector that doesn't parse tries both for every escape: 18 took it
# up to 0.14 seconds, and each one more doubles that. A selector with more than this isn't read. Real ones hold a few.
_MAX_HEX_ESCAPES: Final[int] = 12


# The pseudo-classes soupsieve and browsers match the same elements for on a page someone has just opened, those that
# wait for a person to do something included. soupsieve reads others too: some a browser doesn't know, which makes it
# drop the whole rule, such as :-soup-contains(), and some it matches otherwise, such as :empty or :paused.
_READ_ALIKE: Final[frozenset[str]] = frozenset(
    """active any-link checked default defined disabled enabled first-child first-of-type focus focus-visible
    focus-within has hover in-range indeterminate is lang last-child last-of-type link not nth-child nth-last-child
    nth-last-of-type nth-of-type only-child only-of-type out-of-range placeholder-shown read-write required root
    target visited where""".split()
)
_PAGE_STATES: Final[Mapping[str, PageWide]] = {
    "focus": PageWide.FOCUSED,
    "focus-visible": PageWide.FOCUSED,
    "focus-within": PageWide.FOCUSED,
    "target": PageWide.TARGETED,
    "link": PageWide.FOLLOWED,
    "visited": PageWide.FOLLOWED,
    "lang": PageWide.LANGUAGE,
}
_QUOTED: Final[re.Pattern[str]] = re.compile(
    r""""[^"\\\n]*(?:\\.[^"\\\n]*)*"|'[^'\\\n]*(?:\\.[^'\\\n]*)*'""", re.DOTALL
)
_ESCAPED_MARK: Final[re.Pattern[str]] = re.compile(r"\\[^0-9a-fA-F\s]")
# An attribute selector both read alike: no namespace, no operator of soupsieve's own such as !=, and no "s" at its end.
_PLAIN_ATTRIBUTE: Final[re.Pattern[str]] = re.compile(
    r"\[\s*([\w\\-]+)\s*([~|^$*]?=\s*(?:''|[\w\\-]+)\s*((?<=['\s])i\s*)?)?\]", re.IGNORECASE
)
# The attributes whose values a browser compares in any case. soupsieve before 4.0 does so for "type" alone.
_VALUES_IN_ANY_CASE: Final[frozenset[str]] = frozenset(
    """accept accept-charset align alink axis bgcolor charset checked clear codetype color compact declare defer dir
    direction disabled enctype face frame hreflang http-equiv lang language link media method multiple nohref noresize
    noshade nowrap readonly rel rev rules scope scrolling selected shape target text valign valuetype vlink""".split()
)
# The pseudo-classes such a soupsieve fails on, with a TypeError, for an <input> with no type.
_RANGES: Final[frozenset[str]] = frozenset({"in-range", "out-of-range"})
_PSEUDO_CLASS: Final[re.Pattern[str]] = re.compile(r":([\w-]*)(\\|\(\s*[a-z-]+\s*\))?", re.IGNORECASE)


def _pseudo_classes(selector: str) -> set[str] | None:
    """The pseudo-classes in selector, a complex one, when soupsieve matches it as a browser does, or else None."""
    # A form feed stands where a comment was. It parts nothing in a browser, where loupe reads a space.
    if "\f" in selector and re.search(r"[^\s>+~,(]\f[^\s>+~,)]", selector.strip()) is not None:
        return None
    bare = _ESCAPED_MARK.sub("_", _QUOTED.sub("''", selector))
    if _OLD_SOUPSIEVE and any(
        compared and not in_any_case and ("\\" in name or name.lower() in _VALUES_IN_ANY_CASE)
        for name, compared, in_any_case in _PLAIN_ATTRIBUTE.findall(bare)
    ):
        return None
    bare = _PLAIN_ATTRIBUTE.sub("", bare)
    if any(mark in bare for mark in "|[]"):
        return None
    found: set[str] = set()
    for pseudo in _PSEUDO_CLASS.finditer(bare):
        name, argument = pseudo.group(1).lower(), pseudo.group(2)
        # soupsieve takes a language in quotes, and several, which browsers don't.
        if name not in _READ_ALIKE or argument == "\\" or (name == "lang" and argument is None):
            return None
        if _OLD_SOUPSIEVE and name in _RANGES:
            return None
        found.add(name)
    return found


def specificity(selector: str) -> Specificity:
    """The specificity of one complex selector. Raises _PseudoElement or _UnreadableSelector."""
    if _nesting(selector) > _MAX_SELECTOR_NESTING:
        raise _UnreadableSelector("nested too deeply")
    if sum(1 for escape in _ESCAPE.finditer(selector) if escape.group(1)) > _MAX_HEX_ESCAPES:
        raise _UnreadableSelector("too many escaped hex digits")
    return _specificity(selector)


def _specificity(selector: str) -> Specificity:
    ids = classes = types = 0
    index = 0
    while index < len(selector):
        character = selector[index]
        if character == "#":
            index, _ = _read_name(selector, index + 1)
            ids += 1
        elif character == ".":
            index, _ = _read_name(selector, index + 1)
            classes += 1
        elif character == "[":
            index = _closing(selector, index, "[", "]") + 1
            classes += 1
        elif character == ":":
            if selector.startswith("::", index):
                raise _PseudoElement()
            index, name = _read_name(selector, index + 1)
            name = name.lower()
            if index < len(selector) and selector[index] == "(":
                end = _closing(selector, index, "(", ")")
                argument = selector[index + 1 : end]
                index = end + 1
                if name in _FORWARDING_PSEUDO_CLASSES:
                    found = _most_specific(split_selector_list(argument))
                    ids, classes, types = ids + found[0], classes + found[1], types + found[2]
                elif name in ("nth-child", "nth-last-child"):
                    classes += 1
                    _, of, among = argument.partition(" of ")
                    if of:
                        found = _most_specific(split_selector_list(among))
                        ids, classes, types = ids + found[0], classes + found[1], types + found[2]
                elif name != "where":
                    classes += 1
            elif name in _LEGACY_PSEUDO_ELEMENTS:
                raise _PseudoElement()
            elif not name:
                raise _UnreadableSelector("a colon with no name")
            else:
                classes += 1
        elif character.isalpha() or character in "-_\\" or ord(character) > 127:
            index, _ = _read_name(selector, index)
            types += 1
        elif character in "*|>+~ \t\n\r\f":
            index += 1
        else:
            raise _UnreadableSelector(f"unexpected {character!r}")
    return (ids, classes, types)


def _most_specific(selectors: list[str]) -> Specificity:
    return max((_specificity(selector) for selector in selectors), default=(0, 0, 0))


def _top_level_compounds(selector: str) -> list[str]:
    """selector split into compound selectors at its combinators, outside brackets and quotes."""
    compounds: list[str] = []
    current: list[str] = []
    depth = 0
    quote = ""
    index = 0
    while index < len(selector):
        character = selector[index]
        if character == "\\" and index + 1 < len(selector):
            current.append(selector[index : index + 2])
            index += 2
            continue
        if quote:
            if character == quote:
                quote = ""
        elif character in "\"'":
            quote = character
        elif character in "([":
            depth += 1
        elif character in ")]":
            depth = max(0, depth - 1)
        elif depth == 0 and (character.isspace() or character in ">+~"):
            compounds.append("".join(current))
            current = []
            index += 1
            continue
        current.append(character)
        index += 1
    compounds.append("".join(current))
    return [compound for compound in compounds if compound]


def _without_arguments(compound: str) -> str:
    """compound with every bracketed part taken out, keeping escapes whole."""
    kept: list[str] = []
    depth = 0
    index = 0
    while index < len(compound):
        character = compound[index]
        if character == "\\" and index + 1 < len(compound):
            if depth == 0:
                kept.append(compound[index : index + 2])
            index += 2
            continue
        if character in "([":
            depth += 1
        elif character in ")]":
            depth = max(0, depth - 1)
        elif depth == 0:
            kept.append(character)
        index += 1
    return "".join(kept)


_IndexKey = tuple[str, str]
_ANY: Final[_IndexKey] = ("any", "")
_FORGIVING_PSEUDO: Final[re.Pattern[str]] = re.compile(r":(?:is|where)\(", re.IGNORECASE)
# :is() and :where() nested deeper than this aren't looked into, so no selector can take the index past Python's
# recursion limit.
_MAX_INDEX_NESTING: Final[int] = 4


def index_key(selector: str) -> _IndexKey:
    """Something every element the selector matches must have: an id, a class or a tag name, or nothing.

    The one selector in an :is() or :where() counts, as in a browser's rule index, so .prose :where(p) is tried
    only on <p> elements.
    """
    return _index_key(selector, 0)


def _single_arguments(compound: str) -> list[str]:
    """The selector in each :is() or :where() of compound that holds exactly one, outside other brackets."""
    found: list[str] = []
    index = 0
    try:
        while index < len(compound):
            character = compound[index]
            if character == "\\":
                index += 2
                continue
            pseudo = _FORGIVING_PSEUDO.match(compound, index)
            if pseudo is not None:
                end = _closing(compound, pseudo.end() - 1, "(", ")")
                arguments = split_selector_list(compound[pseudo.end() : end])
                if len(arguments) == 1:
                    found.append(arguments[0])
                index = end + 1
            elif character in "([":
                index = _closing(compound, index, character, ")" if character == "(" else "]") + 1
            else:
                index += 1
    except _UnreadableSelector:
        return found
    return found


def _index_key(selector: str, nesting: int) -> _IndexKey:
    compounds = _top_level_compounds(selector)
    if not compounds:
        return _ANY
    compound = _without_arguments(compounds[-1])
    found: dict[str, str] = {}
    index = 0
    while index < len(compound):
        character = compound[index]
        if character in "#.":
            index, name = _read_name(compound, index + 1)
            kind = "id" if character == "#" else "class"
            if name:
                found.setdefault(kind, name)
        elif index == 0 and (character.isalpha() or character in "-_\\" or ord(character) > 127):
            index, name = _read_name(compound, index)
            if name:
                found["tag"] = name.lower()
        else:
            index += 1
    if nesting < _MAX_INDEX_NESTING:
        for argument in _single_arguments(compounds[-1]):
            kind, name = _index_key(argument, nesting + 1)
            if kind != _ANY[0]:
                found.setdefault(kind, name)
    for kind in ("id", "class", "tag"):
        if kind in found:
            return (kind, found[kind])
    return _ANY


def _element_keys(element: Tag) -> list[_IndexKey]:
    keys: list[_IndexKey] = [("tag", element.name.lower()), _ANY]
    element_id = element.get("id")
    if isinstance(element_id, str) and element_id:
        keys.append(("id", element_id))
    keys.extend(("class", name) for name in dict.fromkeys(_attribute(element, "class").split()))
    return keys


# Stylesheets


@dataclass(frozen=True)
class _Rule:
    selector: str
    # None when the selector couldn't be read, so the rule might match any element.
    specificity: Specificity | None
    declarations: tuple[Declaration, ...]
    # True when the rule applies for certain at the assumed viewport and its selector can be matched.
    certain: bool
    order: int
    compiled: soupsieve.SoupSieve | None
    # The deepest element the compiled selector is matched on, as _match_depth gives it, or None for any.
    match_depth: int | None
    # The selector's tags, classes and ids, which rule most elements out without asking soupsieve, or None when it holds
    # something their reader doesn't know.
    quick: QuickSelector | None

    def matches(self, element: Tag, names: ElementNames) -> bool:
        """Whether the selector, which has to be compiled, matches element."""
        if self.quick is not None:
            if not self.quick.may_match(element, names):
                return False
            if self.quick.settles:
                return True
        return self.compiled is not None and self.compiled.match(element)


# soupsieve before 4.0, all that Python 3.10 can install, matches a descendant combinator by trying each ancestor in
# turn, and again for each one further left, keeping nothing between tries (GHSA-mmhr-3c5m-f64f), and :has() the same
# way over descendants. A selector with k descendant combinators tries up to comb(d, k) ancestors of an element d deep,
# half a microsecond each: one match of "section div div div" 500 deep took 15 seconds, and no budget can stop a match
# partway.
_OLD_SOUPSIEVE: Final[bool] = soupsieve_version < (4, 0)
# With such a soupsieve, a rule is matched only on elements shallow enough for at most this many tries, about a tenth
# of a second, and a rule with :has() never. Elsewhere it might apply.
_MAX_ANCESTOR_TRIES: Final[int] = 200_000
# Whitespace between two compound selectors. It can count whitespace that isn't one, in a string or an escape, which
# only stops a match sooner.
_DESCENDANT_COMBINATOR: Final[re.Pattern[str]] = re.compile(r"(?<![\s>+~,(\[=|])\s+(?![\s>+~,)\]=|])")


@functools.cache
def _deepest_for(combinators: int) -> int | None:
    """The deepest an element can be for a selector with this many descendant combinators to try at most
    _MAX_ANCESTOR_TRIES ancestors, or None for any depth: with one, each ancestor is tried once."""
    if combinators < 2:
        return None
    depth = combinators
    while math.comb(depth + 1, combinators) <= _MAX_ANCESTOR_TRIES:
        depth += 1
    return depth


def _match_depth(selector: str) -> int | None:
    """The deepest element soupsieve can match selector on in reasonable time, -1 for none, or None for any."""
    if not _OLD_SOUPSIEVE:
        return None
    # soupsieve reads escapes in a pseudo-class's name, so :h\61s( is :has( too.
    if ":has(" in _ESCAPE.sub(_escape_read, selector).lower():
        return -1
    return _deepest_for(len(_DESCENDANT_COMBINATOR.findall(selector.strip())))


def _no_time_limit() -> None:
    return None


# Generated content


@dataclass(frozen=True)
class PseudoRule:
    """A rule styling the ::before or ::after box of the elements its selector, without the pseudo-element, matches."""

    # The elements whose box it styles: the rule's selector with ::before or ::after taken off.
    selector: str
    # "::before" or "::after".
    pseudo_element: str
    # The specificity of the whole selector, or None when it can't be read and so can't be matched.
    specificity: Specificity | None
    order: int
    # True when the rule applies for certain at the assumed viewport.
    certain: bool
    # The hiding properties it sets, as lowercase longhands, the last of each, and which of them are !important.
    values: Mapping[str, str]
    important: frozenset[str]
    # Its content property as written, escapes unread, or None when it doesn't set one.
    content: str | None
    compiled: soupsieve.SoupSieve | None


_PSEUDO_ELEMENT: Final[re.Pattern[str]] = re.compile(r"(.*?)::?(before|after)", re.IGNORECASE | re.DOTALL)


def _styled_box(selector: str) -> tuple[str, str] | None:
    """The element selector and the pseudo-element of a selector styling a ::before or ::after box, or None."""
    match = _PSEUDO_ELEMENT.fullmatch(selector.strip())
    if match is None or "::" in match.group(1):
        return None
    element = match.group(1)
    # Nothing, or a combinator, before the pseudo-element means any element there, as in ::before or ul > ::after.
    if not element.strip() or element[-1].isspace() or element.rstrip()[-1] in ">+~":
        element = f"{element.rstrip()} *".strip()
    return element, f"::{match.group(2).lower()}"


# Where a string in a content value starts, an attr() naming an attribute whose value it shows, or a function that
# takes an image's address, which may be a string but is never shown. Other parts, such as counters and quotes, add no
# text of the page's own.
_CONTENT_PART_START: Final[re.Pattern[str]] = re.compile(
    r"[\"']|\battr\(\s*([-\w]+)|\b(?:url|src|image|image-set)\(", re.IGNORECASE
)
_ESCAPED_NEWLINE: Final[re.Pattern[str]] = re.compile(r"\\(?:\r\n|[\n\r\f])")
# What ends an attr()'s name and any type after it: a comma, which starts its fallback, or the ) that closes it.
_ATTR_NAME_END: Final[re.Pattern[str]] = re.compile(r"[,)]")
# What bears on where a function's ) is: a quote, an escape or a bracket.
_FUNCTION_PART: Final[re.Pattern[str]] = re.compile(r"[\"'\\()]")


def _function_end(value: str, position: int) -> int | None:
    """Where the ) is that closes a function whose arguments go on at position, past strings, escapes and brackets in
    them, or None when nothing closes it."""
    depth = 1
    while (found := _FUNCTION_PART.search(value, position)) is not None:
        start, character = found.start(), found.group()
        if character in "\"'":
            position, _ = _string_end(value, start)
        elif character == "\\":
            position = start + 2
        else:
            depth += 1 if character == "(" else -1
            if depth == 0:
                return start
            position = start + 1
    return None


def content_text(value: str, element: Tag | None) -> str:
    """The text a content value shows on element, with its strings' escapes read and each attr() replaced by the value
    of element's attribute, and by its fallback, if it gives one, when there's no element or no such attribute. An
    image's address isn't text, though the words an image gives after a / for screen readers are."""
    parts: list[str] = []
    position = 0
    # A pattern that looked for an attr()'s ) after each attr( read the rest of the value again for each shorter name,
    # the square of its length when no ) came: a 10 MB page held a scan for hours. Once no ) or comma follows one
    # attr(, none follows a later one, and once one's fallback doesn't close, later ones are taken as not closing.
    closes = True
    while (found := _CONTENT_PART_START.search(value, position)) is not None:
        start, attribute = found.start(), found.group(1)
        if attribute is None and value[start] not in "\"'":
            image_end = _function_end(value, found.end()) if closes else None
            closes = image_end is not None
            position = found.end() if image_end is None else image_end + 1
            continue
        if attribute is None:
            end, closed = _string_end(value, start)
            if closed:
                parts.append(_ESCAPE.sub(_escape_read, _ESCAPED_NEWLINE.sub("", value[start + 1 : end - 1])))
            position = end if closed else start + 1
            continue
        name_end = _ATTR_NAME_END.search(value, found.end()) if closes else None
        if name_end is None:
            closes = False
            position = start + 1
            continue
        shown = None if element is None else element.get(attribute.lower())
        if shown is not None:
            parts.append(" ".join(shown) if isinstance(shown, list) else shown)
        position = name_end.end()
        if name_end.group() == ")":
            continue
        # Chromium shows the fallback when there's no such attribute, and when a type is given, as in attr(data-n
        # number, "text"), that the value doesn't parse as. Rather than parse it, loupe reads the fallback whenever
        # there's a type. The fallback is read as the rest of the value is, and the ) closing the attr() adds nothing.
        if shown is None or value[found.end() : name_end.start()].strip():
            continue
        close = _function_end(value, position)
        if close is None:
            closes = False
            continue
        position = close + 1
    return "".join(parts)


def pseudo_hiding(rule: PseudoRule, rules: Sequence[PseudoRule], elements: Sequence[Tag] | None) -> tuple[str, ...]:
    """How rule's own declarations hide the box it styles on elements, when they do for certain, or nothing.

    elements are those rule's selector matches, or None when they aren't
    known. A reason holds only if no other rule for the same pseudo-element
    that sets a property it rests on could win over rule on one of them, by
    importance, specificity and order. A rule that can't be matched, or that
    might not apply, could win. text-indent is left out, since it moves
    nothing in an inline box, which a ::before or ::after is unless styled
    otherwise.
    """
    if not rule.certain or rule.specificity is None:
        return ()
    own = rule.specificity
    found: list[str] = []
    for reason in hiding_reasons(rule.values):
        if reason.family == "text-indent":
            continue
        rivals = [
            other
            for other in rules
            if other is not rule
            and other.pseudo_element == rule.pseudo_element
            and any(name in other.values for name in reason.properties)
        ]
        if not any(_could_win(other, rule, own, reason.properties, elements) for other in rivals):
            found.append(reason.description)
    return tuple(found)


def _could_win(
    other: PseudoRule, rule: PseudoRule, own: Specificity, names: Sequence[str], elements: Sequence[Tag] | None
) -> bool:
    """Whether other could set one of names on a box rule styles, over rule, whose specificity is own."""
    if other.compiled is None or other.specificity is None or not other.certain or elements is None:
        return True
    if not any(other.compiled.match(element) for element in elements):
        return False
    return any(
        (name in other.important, other.specificity, other.order) > (name in rule.important, own, rule.order)
        for name in names
        if name in other.values
    )


def _content_declaration(texts: Iterable[str]) -> str | None:
    """The value of the content property the last of these declarations to win sets, as written, or None."""
    found: str | None = None
    found_important = False
    for text in texts:
        name, separator, value = text.partition(":")
        if not separator or _ESCAPE.sub(_escape_read, name).strip().lower() != "content":
            continue
        important = _IMPORTANT.search(value.lower()) is not None
        if found_important and not important:
            continue
        found, found_important = _IMPORTANT_ANY_CASE.sub("", value).strip(), important
    return found


@dataclass
class _RuleList:
    rules: list[_Rule] = field(default_factory=list)
    uncertain: int = 0
    imports: int = 0
    order: int = 0
    # Each custom property declaration: (name, value, how many selectors its rule has, whether one of
    # them is the root's and the rule applies for certain).
    custom: list[tuple[str, str, int, bool]] = field(default_factory=list)
    # Called before each selector is read, which is the slow part of reading a stylesheet. It raises to stop.
    check_time: Callable[[], None] = _no_time_limit
    # Each rule styling a ::before or ::after box with content or a hiding property, in order.
    pseudo_rules: list[PseudoRule] = field(default_factory=list)
    # The name of each @keyframes that changes anything the checks read, lowercased, as values are.
    keyframes: set[str] = field(default_factory=set)
    # Whether a rule draws an element's first line or letter in a way that could hide it, or a ::before or ::after box
    # in a way that could cover text, which no check of the element's own styles sees.
    draws_past_judging: bool = False
    # What any rule that might apply sets, for the checks that take in the whole page.
    page_wide: set[PageWide] = field(default_factory=set)

    def add(
        self, selectors: Sequence[str], declarations: Sequence[Declaration], certain: bool, content: str | None = None
    ) -> None:
        on_root = certain and any(selector.strip() in _ROOT_SELECTORS for selector in selectors)
        self.custom.extend(
            (declaration.name, declaration.value, len(selectors), on_root)
            for declaration in declarations
            if selectors and declaration.name.startswith("--")
        )
        declarations = tuple(declaration for declaration in declarations if not declaration.name.startswith("--"))
        self._add_pseudo_rules(selectors, declarations, certain, content)
        if not declarations:
            return
        for selector in selectors:
            self.check_time()
            self.order += 1
            try:
                found: Specificity | None = specificity(selector)
            except _PseudoElement:
                self.draws_past_judging = self.draws_past_judging or (
                    _could_hide_a_line(declarations)
                    if _FIRST_LINE.search(selector) is not None
                    else _styled_box(selector) is not None and _could_draw_over(declarations)
                )
                if _CONTROL_PART.search(selector) is not None and _could_draw_over(declarations):
                    self.page_wide.add(PageWide.CONTROL_PART)
                if _KNOWN_PSEUDO_ELEMENT.search(selector) is None:
                    # A browser that doesn't know it drops the whole rule, for every selector in its list.
                    self.uncertain += 1
                continue
            except _UnreadableSelector:
                found = None
            compiled: soupsieve.SoupSieve | None = None
            pseudo_classes = _pseudo_classes(selector)
            if found is not None and (pseudo_classes is not None or not _OLD_SOUPSIEVE):
                try:
                    compiled = soupsieve.compile(selector)
                except (soupsieve.SelectorSyntaxError, NotImplementedError, ValueError, TypeError):
                    compiled = None
            settled = compiled is not None and pseudo_classes is not None
            applies = certain and settled
            # Whatever a rule sets, it might set on any element when what it matches isn't settled.
            bearing = _JUDGED_PROPERTIES if settled else _COLLECTED_PROPERTIES
            if not applies and any(declaration.name in bearing for declaration in declarations):
                self.uncertain += 1
            self.page_wide.update(_PAGE_STATES[name] for name in pseudo_classes or () if name in _PAGE_STATES)
            depth = _match_depth(selector) if compiled is not None else None
            quick = read_quick_selector(selector) if compiled is not None else None
            self.rules.append(_Rule(selector, found, declarations, applies, self.order, compiled, depth, quick))

    def add_keyframes(self, name: str, frames: Iterable[str]) -> None:
        if any(
            PageWide.UNLISTED in page_wide(frame)
            or any(declaration.name in _COLLECTED_PROPERTIES for declaration in parse_declarations(frame))
            for frame in frames
        ):
            self.keyframes.add(_animation_name(name))

    def _add_pseudo_rules(
        self, selectors: Sequence[str], declarations: Sequence[Declaration], certain: bool, content: str | None
    ) -> None:
        hiding = [declaration for declaration in declarations if declaration.name in HIDING_PROPERTIES]
        if content is None and not hiding:
            return
        values = {declaration.name: declaration.value for declaration in hiding}
        important = frozenset(declaration.name for declaration in hiding if declaration.important)
        for selector in selectors:
            box = _styled_box(selector)
            if box is None:
                continue
            self.check_time()
            element, pseudo_element = box
            found: Specificity | None
            compiled: soupsieve.SoupSieve | None = None
            alike = _pseudo_classes(element) is not None
            try:
                types = specificity(element)
                found = (types[0], types[1], types[2] + 1)
                # A selector soupsieve can't match quickly on any element counts as one that can't be matched.
                if _match_depth(element) is None and (alike or not _OLD_SOUPSIEVE):
                    compiled = soupsieve.compile(element)
            except (_PseudoElement, _UnreadableSelector):
                found = None
            except (soupsieve.SelectorSyntaxError, NotImplementedError, ValueError, TypeError):
                compiled = None
            self.order += 1
            applies = certain and alike
            self.pseudo_rules.append(
                PseudoRule(element, pseudo_element, found, self.order, applies, values, important, content, compiled)
            )


# What a quoted string holds: characters other than its quote, a backslash or a newline, and escapes, a backslash and
# the character after it. A pattern that repeats either kind one character at a time keeps the regex engine's place
# for each, about 150 bytes a character: 145 MB for a string of 1 MB, such as an image written into a stylesheet. Runs
# of plain characters cost nothing, and each match stops after so many escapes, so a string of nothing but escapes
# costs no more.
_MAX_ESCAPES_A_MATCH: Final[int] = 1_000
_STRING_BODY: Final[Mapping[str, re.Pattern[str]]] = {
    quote: re.compile(rf"[^{quote}\\\n]*(?:\\.[^{quote}\\\n]*){{0,{_MAX_ESCAPES_A_MATCH}}}", re.DOTALL)
    for quote in "\"'"
}


def _string_end(css: str, start: int) -> tuple[int, bool]:
    """Where the string whose quote is at start ends, and whether it's closed: just past its closing quote, or, when a
    newline or the end of css comes first, where it stops."""
    body = _STRING_BODY[css[start]]
    position = start + 1
    while True:
        match = body.match(css, position)
        position = position if match is None else match.end()
        if position >= len(css):
            return position, False
        character = css[position]
        if character == css[start]:
            return position + 1, True
        # A backslash with nothing after it escapes nothing.
        if character == "\n" or position + 1 >= len(css):
            return position, False
        # The match stopped at its count of escapes, before this one.
        position += 2


_COMMENT_OR_QUOTE: Final[re.Pattern[str]] = re.compile(r"/\*|[\"']")
# A character that starts a string or an escape, or one that bears on a stylesheet's structure.
_STRUCTURE: Final[re.Pattern[str]] = re.compile(r"[\"'\\{};()]")


def _without_comments(css: str) -> str:
    """css with each comment outside a string written as a form feed, which is a space to everything but
    _pseudo_classes."""
    pieces: list[str] = []
    kept = position = 0
    while (found := _COMMENT_OR_QUOTE.search(css, position)) is not None:
        start = found.start()
        if found.group() == "/*":
            end = css.find("*/", start + 2)
            pieces += [css[kept:start], "\f"]
            kept = position = len(css) if end == -1 else end + 2
        else:
            end, closed = _string_end(css, start)
            # A quote no string closes is read as any other character.
            position = end if closed else start + 1
    pieces.append(css[kept:])
    return "".join(pieces)


def _structure(css: str) -> Iterable[tuple[int, str]]:
    """Each {, }, ;, ( and ) outside strings and escapes, and where it is."""
    position = 0
    while (found := _STRUCTURE.search(css, position)) is not None:
        start, character = found.start(), found.group()
        if character in "\"'":
            # An unclosed string runs up to the newline or the end that stops it.
            position, _ = _string_end(css, start)
        elif character == "\\":
            position = start + 2
        else:
            yield start, character
            position = start + 1


@dataclass(frozen=True)
class _Outline:
    """Where a stylesheet's blocks and statements end, found in one pass."""

    css: str
    # Positions of {, } and ; outside brackets, strings and escapes, in order.
    positions: list[int]
    closing: dict[int, int]
    # How many } close nothing.
    stray_braces: int = 0


def _outline(css: str) -> _Outline:
    positions: list[int] = []
    closing: dict[int, int] = {}
    open_braces: list[int] = []
    stray_braces = 0
    parentheses = 0
    for position, token in _structure(css):
        if token == "(":
            parentheses += 1
        elif token == ")":
            parentheses = max(0, parentheses - 1)
        elif parentheses == 0:
            positions.append(position)
            if token == "{":
                open_braces.append(position)
            elif token == "}" and open_braces:
                closing[open_braces.pop()] = position
            elif token == "}":
                stray_braces += 1
    for position in open_braces:
        closing[position] = len(css)
    return _Outline(css, positions, closing, stray_braces)


# A statement or block: its prelude, and the span of its block or None.
_Item = tuple[str, tuple[int, int] | None]


def _items(outline: _Outline, start: int, end: int) -> list[_Item]:
    """The statements and blocks between start and end: (prelude, the block's span or None)."""
    items: list[_Item] = []
    css = outline.css
    cursor = start
    index = bisect.bisect_left(outline.positions, start)
    while index < len(outline.positions) and outline.positions[index] < end:
        position = outline.positions[index]
        character = css[position]
        if character == ";":
            items.append((css[cursor:position], None))
            cursor = position + 1
        elif character == "{":
            close = min(outline.closing.get(position, end), end)
            items.append((css[cursor:position], (position + 1, close)))
            cursor = close + 1
            index = bisect.bisect_left(outline.positions, cursor)
            continue
        else:
            # A stray } closes nothing at this level.
            cursor = position + 1
        index += 1
    if css[cursor:end].strip():
        items.append((css[cursor:end], None))
    return items


def _blocks(items: Iterable[_Item]) -> Iterator[tuple[str, tuple[int, int]]]:
    return ((prelude, block) for prelude, block in items if block is not None)


# Each level of nested rules wraps its parents' selectors in another :is(), so a rule nested deeper than the selectors
# loupe reads has one it couldn't read anyway. Past this, a stylesheet nested thousands deep would run past Python's
# recursion limit.
_MAX_RULE_NESTING: Final[int] = _MAX_SELECTOR_NESTING
# A nested rule's selector holds its parents' once for each &, so each level of rules with two of them doubles it:
# 30 levels, in under 200 bytes, would write out a selector of billions of characters. Real ones run to hundreds.
_MAX_NESTED_SELECTOR_LENGTH: Final[int] = 10_000


def _nested(parents: Sequence[str], selector: str) -> str | None:
    """A nested rule's selector, written out in full as CSS nesting defines it, or None when it would be longer than
    _MAX_NESTED_SELECTOR_LENGTH, which is worked out before anything is written."""
    selector = selector.strip()
    places = selector.count("&")
    # ":is(" and ")" around the parents, with ", " between them.
    parent_length = sum(len(parent) for parent in parents) + 2 * len(parents) + 3
    length = len(selector) - places + parent_length * places if places else parent_length + 1 + len(selector)
    if length > _MAX_NESTED_SELECTOR_LENGTH:
        return None
    parent = f":is({', '.join(parents)})"
    if places:
        return selector.replace("&", parent)
    return f"{parent} {selector}"


def _collect(
    outline: _Outline,
    items: list[_Item],
    parents: Sequence[str] | None,
    certain: bool,
    rules: _RuleList,
    depth: int = 0,
) -> None:
    if depth > _MAX_RULE_NESTING:
        # What's nested this deep isn't read, so a rule in it might apply.
        rules.uncertain += 1
        return
    if parents is not None:
        texts = [prelude for prelude, block in items if block is None and not prelude.strip().startswith("@")]
        declarations = [declaration for text in texts for declaration in parse_declarations(text)]
        rules.add(parents, declarations, certain, _content_declaration(texts))
        if not rules.page_wide >= _SET_BY_DECLARATIONS:
            found = {trait for text in texts for trait in page_wide(text)}
            if all(_FOR_A_BLOCK.search(parent) for parent in parents):
                found.discard(PageWide.PADDED)
            rules.page_wide |= found
            if texts and any(_HOLDS_TEXT.search(parent) for parent in parents):
                rules.page_wide.add(PageWide.UNLISTED)
    for prelude, block in items:
        prelude = prelude.strip()
        if prelude.startswith("@"):
            name_end, name = _read_name(prelude, 1)
            name = name.lower()
            if block is None:
                rules.imports += name == "import"
                # A default namespace that isn't HTML's leaves the rules after it for none of the page's elements.
                rules.uncertain += name == "namespace"
                continue
            inner = _items(outline, *block)
            if name == "media":
                applies = media_applies(prelude[name_end:])
                if applies is not False:
                    _collect(outline, inner, parents, certain and applies is True, rules, depth + 1)
            elif name in _KEYFRAMES:
                rules.add_keyframes(prelude[name_end:], [outline.css[start:end] for _, (start, end) in _blocks(inner)])
            elif name == "property":
                # What var() reads where nothing sets the property, or where it isn't inherited, comes from here.
                rules.custom.append((prelude[name_end:].strip(), "", 1, False))
            elif name == "font-face":
                if any(prelude.partition(":")[0].strip().lower() in _FONT_METRICS for prelude, _ in inner):
                    rules.page_wide.add(PageWide.UNLISTED)
            elif name not in _AT_RULES_WITHOUT_RULES:
                _collect(outline, inner, parents, False, rules, depth + 1)
            continue
        if block is None:
            # At the top of a stylesheet a browser takes text that ends in a semicolon for the start of the next rule,
            # and drops that rule.
            rules.uncertain += parents is None and bool(prelude)
            continue
        selectors = split_selector_list(prelude)
        if parents is not None:
            written = [_nested(parents, selector) for selector in selectors]
            selectors = [selector for selector in written if selector is not None]
            if len(selectors) < len(written):
                # A selector too long to write out isn't read, so the rules in its block might apply.
                rules.uncertain += 1
                continue
        if selectors:
            _collect(outline, _items(outline, *block), selectors, certain, rules, depth + 1)


def parse_stylesheet(css: str, rules: _RuleList, *, certain: bool = True) -> None:
    """Add css's rules that bear on hiding to rules, in order."""
    outline = _outline(_without_comments(css))
    # A brace that closes nothing is part of the next rule's selector to a browser, which drops the rule.
    rules.uncertain += outline.stray_braces
    _collect(outline, _items(outline, 0, len(outline.css)), None, certain, rules)


# Media queries


_RANGE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?P<low>[^<>=]+?)\s*(?P<low_op><=|<|>=|>|=)\s*)?(?P<name>width|height)"
    r"(?:\s*(?P<high_op><=|<|>=|>|=)\s*(?P<high>[^<>=]+?))?$"
)


def _compare(left: float, operator: str, right: float) -> bool:
    return {
        "<": left < right,
        "<=": left <= right,
        ">": left > right,
        ">=": left >= right,
        "=": left == right,
    }[operator]


def _feature(text: str) -> bool | None:
    text = " ".join(text.split())
    name, colon, value = text.partition(":")
    if colon:
        name, value = name.strip(), value.strip()
        if name in ("min-width", "max-width", "width", "min-height", "max-height", "height"):
            size = length_in_px(value)
            if size is None:
                return None
            actual = ASSUMED_VIEWPORT_WIDTH_PX if name.endswith("width") else ASSUMED_VIEWPORT_HEIGHT_PX
            operator = ">=" if name.startswith("min-") else "<=" if name.startswith("max-") else "="
            return _compare(actual, operator, size)
        if name == "orientation" and value in ("landscape", "portrait"):
            return (value == "landscape") == (ASSUMED_VIEWPORT_WIDTH_PX >= ASSUMED_VIEWPORT_HEIGHT_PX)
        return None
    match = _RANGE.match(text)
    if match is None or (match.group("low") is None and match.group("high") is None):
        return None
    actual = ASSUMED_VIEWPORT_WIDTH_PX if match.group("name") == "width" else ASSUMED_VIEWPORT_HEIGHT_PX
    result = True
    if match.group("low") is not None:
        low = length_in_px(match.group("low").strip())
        if low is None:
            return None
        result = result and _compare(low, match.group("low_op"), actual)
    if match.group("high") is not None:
        high = length_in_px(match.group("high").strip())
        if high is None:
            return None
        result = result and _compare(actual, match.group("high_op"), high)
    return result


def _media_query(query: str) -> bool | None:
    words = query.split(None, 1)
    negated = bool(words) and words[0] == "not"
    if words and words[0] in ("not", "only"):
        query = words[1] if len(words) > 1 else ""
    if re.search(r"\bor\b|\bnot\b", query):
        return None
    result: bool | None = True
    # White space is collapsed before the split: splitting on \s+and\s+ read a run of spaces once for each space in
    # it, and a page can write a media query with as many as it likes.
    for part in " ".join(query.split()).split(" and "):
        part = part.strip()
        if part.startswith("(") and part.endswith(")"):
            answer = _feature(part[1:-1])
        elif part in ("all", "screen"):
            answer = True
        elif part in _NO_MEDIA_TYPES:
            answer = False
        else:
            answer = None
        if answer is False:
            result = False
            break
        if answer is None:
            result = None
    if result is None:
        return None
    return not result if negated else result


def media_applies(media: str) -> bool | None:
    """Whether a media query list holds at the assumed desktop viewport: None when it can't be told."""
    queries = split_selector_list(media.strip().lower())
    if not queries:
        return True
    answers = [_media_query(query) for query in queries]
    if any(answer is True for answer in answers):
        return True
    if all(answer is False for answer in answers):
        return False
    return None


# Applying the rules


@dataclass(frozen=True)
class StyleHiding:
    reasons: tuple[str, ...]
    # True when a rule in a stylesheet, not the style attribute alone, decides at least one reason.
    from_stylesheet: bool
    # The family of each reason: see HidingReason.
    families: frozenset[str]


class Drawn(Enum):
    """What a browser may draw of an element, whether or not its text can be seen."""

    NOTHING = "nothing"  # Neither it nor anything in it.
    CONTENTS = "contents"  # Only what's in it.
    ALL = "all"


# Elements a browser doesn't display unless the page's styles say so.
_UNDISPLAYED_TAGS: Final[frozenset[str]] = frozenset(
    """area base basefont datalist head link meta noembed noframes param rp script style template title""".split()
)


def _undisplayed(element: Tag) -> bool:
    """True when a browser displays element only if a style says so: a rule for its tag or its hidden attribute, which
    a page's own styles override."""
    if element.name.lower() in _UNDISPLAYED_TAGS:
        return True
    return (
        element.has_attr("hidden")
        # Found by a search in the page, so it's laid out, box and all.
        and _attribute(element, "hidden").strip().lower() != "until-found"
        # Neither a drawing nor a formula has the attribute.
        and element.name.lower() not in ("embed", "svg", "math")
        and not _inside(element, frozenset({"svg", "math"}))
    )


# The properties that can bring text back into sight inside an element that hides its own, by the family of the way it
# does, and the elements whose text a browser gives a size, an indent and a colour of its own.
_UNDONE_BY: Final[dict[str, tuple[str, ...]]] = {
    "visibility": ("visibility",),
    "font-size": ("font-size",),
    "text-indent": ("text-indent",),
    "colour": ("color", "background-color", "background-image"),
}
_LETTERS_OF_THEIR_OWN: Final[frozenset[str]] = frozenset({"button", "input", "select", "textarea"})
# What a browser's own styles leave as it is in the element around it.
_AS_AROUND_IT: Final[frozenset[str]] = frozenset({"inherit", "unset", "revert"})


_VAR: Final[re.Pattern[str]] = re.compile(r"var\(\s*(--[^\s,()]+)\s*(?:,\s*([^()]*))?\)")
# var() inside a custom property's value is followed this many times, which also ends a cycle.
_MAX_VAR_DEPTH: Final[int] = 8
_ROOT_SELECTORS: Final[frozenset[str]] = frozenset({":root", "html"})


class CustomProperties:
    """The custom properties var() can be read from: each set once on the page, on :root or html, and nowhere else.

    One set on the root reaches every element, so its value is known
    wherever it's used. One set anywhere else, or more than once, could hold
    a different value in different places, so a var() naming it is left
    unread. A var() naming one set nowhere takes its fallback.
    """

    def __init__(self, values: Mapping[str, str], declared: frozenset[str]) -> None:
        self._values = dict(values)
        self._declared = declared

    def __repr__(self) -> str:
        return f"CustomProperties(readable={len(self._values)}, declared={len(self._declared)})"

    @classmethod
    def from_declarations(
        cls, rules: Iterable[tuple[str, str, int, bool]], elsewhere: Iterable[str]
    ) -> CustomProperties:
        """rules holds what _RuleList.custom does, and elsewhere the name of every custom property set in a style
        attribute."""
        counts: dict[str, int] = {}
        on_root: dict[str, str] = {}
        for name, value, count, certain_on_root in rules:
            counts[name] = counts.get(name, 0) + count
            if certain_on_root:
                on_root[name] = value
        for name in elsewhere:
            counts[name] = counts.get(name, 0) + 1
        readable = {name: value for name, value in on_root.items() if counts[name] == 1}
        return cls(readable, frozenset(counts))

    def substitute(self, value: str) -> str | None:
        """value with every var() in it replaced, or None when one can't be read."""
        for _ in range(_MAX_VAR_DEPTH):
            if "var(" not in value:
                return value
            unread = False

            def replace(match: re.Match[str]) -> str:
                nonlocal unread
                name, fallback = match.group(1), match.group(2)
                if name in self._values:
                    return self._values[name]
                if name not in self._declared and fallback is not None and fallback.strip():
                    return fallback.strip()
                unread = True
                return ""

            value = _VAR.sub(replace, value)
            if unread:
                return None
        return None


NO_CUSTOM_PROPERTIES: Final[CustomProperties] = CustomProperties({}, frozenset())

# The selector matches one page gets, its own and its shadow roots' together. The count is the limit, so a page gets
# the same result however busy the machine is: of the 92 public pages swept in December, the median needs 25,000
# matches and the most 1,180,000. One match can walk all of an element's ancestors or its whole subtree, though, and
# what a match costs can't be told from its selector, so the time from the first match is a backstop for pages whose
# matches are slow, and the check says when it was the time that stopped it, since that result depends on the
# machine. The page that needs the most takes 4 s on a laptop, and 20 s leaves room under MAX_SCAN_SECONDS for the
# rest of the scan.
MAX_SELECTOR_MATCHES: Final[int] = 2_000_000
MAX_MATCHING_SECONDS: Final[float] = 20.0
# What a report says, after its subject, when MAX_MATCHING_SECONDS stopped the matching before the count did.
TIMED_OUT_MATCHING: Final[str] = (
    "ran out of time matching selectors, so the rules left counted as rules that might apply, and this result can "
    "differ from run to run"
)


# What it says when the count stopped it.
STOPPED_MATCHING: Final[str] = (
    "stopped matching selectors at its limit for a page, and took the rest as rules that might apply"
)


class MatchBudget:
    """The selector matches one page has left. Once they're used up, or the time is, every rule left to try counts
    as one that might apply."""

    def __init__(self) -> None:
        self._left = MAX_SELECTOR_MATCHES
        self._deadline: float | None = None
        self.spent = False
        # True when the time ran out before the count did.
        self.timed_out = False

    def take(self) -> bool:
        """Count one match, or return False when there are none left, from then on. The count is checked first, so
        a page that uses it up stops at the same match on any machine."""
        if self.spent:
            return False
        if self._left <= 0:
            self.spent = True
            return False
        now = time.monotonic()
        if self._deadline is None:
            self._deadline = now + MAX_MATCHING_SECONDS
        if now >= self._deadline:
            self.spent = self.timed_out = True
            return False
        self._left -= 1
        return True


class StyleCascade:
    """A page's rules that bear on hiding, applied element by element with the cascade."""

    def __init__(
        self,
        rules: Sequence[_Rule],
        custom: CustomProperties = NO_CUSTOM_PROPERTIES,
        budget: MatchBudget | None = None,
        keyframes: frozenset[str] = frozenset(),
        page_wide: frozenset[PageWide] = frozenset(),
        body: Tag | None = None,
        *,
        quirks: bool = False,
    ) -> None:
        self._page_wide = page_wide
        # With quirks, on a page with no doctype or an old one, a table takes its text's colour from the body and its
        # size from the browser, whatever it's in.
        self._quirks = quirks
        self._body = body
        self._link_colours = _link_colours(body)
        # The root element's font size, which rem goes by, in px.
        self._root_size = PX_PER_EM
        self._custom = custom
        self._keyframes = keyframes
        self._budget = MatchBudget() if budget is None else budget
        self._buckets: dict[_IndexKey, list[_Rule]] = {}
        for rule in rules:
            self._buckets.setdefault(index_key(rule.selector), []).append(rule)
        self._resolved: dict[int, _Resolved] = {}
        self._depths: dict[int, int] = {}
        self._names = ElementNames()
        # What each element inherits from its ancestors, worked out once for each element, so that a page nested deep
        # is climbed once rather than once for every element in it.
        self._inherited_colours: dict[int, tuple[str, bool] | _BrowsersOwn | None | _Unsettled] = {}
        self._behind: dict[int, _Behind] = {}
        self._opacities: dict[int, float | None] = {}
        # Each element's font size, in px, and the zoom it's drawn at, at their smallest.
        self._sizes: dict[int, tuple[float, float]] = {}

    def _matching(self, element: Tag) -> Iterable[tuple[_Rule, bool]]:
        """Each rule that matches element or might, and whether it certainly applies."""
        for key in _element_keys(element):
            for rule in self._buckets.get(key, ()):
                if (
                    rule.compiled is None
                    or (rule.match_depth is not None and self._depth(element) > rule.match_depth)
                    or not self._budget.take()
                ):
                    yield rule, False
                elif rule.matches(element, self._names):
                    yield rule, rule.certain

    def _depth(self, element: Tag) -> int:
        """How many elements element is inside, the document counted, worked out once for each element."""
        unknown: list[Tag] = []
        node: Tag | None = element
        while node is not None and id(node) not in self._depths:
            unknown.append(node)
            node = node.parent
        depth = -1 if node is None else self._depths[id(node)]
        for inside in reversed(unknown):
            depth += 1
            self._depths[id(inside)] = depth
        return depth

    def _resolve(self, element: Tag) -> _Resolved:
        """The winning declaration of each property for element, and what might apply instead."""
        cached = self._resolved.get(id(element))
        if cached is not None:
            return cached
        resolved = _Resolved({}, {})
        for rule, certain in self._matching(element):
            for position, declaration in enumerate(rule.declarations):
                key: _CascadeKey = (
                    declaration.important,
                    False,
                    rule.specificity if rule.specificity is not None else _MOST_SPECIFIC,
                    rule.order,
                    position,
                )
                if certain and _decides(declaration):
                    _keep_highest(resolved.winners, declaration.name, key, declaration.value, True)
                else:
                    _add_alternative(resolved, declaration.name, key, declaration.value)
        for declaration in _presentational_hints(element):
            _keep_highest(resolved.winners, declaration.name, _HINT_KEY, declaration.value, False)
        style = element.get("style")
        if isinstance(style, str):
            _add_style_attribute(resolved, style)
        self._resolved[id(element)] = resolved
        return resolved

    def hiding(self, element: Tag) -> StyleHiding | None:
        """How element's styles hide it, or None. Only what's certain counts: see the module docstring."""
        if element.name.lower() in _WHOLE_PAGE_ELEMENTS:
            own = _Resolved({}, {})
            style = element.get("style")
            if isinstance(style, str):
                _add_style_attribute(own, style)
            return _decide(own.winners, own.alternatives)
        resolved = self._resolve(element)
        decided = _decide(resolved.winners, resolved.alternatives)
        if decided is not None:
            return decided
        return self._colour_hiding(element)

    def _settled(self, element: Tag, name: str) -> tuple[str, bool] | None | _Unsettled:
        """element's winning value of name and whether a stylesheet set it, None when nothing sets it, or
        UNSETTLED when a rule that might apply could set it instead."""
        resolved = self._resolve(element)
        winner = resolved.winners.get(name)
        for key in resolved.alternatives.get(name, {}).values():
            if winner is None or key > winner[0]:
                return UNSETTLED
        if winner is None:
            return None
        value = self._custom.substitute(winner[1])
        # A value with a var() it can't read could be anything.
        return UNSETTLED if value is None else (value, winner[2])

    def _browsers_colour(self, element: Tag) -> _BrowsersOwn | None | _Unsettled:
        """What a browser draws element's text in when the page sets no colour on it, whatever it's in, or None when
        that's what's around it."""
        name = element.name.lower()
        if name == "a" and element.has_attr("href"):
            return self._link_colours
        if name == "mark":
            return _ON_A_HIGHLIGHT
        return _IN_A_CONTROL if name in _LETTERS_OF_THEIR_OWN else None

    def _inherited_colour(self, element: Tag) -> tuple[str, bool] | _BrowsersOwn | None | _Unsettled:
        """The color element's text inherits: the settled value of the nearest of element and its ancestors that sets
        one or that a browser gives one, UNSETTLED when the nearest might be set otherwise, or None when none has one."""
        climbed: list[Tag] = []
        found: tuple[str, bool] | _BrowsersOwn | None | _Unsettled = None
        # Loupe's tree can have the body inside a table, where a browser's never does.
        from_body = False
        node: Tag | None = element
        while node is not None and node.name != "[document]":
            if id(node) in self._inherited_colours:
                found = self._inherited_colours[id(node)]
                break
            climbed.append(node)
            own = self._settled(node, "color") or self._browsers_colour(node)
            if own is not None:
                found = own
                break
            if self._quirks and not from_body and node.name.lower() == "table":
                node, from_body = self._body, True
            else:
                node = node.parent
        for each in climbed:
            self._inherited_colours[id(each)] = found
        return found

    def _text_colour(self, element: Tag) -> tuple[Colour, bool] | None:
        """The colour element's text is drawn in, set on it or inherited, or None when it can't be told."""
        settled = self._inherited_colour(element)
        if not isinstance(settled, tuple):
            return None
        colour = parse_colour(settled[0])
        return None if colour is None else (colour, settled[1])

    def _own_background(self, element: Tag) -> tuple[list[Colour], bool, bool] | _Unjudged:
        """The layers element's own background paints, picture first, whether a stylesheet set any, and whether the
        page did rather than the browser, or why they can't be told."""
        image = self._settled(element, "background-image")
        colour = self._settled(element, "background-color")
        clip = self._settled(element, "background-clip")
        if image is UNSETTLED or colour is UNSETTLED or clip is UNSETTLED:
            return _Unjudged.UNSETTLED
        if isinstance(clip, tuple) and clip[0] not in _BEHIND_TEXT:
            return _Unjudged.PICTURE
        layers: list[Colour] = []
        from_stylesheet = False
        if isinstance(image, tuple) and image[0] != "none":
            painted = single_colour_gradient(image[0])
            if painted is None:
                return _Unjudged.PICTURE
            layers.append(painted)
            from_stylesheet = image[1]
        if isinstance(colour, tuple):
            parsed = parse_colour(colour[0])
            if parsed is None:
                return _Unjudged.UNREADABLE
            if parsed[3] > 0:
                layers.append(parsed)
                from_stylesheet = from_stylesheet or colour[1]
        declared = bool(layers)
        if colour is None and element.name.lower() in _BROWSERS_BACKGROUNDS:
            layers.append(_BROWSERS_BACKGROUNDS[element.name.lower()])
        return layers, from_stylesheet, declared

    def _behind_text(self, element: Tag) -> _Behind:
        """What's behind element's text: its own and its ancestors' backgrounds, up to the first whose top layer is
        opaque, blended over white from the highest down, as a browser paints them."""
        climbed: list[Tag] = []
        behind = _NOTHING_BEHIND
        node: Tag | None = element
        while node is not None and node.name != "[document]":
            if id(node) in self._behind:
                behind = self._behind[id(node)]
                break
            climbed.append(node)
            node = node.parent
        for each in reversed(climbed):
            behind = self._painted_on(behind, each)
            self._behind[id(each)] = behind
        return behind

    def _painted_on(self, under: _Behind, element: Tag) -> _Behind:
        """What's behind the text in element, given what's under element."""
        own = self._own_background(element)
        if isinstance(own, _Unjudged):
            return _Behind(_WHITE, False, False, own, None)
        layers, from_stylesheet, declared = own
        if not layers:
            return under
        if self._paints_the_page(element, under):
            fallback: tuple[Colour, ...] | None = ()
        elif under.unjudged is not None or under.fallback is None or len(under.fallback) == _MAX_FALLBACKS:
            fallback = None
        else:
            fallback = (*under.fallback, under.colour) if under.colour not in under.fallback else under.fallback
        if layers[-1][3] < 1:
            if under.unjudged is not None:
                return under
            from_stylesheet, declared = under.from_stylesheet or from_stylesheet, under.layered or declared
        colour = under.colour
        for layer in reversed(layers):
            colour = _blend(layer, colour)
        return _Behind(colour, from_stylesheet, declared, None, fallback)

    def _paints_the_page(self, element: Tag, under: _Behind) -> bool:
        """True when a browser paints element's background behind the whole page: the <html>'s, or the <body>'s when
        the <html> has none."""
        name = element.name.lower()
        if name != "html" and not (name == "body" and under is _NOTHING_BEHIND):
            return False
        return "contents" not in self._values(self._resolve(element))("display")

    def _background(self, element: Tag) -> tuple[Colour, bool] | None:
        """The colour behind element's text, from its own and its ancestors' backgrounds, or None when it can't be told."""
        behind = self._behind_text(element)
        if behind.unjudged is not None or not behind.layered:
            return None
        return behind.colour, behind.from_stylesheet

    def _colour_hiding(self, element: Tag) -> StyleHiding | None:
        """CONTRAST_REASON when both colours are declared and too close to see apart, as the module docstring says."""
        text = self._text_colour(element)
        if text is None:
            return None
        background = self._background(element)
        if background is None:
            return None
        if contrast_ratio(text[0], background[0]) >= MIN_CONTRAST:
            return None
        return StyleHiding((CONTRAST_REASON,), text[1] or background[1], frozenset({"colour"}))

    def drawn(self, element: Tag) -> Drawn:
        """What a browser may draw of element: less than ALL only when that's certain."""
        resolved = self._resolve(element)
        if "display" not in resolved.winners and "display" not in resolved.alternatives and _undisplayed(element):
            # What's in a page's <head> but doesn't belong there, a browser moves to the <body>.
            return Drawn.CONTENTS if element.name.lower() == "head" else Drawn.NOTHING
        # hiding leaves a stylesheet hiding the whole page to a browser.
        if not resolved.winners or element.name.lower() in _WHOLE_PAGE_ELEMENTS:
            return Drawn.ALL
        hiding = _decide(resolved.winners, resolved.alternatives)
        if hiding is None:
            return Drawn.ALL
        if "display" in hiding.families:
            return Drawn.NOTHING
        # In the flow of the page, a box nobody sees still moves what's after it.
        if self._animated(self._values(resolved)) or not all(
            position in ("absolute", "fixed") for position in self._values(resolved)("position") or [""]
        ):
            return Drawn.ALL
        if hiding.families & {"opacity", "clip", "clip-path"}:
            return Drawn.NOTHING
        return Drawn.CONTENTS if "visibility" in hiding.families else Drawn.ALL

    def undoes(self, element: Tag, family: str) -> bool:
        """True when element's text could be seen inside an element that hides its own in a way of family."""
        names = _UNDONE_BY.get(family, ())
        if names and family != "visibility" and element.name.lower() in _LETTERS_OF_THEIR_OWN:
            return True
        if names and family != "visibility" and self._quirks and element.name.lower() == "table":
            return True
        if family == "colour" and (
            element.name.lower() == "mark" or (element.name == "a" and element.has_attr("href"))
        ):
            return True
        values = self._values(self._resolve(element))
        return any(
            not any(reason.family == family for reason in hiding_reasons({name: value}))
            for name in names
            for value in values(name)
            if value not in _AS_AROUND_IT
        )

    # What a browser has to judge

    def concerns(self, element: Tag, *, has_text: bool, skip: frozenset[Signal] = frozenset()) -> set[Signal]:
        """What about element's styles only a browser can judge: Signal.PLACED, Signal.STYLES and, for an element
        with text of its own, Signal.COLOURS. Signals in skip, already found, aren't looked for again.

        Every rule that might apply counts, not only the winning one.
        """
        found: set[Signal] = set()
        resolved = self._resolve(element)
        read = self._values(resolved)

        def values(name: str) -> list[str]:
            """What read gives, with each var() as it's written."""
            winner = resolved.winners.get(name)
            return ([winner[1]] if winner is not None else []) + list(resolved.alternatives.get(name, ()))

        # Most elements have no styles of their own, and each check below that reads only those finds nothing in none.
        styled = bool(resolved.winners or resolved.alternatives)
        if styled and Signal.PLACED not in skip and _placed(read):
            found.add(Signal.PLACED)
        if Signal.STYLES not in skip and (
            self._faded(element)
            or self._shrunk(element)
            or (element.name.lower() == "font" and names_pictures(_attribute(element, "face")))
            or (
                styled
                and (
                    _styled_past_judging(values)
                    or _drawn_unreadable(read)
                    or self._animated(read)
                    or _outgrown(element, read)
                    or self._over_the_line_above(element, read)
                    # Displayed all the same, or possibly.
                    or (_undisplayed(element) and any(value != "none" for value in read("display")))
                    # hiding leaves a stylesheet hiding the whole page to a browser, since a script often shows it
                    # again.
                    or (element.name.lower() in _WHOLE_PAGE_ELEMENTS and _decide(resolved.winners, {}) is not None)
                )
            )
        ):
            found.add(Signal.STYLES)
        if Signal.COLOURS not in skip and (
            (has_text and self._colours_unjudged(element)) or self._colours_others(element)
        ):
            found.add(Signal.COLOURS)
        return found

    def _values(self, resolved: _Resolved) -> Callable[[str], list[str]]:
        """A function giving every value resolved could give a property, with each var() the page's own custom
        properties settle replaced."""

        def values(name: str) -> list[str]:
            winner = resolved.winners.get(name)
            written = ([winner[1]] if winner is not None else []) + list(resolved.alternatives.get(name, ()))
            return [self._custom.substitute(value) or value for value in written]

        return values

    def _shrunk(self, element: Tag) -> bool:
        """True when the sizes set on element and its ancestors, each a share of the one around it, could make its
        text too small to read."""
        climbed: list[Tag] = []
        size, zoom = PX_PER_EM, 1.0
        node: Tag | None = element
        while node is not None and node.name != "[document]":
            if id(node) in self._sizes:
                size, zoom = self._sizes[id(node)]
                break
            climbed.append(node)
            node = node.parent
        for each in reversed(climbed):
            resolved = self._resolve(each)

            def candidates(name: str) -> list[str]:
                winner = resolved.winners.get(name)
                return ([winner[1]] if winner is not None else []) + list(resolved.alternatives.get(name, ()))

            root = PX_PER_EM if each.name.lower() == "html" else self._root_size
            sizes = [_font_px(value, size, root) for value in candidates("font-size")]
            size = min(sizes, default=size * _SHRINKING_TAGS.get(each.name.lower(), 1.0))
            zoom *= min([1.0, *(scale for value in candidates("zoom") if (scale := _scale_of(value)) is not None)])
            self._sizes[id(each)] = (size, zoom)
            if each.name.lower() == "html":
                self._root_size = size
        return 0 < size * zoom < _TINY_TEXT_PX

    def _over_the_line_above(self, element: Tag, values: Callable[[str], list[str]]) -> bool:
        """True when element is drawn in a line of text with a border or a background that could reach over the line
        before."""
        displays = values("display")
        a_block = element.name.lower() in _BLOCK_TAGS
        if "inline" not in displays if a_block else displays == ["block"]:
            return False
        if any(_wider_than(_LINE_GAP_PX, values(name)) for name in _BORDERS):
            return True
        # Padding on a block's own tag isn't counted with the rest of the page's.
        return (a_block or PageWide.PADDED in self._page_wide) and any(
            value not in ("transparent", "none", *_GLOBAL_KEYWORDS)
            for name in ("background-color", "background-image")
            for value in values(name)
        )

    def _colours_others(self, element: Tag) -> bool:
        """True when element colours text outside it: a table's column, its cells, and the body's attributes, links."""
        name = element.name.lower()
        if name in ("col", "colgroup"):
            own = self._own_background(element)
            return isinstance(own, _Unjudged) or bool(own[0])
        if name != "body":
            return False
        links = [_attribute(element, attribute) for attribute in ("link", "vlink", "alink")]
        behind = self._behind_text(element)
        return any(
            (colour := parse_colour(_hinted_colour(link))) is None
            or behind.unjudged is not None
            or contrast_ratio(colour, behind.colour) < MIN_CONTRAST
            for link in links
            if link.strip()
        )

    def _animated(self, values: Callable[[str], list[str]]) -> bool:
        """True when an animation that changes something the checks read could run on an element with values."""
        return any(
            "var(" in value or any(_animation_name(part) in self._keyframes for part in re.split(r"[\s,]+", value))
            for name in _ANIMATIONS
            for value in values(name)
        )

    def _lowest_opacity(self, element: Tag) -> float | None:
        """The lowest opacity any rule that might apply gives element, 1 when none does, or None when one can't be
        read."""
        resolved = self._resolve(element)
        winner = resolved.winners.get("opacity")
        candidates = ([winner[1]] if winner is not None else []) + list(resolved.alternatives.get("opacity", ()))
        lowest = 1.0
        for value in candidates:
            number = _opacity(value)
            if number is None:
                return None
            lowest = min(lowest, number)
        return lowest

    def _drawn_opacity(self, element: Tag) -> float | None:
        """The opacities of element and its ancestors, multiplied, at their lowest, or None when one can't be read."""
        climbed: list[tuple[Tag, float]] = []
        product: float | None = 1.0
        node: Tag | None = element
        while node is not None and node.name != "[document]":
            if id(node) in self._opacities:
                product = self._opacities[id(node)]
                break
            lowest = self._lowest_opacity(node)
            if lowest is None:
                product = None
                self._opacities[id(node)] = None
                break
            climbed.append((node, lowest))
            node = node.parent
        for each, lowest in reversed(climbed):
            if product is not None:
                product *= lowest
            self._opacities[id(each)] = product
        return product

    def _faded(self, element: Tag) -> bool:
        """True when element is drawn at an opacity under 0.25, or at one that can't be read."""
        opacity = self._drawn_opacity(element)
        return opacity is None or opacity < _FADED_BELOW

    def _colours_unjudged(self, element: Tag) -> bool:
        """True when element's text colour or what's behind it is set in a way the colour check can't read, when only
        one of them is declared and, against the browser's default for the other, they'd be too close to see, or when
        they would be if one of the backgrounds around the text weren't painted there."""
        colours: tuple[Colour, ...] = (_BLACK,)
        settled = self._inherited_colour(element)
        if settled is UNSETTLED:
            return True
        if isinstance(settled, _BrowsersOwn):
            colours = settled.colours
        elif isinstance(settled, tuple):
            text = parse_colour(settled[0])
            if text is None:
                return True
            colours = (text,)
        behind = self._behind_text(element)
        # Text on a picture or a gradient of several colours too: a browser judges it from its pixels.
        if behind.unjudged is not None:
            return True
        if any(contrast_ratio(colour, behind.colour) < MIN_CONTRAST for colour in colours):
            # With both declared, the colour check has judged this itself, but for text straight in the page's own body.
            return self.hiding(element) is None
        # A browser doesn't paint every background where the text in its element is: a table's isn't behind its caption.
        if behind.fallback is None or any(
            contrast_ratio(colour, fallback) < MIN_CONTRAST for colour in colours for fallback in behind.fallback
        ):
            return True
        opacity = self._drawn_opacity(element)
        # _faded finds text drawn at an opacity that can't be read.
        if opacity is None or not _FADED_BELOW <= opacity < 1:
            return False
        return any(
            contrast_ratio((red, green, blue, alpha * opacity), behind.colour) < _MIN_FADED_CONTRAST
            for red, green, blue, alpha in colours
        )


class _Unsettled:
    def __repr__(self) -> str:
        return "UNSETTLED"


UNSETTLED: Final[_Unsettled] = _Unsettled()


@dataclass(frozen=True)
class _BrowsersOwn:
    """The colours a browser could draw some text in when the page sets none, going by what only it knows."""

    colours: tuple[Colour, ...]


_ON_A_HIGHLIGHT: Final[_BrowsersOwn] = _BrowsersOwn((_BLACK,))
# Greyer in a control nobody can use.
_IN_A_CONTROL: Final[_BrowsersOwn] = _BrowsersOwn((_BLACK, (84.0, 84.0, 84.0, 1.0), (16.0, 16.0, 16.0, 0.3)))


def _link_colours(body: Tag | None) -> _BrowsersOwn | _Unsettled:
    """What a browser draws the links of the page with body in, or UNSETTLED when loupe can't read what it sets."""
    colours: list[Colour] = []
    for attribute, usual in _LINK_COLOURS.items():
        written = "" if body is None else _attribute(body, attribute)
        colour = parse_colour(_hinted_colour(written)) if written.strip() else usual
        if colour is None:
            return UNSETTLED
        colours.append(colour)
    return _BrowsersOwn(tuple(colours))


class _Unjudged(Enum):
    """Why the colour behind an element's text can't be told."""

    # A rule that might apply could set a background otherwise.
    UNSETTLED = "unsettled"
    # A picture, a gradient of several colours, or a background painted only in the letters or the borders.
    PICTURE = "picture"
    # A background colour loupe can't read.
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class _Behind:
    """What's behind an element's text: the blend of its backgrounds over white, whether a stylesheet set any of
    them, and whether any is set at all, or why it can't be told. Then what would be there instead were one of those
    backgrounds, or more, painted somewhere else, None when that can't be told."""

    colour: Colour
    from_stylesheet: bool
    layered: bool
    unjudged: _Unjudged | None
    fallback: tuple[Colour, ...] | None


_NOTHING_BEHIND: Final[_Behind] = _Behind(_WHITE, False, False, None, ())
# More colours than a page puts under one another, so that no page can make loupe keep a long list for each element.
_MAX_FALLBACKS: Final = 8


@dataclass
class _Resolved:
    winners: dict[str, tuple[_CascadeKey, str, bool]]
    # Each value that might apply instead, with the highest key a rule gives it. Every reader asks only whether some
    # value could beat the winner, or what the values are, so one key a value is enough: on a page whose match budget
    # runs out, every rule left might apply to every element, and keeping each one took 360 MB on one page.
    alternatives: dict[str, dict[str, _CascadeKey]]


def _add_alternative(resolved: _Resolved, name: str, key: _CascadeKey, value: str) -> None:
    values = resolved.alternatives.setdefault(name, {})
    current = values.get(value)
    if current is None or key > current:
        values[value] = key


# What HTML set with attributes before stylesheets, and browsers still apply, ahead of a page's first rule.
_HINT_KEY: Final[_CascadeKey] = (False, False, (0, 0, 0), 0, 0)
_HINTED_BACKGROUNDS: Final[frozenset[str]] = frozenset(
    {"body", "table", "colgroup", "col", "thead", "tbody", "tfoot", "tr", "td", "th", "marquee"}
)
_SIX_DIGITS: Final[re.Pattern[str]] = re.compile(r"#?([0-9a-f]{6})")


def _hinted_colour(value: str) -> str:
    """The CSS colour for a colour attribute's value. HTML reads anything at all as some colour, by rules of its own:
    one that isn't a name or six digits comes back as a value the colour check can't read, for a browser to judge."""
    value = value.strip().lower()
    digits = _SIX_DIGITS.fullmatch(value)
    if digits is not None:
        return f"#{digits.group(1)}"
    readable = value in _NAMED_COLOURS or re.fullmatch(r"#[0-9a-f]{3}", value) is not None
    return value if readable else f"attribute({value})"


def _presentational_hints(element: Tag) -> list[Declaration]:
    """The colours and picture element's own attributes set, such as a <font>'s color."""
    name = element.name.lower()
    hints: list[Declaration] = []
    colour = _attribute(element, "color" if name == "font" else "text") if name in ("font", "body") else ""
    if colour.strip():
        hints.append(Declaration("color", _hinted_colour(colour), False))
    if name in _HINTED_BACKGROUNDS:
        if _attribute(element, "bgcolor").strip():
            hints.append(Declaration("background-color", _hinted_colour(_attribute(element, "bgcolor")), False))
        if _attribute(element, "background").strip():
            hints.append(Declaration("background-image", "url()", False))
    return hints


def _add_style_attribute(resolved: _Resolved, style: str) -> None:
    for position, declaration in enumerate(parse_declarations(style)):
        key: _CascadeKey = (declaration.important, True, (0, 0, 0), 0, position)
        if _decides(declaration):
            _keep_highest(resolved.winners, declaration.name, key, declaration.value, False)
        else:
            _add_alternative(resolved, declaration.name, key, declaration.value)


def _decide(
    winners: Mapping[str, tuple[_CascadeKey, str, bool]], alternatives: Mapping[str, Mapping[str, _CascadeKey]]
) -> StyleHiding | None:
    values = {name: value for name, (_, value, _) in winners.items()}
    kept: list[str] = []
    families: set[str] = set()
    from_stylesheet = False
    for reason in hiding_reasons(values):
        if _could_be_undone(reason, values, winners, alternatives):
            continue
        kept.append(reason.description)
        families.add(reason.family)
        from_stylesheet = from_stylesheet or any(winners[name][2] for name in reason.properties if name in winners)
    if not kept:
        return None
    return StyleHiding(tuple(kept), from_stylesheet, frozenset(families))


def style_attribute_hiding_reasons(style: str) -> tuple[str, ...]:
    """The ways a style attribute hides its element on its own, with !important beating a later declaration."""
    own = _Resolved({}, {})
    _add_style_attribute(own, style)
    hiding = _decide(own.winners, own.alternatives)
    return () if hiding is None else hiding.reasons


def _keep_highest(
    winners: dict[str, tuple[_CascadeKey, str, bool]], name: str, key: _CascadeKey, value: str, from_stylesheet: bool
) -> None:
    current = winners.get(name)
    if current is None or key > current[0]:
        winners[name] = (key, value, from_stylesheet)


def _could_be_undone(
    reason: HidingReason,
    values: Mapping[str, str],
    winners: Mapping[str, tuple[_CascadeKey, str, bool]],
    alternatives: Mapping[str, Mapping[str, _CascadeKey]],
) -> bool:
    """True when a rule that might apply could win one of the reason's properties and undo it."""
    for name in reason.properties:
        current = winners.get(name)
        for value, key in alternatives.get(name, {}).items():
            if current is not None and key <= current[0]:
                continue
            changed = {**values, name: value}
            if not any(other.family == reason.family for other in hiding_reasons(changed)):
                return True
    return False


# A page's stylesheets


# Elements attachShadow() accepts, besides custom elements, and so the ones a declared shadow root can attach to.
_SHADOW_HOST_TAGS: Final[frozenset[str]] = frozenset(
    {
        "article",
        "aside",
        "blockquote",
        "body",
        "div",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "main",
        "nav",
        "p",
        "section",
        "span",
    }
)
# The characters of a custom element's name: a lowercase letter, then any but white space, capitals, / and >. Its
# hyphen is looked for apart. A pattern that matched the hyphen too tried each one in turn, and on a name it went on to
# reject, such as one ending in a no-break space, which the parser leaves in a name, read the rest again for each: a
# 40 kB name held a scan 4 seconds, and a 10 MB page would hold it for days.
_CUSTOM_ELEMENT_CHARACTERS: Final[re.Pattern[str]] = re.compile(r"[a-z][^\sA-Z/>]*")
_RESERVED_ELEMENT_NAMES: Final[frozenset[str]] = frozenset(
    {
        "annotation-xml",
        "color-profile",
        "font-face",
        "font-face-src",
        "font-face-uri",
        "font-face-format",
        "font-face-name",
        "missing-glyph",
    }
)


def _can_host_shadow_root(element: Tag) -> bool:
    name = element.name
    if name in _SHADOW_HOST_TAGS:
        return True
    return (
        _CUSTOM_ELEMENT_CHARACTERS.fullmatch(name) is not None and "-" in name and name not in _RESERVED_ELEMENT_NAMES
    )


def declares_shadow_root(element: Tag) -> bool:
    return element.name == "template" and _attribute(element, "shadowrootmode").strip().lower() in ("open", "closed")


class ShadowTree:
    """A shadow root declared in the HTML: its template, and its own rules, matched in a copy of it on its own."""

    def __init__(self, template: Tag) -> None:
        self.template = template
        self.rules = _RuleList()
        self.cascade = StyleCascade(())
        # id of each element in the shadow root to its copy in a tree of the shadow root's own.
        self.copies: dict[int, Tag] = {}

    def __repr__(self) -> str:
        return f"ShadowTree(rules={len(self.rules.rules)}, elements={len(self.copies)})"

    def hiding(self, element: Tag) -> StyleHiding | None:
        copied = self.copies.get(id(element))
        return None if copied is None else self.cascade.hiding(copied)

    def drawn(self, element: Tag) -> Drawn:
        copied = self.copies.get(id(element))
        return Drawn.ALL if copied is None else self.cascade.drawn(copied)

    def undoes(self, element: Tag, family: str) -> bool:
        copied = self.copies.get(id(element))
        return copied is not None and self.cascade.undoes(copied, family)

    def concerns(self, element: Tag, *, has_text: bool, skip: frozenset[Signal]) -> set[Signal]:
        copied = self.copies.get(id(element))
        return set() if copied is None else self.cascade.concerns(copied, has_text=has_text, skip=skip)


class _Inert:
    """The content of an ordinary <template>, which a browser never shows or styles."""

    def __repr__(self) -> str:
        return "INERT"


INERT: Final[_Inert] = _Inert()
Scope = ShadowTree | _Inert


def _scopes(soup: BeautifulSoup) -> tuple[dict[int, Scope], list[ShadowTree]]:
    """The scope of every element inside a template, and each shadow root declared in the HTML, in one walk.

    A browser turns a <template shadowrootmode> into its parent's shadow root
    as it reads the page when the parent can have one and doesn't yet: any
    later one, any other template, and everything inside an ordinary template,
    is content that never shows.
    """
    scopes: dict[int, Scope] = {}
    trees: list[ShadowTree] = []
    hosts: set[int] = set()
    pending: list[tuple[Tag, Scope | None]] = [(soup, None)]
    while pending:
        node, scope = pending.pop()
        children: list[tuple[Tag, Scope | None]] = []
        for child in node.contents:
            if not isinstance(child, Tag):
                continue
            inner = scope
            if child.name == "template":
                if (
                    scope is not INERT
                    and declares_shadow_root(child)
                    and id(node) not in hosts
                    and _can_host_shadow_root(node)
                ):
                    hosts.add(id(node))
                    tree = ShadowTree(child)
                    trees.append(tree)
                    inner = tree
                else:
                    inner = INERT
            if scope is not None:
                scopes[id(child)] = scope
            children.append((child, inner))
        pending.extend(reversed(children))
    return scopes, trees


def _copy_on_its_own(tree: ShadowTree) -> None:
    """Map each element of tree to a copy of it in a document holding only the shadow root's content.

    Elements of a shadow root inside it are mapped too, but they're judged with their own tree's copies.
    """
    fragment = BeautifulSoup("", "html.parser")
    for child in list(tree.template.contents):
        fragment.append(copy.copy(child))
    originals = [node for node in tree.template.descendants if isinstance(node, Tag)]
    copies = [node for node in fragment.descendants if isinstance(node, Tag)]
    if len(originals) != len(copies):
        return
    tree.copies = {id(original): copied for original, copied in zip(originals, copies)}


@dataclass(frozen=True)
class PageStyles:
    cascade: StyleCascade
    check: StylesheetCheck
    # The scope of each element inside a template: a shadow root declared in the HTML, or INERT. Every other
    # element is the page's own.
    scopes: Mapping[int, Scope] = field(default_factory=dict)
    # The templates a browser makes shadow roots of.
    shadow_templates: frozenset[int] = frozenset()
    # Shared by every cascade above, so the page's own rules and its shadow roots' draw on one budget.
    budget: MatchBudget = field(default_factory=MatchBudget)
    # The page's own rules styling a ::before or ::after box. A shadow root's aren't read for these.
    pseudo_rules: tuple[PseudoRule, ...] = ()
    # Whether any rule on the page draws a pseudo-element in a way that could hide text: see _RuleList.
    draws_past_judging: bool = False
    # The selector of each rule read, the page's own and its shadow roots'.
    selectors: frozenset[str] = frozenset()
    # What any rule or style attribute on the page sets, for the checks that take in the whole page.
    page_wide: frozenset[PageWide] = frozenset()

    def hiding(self, element: Tag) -> StyleHiding | None:
        """How element's styles hide it, from the rules of the tree it's in, or None. Content that never shows isn't
        judged."""
        scope = self.scopes.get(id(element))
        if scope is None:
            return self.cascade.hiding(element)
        if isinstance(scope, ShadowTree):
            return scope.hiding(element)
        return None

    def drawn(self, element: Tag) -> Drawn:
        """What a browser may draw of element, from the rules of the tree it's in. See StyleCascade.drawn."""
        if self.is_shadow_root(element):
            return Drawn.CONTENTS
        scope = self.scopes.get(id(element))
        if scope is None:
            return self.cascade.drawn(element)
        if isinstance(scope, ShadowTree):
            return scope.drawn(element)
        return Drawn.NOTHING

    def undoes(self, element: Tag, family: str) -> bool:
        """True when element's text could be seen inside an element that hides its own in a way of family, from the
        rules of the tree it's in."""
        scope = self.scopes.get(id(element))
        if scope is None:
            return self.cascade.undoes(element, family)
        return isinstance(scope, ShadowTree) and scope.undoes(element, family)

    def concerns(self, element: Tag, *, has_text: bool, skip: frozenset[Signal] = frozenset()) -> set[Signal]:
        """What about element's styles only a browser can judge, from the rules of the tree it's in. See
        StyleCascade.concerns."""
        scope = self.scopes.get(id(element))
        if scope is None:
            return self.cascade.concerns(element, has_text=has_text, skip=skip)
        if isinstance(scope, ShadowTree):
            return scope.concerns(element, has_text=has_text, skip=skip)
        return set()

    def in_shadow_root(self, element: Tag) -> bool:
        return isinstance(self.scopes.get(id(element)), ShadowTree)

    def never_shown(self, element: Tag) -> bool:
        """True inside an ordinary <template>, whose content a browser never shows."""
        return self.scopes.get(id(element)) is INERT

    def is_shadow_root(self, template: Tag) -> bool:
        """True for a <template> that a browser makes its parent's shadow root."""
        return id(template) in self.shadow_templates


def _inside(element: Tag, names: frozenset[str]) -> bool:
    return any(parent.name in names for parent in element.parents if isinstance(parent, Tag))


def _attribute(element: Tag, name: str) -> str:
    value = element.get(name)
    if isinstance(value, list):
        return " ".join(value)
    return value if isinstance(value, str) else ""


def _is_css_type(element: Tag) -> bool:
    kind = _attribute(element, "type").strip().lower()
    return not kind or kind == "text/css"


def _join(base: str, href: str) -> str | None:
    """href resolved against base, or None when the page wrote a URL that can't be read, such as one with an unclosed
    bracket, which a browser can't fetch either."""
    try:
        return urljoin(base, href)
    except ValueError:
        return None


def _base_url(soup: BeautifulSoup, page_url: str) -> str:
    base = soup.find("base", href=True)
    if isinstance(base, Tag):
        try:
            return urljoin(page_url, _attribute(base, "href").strip())
        except ValueError:
            return page_url
    return page_url


def _same_host(url: str, page_url: str) -> bool:
    try:
        sheet, page = urlsplit(url), urlsplit(page_url)
    except ValueError:
        return False
    if sheet.scheme not in ("http", "https") or not sheet.hostname or sheet.hostname != page.hostname:
        return False
    # A browser won't load an http stylesheet into an https page.
    return not (page.scheme == "https" and sheet.scheme != "https")


# A browser running scripts never reads what's in a <noscript>. Templates are left out by scope instead.
_NO_STYLES_INSIDE: Final[frozenset[str]] = frozenset({"noscript"})


def read_page_styles(
    soup: BeautifulSoup,
    page_url: str | None,
    source: StylesheetSource | None,
    check_time: Callable[[], None] = _no_time_limit,
    *,
    quirks: bool = False,
) -> PageStyles:
    """Every rule bearing on hiding from soup's <style> blocks and the same-host stylesheets source can fetch.

    page_url is the address the HTML came from, after any redirects. Without
    it or a source, linked stylesheets are counted but not read. Each shadow
    root declared in the HTML gets the rules of the styles inside it, and the
    page the rest. check_time is called before each selector is read, and
    what it raises stops the reading. quirks says the page has no doctype, or
    an old one.
    """
    scopes, trees = _scopes(soup)
    reader = _StyleReader(page_url, source, _base_url(soup, page_url) if page_url is not None else None)
    page_rules = _RuleList(check_time=check_time)
    for tree in trees:
        tree.rules.check_time = check_time
    reader.read(
        (element for element in soup.find_all(["style", "link"]) if id(element) not in scopes),
        page_rules,
    )
    for tree in trees:
        reader.read(
            (element for element in tree.template.find_all(["style", "link"]) if scopes.get(id(element)) is tree),
            tree.rules,
        )
    rule_lists = [page_rules, *(tree.rules for tree in trees)]
    wide = _page_wide_in_attributes(soup).union(*(rules.page_wide for rules in rule_lists))
    custom = CustomProperties.from_declarations(
        (declaration for rules in rule_lists for declaration in rules.custom), _custom_properties_in_attributes(soup)
    )
    budget = MatchBudget()
    # A shadow root's elements can run the page's animations as well as its own.
    keyframes = frozenset(name for rules in rule_lists for name in rules.keyframes)
    body = soup.body or soup.html
    for tree in trees:
        _copy_on_its_own(tree)
        tree.cascade = StyleCascade(tree.rules.rules, custom, budget, keyframes, wide, body, quirks=quirks)
    check = StylesheetCheck(
        style_blocks=reader.style_blocks,
        linked_read=reader.linked_read,
        linked_not_read=reader.linked_not_read + sum(rules.imports for rules in rule_lists),
        uncertain_rules=sum(rules.uncertain for rules in rule_lists),
        shadow_roots=len(trees),
    )
    return PageStyles(
        StyleCascade(page_rules.rules, custom, budget, keyframes, wide, body, quirks=quirks),
        check,
        scopes,
        frozenset(id(tree.template) for tree in trees),
        budget,
        tuple(page_rules.pseudo_rules),
        any(rules.draws_past_judging for rules in rule_lists),
        frozenset(rule.selector for rules in rule_lists for rule in rules.rules),
        wide,
    )


def _page_wide_in_attributes(soup: BeautifulSoup) -> frozenset[PageWide]:
    """What the page's style attributes set, for the checks that take in the whole page."""
    found: set[PageWide] = set()
    read: set[str] = set()
    for element in soup.find_all(style=True):
        style = _attribute(element, "style")
        if style in read:
            continue
        read.add(style)
        found |= page_wide(style)
        if found >= _SET_BY_DECLARATIONS:
            break
    return frozenset(found)


def _custom_properties_in_attributes(soup: BeautifulSoup) -> list[str]:
    """The name of every custom property a style attribute sets, once for each time it's set."""
    names: list[str] = []
    for element in soup.find_all(style=True):
        style = element.get("style")
        if isinstance(style, str) and "--" in style:
            names.extend(
                declaration.name for declaration in parse_declarations(style) if declaration.name.startswith("--")
            )
    return names


class _StyleReader:
    """Reads <style> and <link> elements into rule lists, counting what it read and sharing one fetch of each URL."""

    def __init__(self, page_url: str | None, source: StylesheetSource | None, base: str | None) -> None:
        self._page_url = page_url
        self._source = source
        self._base = base
        self._fetched: dict[str, str | None] = {}
        self.style_blocks = 0
        self.linked_read = 0
        self.linked_not_read = 0

    def __repr__(self) -> str:
        return f"_StyleReader(style_blocks={self.style_blocks}, linked_read={self.linked_read})"

    def read(self, elements: Iterable[Tag], rules: _RuleList) -> None:
        for element in elements:
            if not isinstance(element, Tag) or _inside(element, _NO_STYLES_INSIDE) or not _is_css_type(element):
                continue
            applies = media_applies(_attribute(element, "media"))
            if element.name == "style":
                self.style_blocks += 1
                if applies is not False:
                    parse_stylesheet(element.get_text(), rules, certain=applies is True)
                continue
            relations = _attribute(element, "rel").lower().split()
            href = _attribute(element, "href").strip()
            if "stylesheet" not in relations or "alternate" in relations or element.has_attr("disabled") or not href:
                continue
            if applies is False:
                continue
            url = _join(self._base, href) if self._base is not None else None
            text = _fetch_once(
                self._fetched, url, self._page_url, self._source, len(self._fetched) >= MAX_LINKED_STYLESHEETS
            )
            if text is None:
                self.linked_not_read += 1
                continue
            self.linked_read += 1
            parse_stylesheet(text, rules, certain=applies is True)


def _fetch_once(
    fetched: dict[str, str | None],
    url: str | None,
    page_url: str | None,
    source: StylesheetSource | None,
    over_limit: bool,
) -> str | None:
    if url is None or page_url is None or source is None or not _same_host(url, page_url):
        return None
    if url in fetched:
        return fetched[url]
    if over_limit:
        return None
    try:
        text: str | None = source.fetch_stylesheet(url)
    except PageFetchError:
        text = None
    fetched[url] = text
    return text
