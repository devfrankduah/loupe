"""Whether a selector matches an element, answered quickly for the plain selectors most stylesheets are made of.

soupsieve can match any selector, and sets up afresh for each element it's asked about, climbing to the root of the page
each time. Most selectors are only tags, classes and ids, joined by spaces and ">", and those are settled here in one
climb, or in none when a name they ask for is on nothing the element is in. Of any other selector those same parts still
have to hold, so an element without them is ruled out here and only the rest are left to soupsieve.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from bs4 import Tag

# A backslash before anything but a hex digit or a line break stands for that character itself, as in ".md\:flex".
_ESCAPED: Final[str] = r"\\[^0-9a-fA-F\r\n\f]"
_NAME: Final[str] = rf"-?(?:[A-Za-z_]|[^\x00-\x7f]|-|{_ESCAPED})(?:[\w-]|[^\x00-\x7f]|{_ESCAPED})*"
_WHITESPACE: Final[str] = r"[ \t\r\n\f]"
_QUOTED: Final[str] = r""""[^"\\]*"|'[^'\\]*'"""
_TAG: Final[re.Pattern[str]] = re.compile(r"\*|[A-Za-z][A-Za-z0-9-]*")
_CLASS_OR_ID: Final[re.Pattern[str]] = re.compile(rf"[.#]{_NAME}", re.ASCII)
_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\\(.)", re.DOTALL)
# A pseudo-class, with one level of parentheses inside its own, or an attribute.
_OTHER: Final[re.Pattern[str]] = re.compile(
    rf""":[A-Za-z-]+(?:\((?:[^()"'\\]|{_ESCAPED}|{_QUOTED}|\((?:[^()"'\\]|{_ESCAPED})*\))*\))?"""
    rf"""|\[(?:[^\[\]"'\\]|{_QUOTED})*\]"""
)
_COMBINATOR: Final[re.Pattern[str]] = re.compile(rf"{_WHITESPACE}*([>+~]){_WHITESPACE}*|{_WHITESPACE}+")
_WORDS: Final[re.Pattern[str]] = re.compile(r"[^ \t\r\n\f]+")

# The names something goes by or asks for: a tag as it is, a class after a ".", an id after a "#".
_NameSet = frozenset[str]
# How many bits a mask of names has. A page's elements are often in ones with a hundred classes between them.
_MASK_BITS: Final[int] = 1024


def _mask(names: Iterable[str]) -> int:
    """names as bits, one for each and some shared, so a mask that lacks a bit of another's lacks a name of it."""
    mask = 0
    for name in names:
        mask |= 1 << (hash(name) % _MASK_BITS)
    return mask


def _parent(element: Tag) -> Tag | None:
    """The element element is in, or None at the top: Beautiful Soup's parent there is the page, which no selector
    matches."""
    parent = element.parent
    return None if parent is None or parent.name == "[document]" else parent


def _names_of(element: Tag) -> _NameSet:
    """element's tag, classes and id, as soupsieve reads them."""
    given, identifier = element.get("class"), element.get("id")
    classes = _WORDS.findall(given) if isinstance(given, str) else given or ()
    names = {element.name.lower(), *(f".{name}" for name in classes)}
    if isinstance(identifier, str):
        names.add(f"#{identifier}")
    return frozenset(names)


class ElementNames:
    """The names of a page's elements, each read once, with a mask of the names of everything they're in."""

    def __init__(self) -> None:
        self._read: dict[int, tuple[_NameSet, int]] = {}
        # One of each answer, which most of a page's elements share with others, so a big page keeps few of them.
        self._kept: dict[tuple[_NameSet, int], tuple[_NameSet, int]] = {}

    def of(self, element: Tag) -> tuple[_NameSet, int]:
        """element's names, and the mask of its ancestors'."""
        return self._read.get(id(element)) or self._read_down_to(element)

    def _read_down_to(self, element: Tag) -> tuple[_NameSet, int]:
        unread = [element]
        while (parent := _parent(unread[-1])) is not None and id(parent) not in self._read:
            unread.append(parent)
        found: tuple[_NameSet, int] = (frozenset(), 0) if parent is None else self._read[id(parent)]
        for node in reversed(unread):
            names, above = found
            found = _names_of(node), above | _mask(names)
            found = self._read[id(node)] = self._kept.setdefault(found, found)
        return found


@dataclass(frozen=True)
class QuickSelector:
    # The names each part asks for, from the element itself outwards, in runs: those of one run are asked of an
    # element, its parent, its parent's parent and so on, and each run is anywhere above the one before.
    runs: tuple[tuple[_NameSet, ...], ...]
    # Whether an element that has every part is certainly matched. Otherwise the selector asks for more than names.
    settles: bool
    # The mask of the names asked for above the element itself.
    above: int

    def may_match(self, element: Tag, names: ElementNames) -> bool:
        """Whether element has everything this selector's names ask for."""
        own, above = names.of(element)
        if not self.runs[0][0] <= own or above & self.above != self.above:
            return False
        top = self._climbed(self.runs[0], element, names)
        for run in self.runs[1:]:
            if top is None:
                return False
            # The nearest place a run fits leaves the most room above it for the rest, so no other needs trying.
            start = _parent(top)
            top = None
            while start is not None and top is None:
                top = self._climbed(run, start, names)
                start = _parent(start)
        return top is not None

    def _climbed(self, run: tuple[_NameSet, ...], element: Tag, names: ElementNames) -> Tag | None:
        """The outermost element of run's when its first is element, or None when run doesn't fit there."""
        node: Tag | None = element
        outermost = element
        for wanted in run:
            if node is None or not wanted <= names.of(node)[0]:
                return None
            outermost, node = node, _parent(node)
        return outermost


def _part_at(selector: str, start: int) -> tuple[_NameSet, int, bool] | None:
    """The names selector's part at start asks for, where it ends, and whether it asks for nothing else. None when it
    can't be read."""
    tag = _TAG.match(selector, start)
    end = start if tag is None else tag.end()
    only_names = True
    names = set() if tag is None or tag.group() == "*" else {tag.group().lower()}
    while True:
        if name := _CLASS_OR_ID.match(selector, end):
            names.add(_ESCAPE.sub(r"\1", name.group()))
            end = name.end()
        elif other := _OTHER.match(selector, end):
            only_names = False
            end = other.end()
        else:
            break
    return None if end == start else (frozenset(names), end, only_names)


def read_quick_selector(selector: str) -> QuickSelector | None:
    """selector, read for quick matching, or None when some of it is more than this reads, such as a hex escape."""
    selector = selector.strip(" \t\r\n\f")
    parts: list[_NameSet] = []
    combinators: list[str] = []
    settles = True
    position = 0
    while True:
        read = _part_at(selector, position)
        if read is None:
            return None
        names, position, only_names = read
        parts.append(names)
        settles = settles and only_names
        if position == len(selector):
            break
        combinator = _COMBINATOR.match(selector, position)
        if combinator is None:
            return None
        combinators.append(combinator.group(1) or " ")
        position = combinator.end()
    runs = [[parts.pop()]]
    above = 0
    for combinator_before, names in zip(reversed(combinators), reversed(parts), strict=True):
        if combinator_before in "+~":
            # A sibling's names aren't asked for here, but what it's in is what the element is in.
            settles = False
            continue
        if combinator_before == " ":
            runs.append([])
        runs[-1].append(names)
        above |= _mask(names)
    return QuickSelector(tuple(tuple(run) for run in runs), settles, above)
