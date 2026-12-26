"""Mark a page's hidden text in the tree its markdown is made from, so strip can take it out by place.

Looking for a hidden text's words in finished markdown misses every text whose words the page or the converter breaks
up there: with a tag or a comment inside a word, a picture or a list number between two, or a "](" that makes the rest
read as a link's address. So where loupe makes the markdown itself, each piece of hidden text is put between two
characters no page holds before the page is converted, and strip cuts what's between them.
"""

from __future__ import annotations

import bisect
import functools
import itertools
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Final

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from loupe_scan.phrases import find_phrases_in_letters
from loupe_scan.survival import MIN_COMPARABLE_CHARACTERS, WordsLeft, normalize_words

# Unicode noncharacters, set aside for a program's own use and never for text a page sends. A page that holds one
# anyway loses it. A hidden piece is _OPEN, its group's number, a mark for whether it's worded like an instruction,
# its text, then _CLOSE.
_OPEN: Final[str] = "\ufdd0"
_ORDER: Final[str] = "\ufdd1"
_OTHER: Final[str] = "\ufdd2"
_CLOSE: Final[str] = "\ufdd3"
_RESERVED: Final[re.Pattern[str]] = re.compile("[\ufdd0-\ufdd3]")
_PIECE: Final[re.Pattern[str]] = re.compile(f"{_OPEN}([0-9]+)([{_ORDER}{_OTHER}])([^{_OPEN}{_CLOSE}]*){_CLOSE}")
# Past this many letters read to place text the browser spells differently from the served HTML, what's left counts as
# hidden. shortcut: each run of such text is looked for in the whole page's; no page swept has come near it.
_MAX_LETTERS_READ: Final[int] = 500_000_000


def letters_of(text: str) -> str:
    """text's words, lowercased, with nothing between them."""
    return "".join(normalize_words(text).split())


class Seen(Enum):
    """What a browser made of one of a page's texts."""

    SHOWN = "shown"
    HIDDEN = "hidden"
    # Text loupe's script doesn't judge, such as a select's options.
    NOT_JUDGED = "not judged"


@dataclass(frozen=True)
class DrawnText:
    """One text node of the page as the browser ended up with it."""

    text: str
    seen: Seen
    # Where in text a reader sees nothing though the rest shows, as the start and end of each stretch, in order.
    cut: tuple[tuple[int, int], ...] = ()

    def in_sight(self) -> list[str]:
        """The parts of text that aren't in cut."""
        ends = [0, *itertools.chain.from_iterable(self.cut), len(self.text)]
        return [self.text[start:end] for start, end in zip(ends[::2], ends[1::2], strict=True)]

    def cut_in(self, text: str) -> list[tuple[int, int]]:
        """Where cut is in text, the same words as the page's HTML has them: all of it where they're spelled in
        another way than with other white space between them."""
        if not self.cut or text == self.text:
            return list(self.cut)
        here, there = (
            [index for index, character in enumerate(each) if not character.isspace()] for each in (self.text, text)
        )
        if [self.text[index] for index in here] != [text[index] for index in there]:
            return [(0, len(text))]
        moved = []
        for start, end in self.cut:
            first, last = bisect.bisect_left(here, start), bisect.bisect_left(here, end)
            if first < last:
                moved.append((there[first], there[last - 1] + 1))
        return moved


def _merged(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """spans in order, with those that meet as one."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


@dataclass
class Place:
    """One piece of a page's text that markdown made from its HTML can hold: a text node, or an attribute."""

    holder: Tag | NavigableString
    # The attribute of holder the text is in, or None for a text node.
    attribute: str | None
    text: str
    # Whether a reader sees it, as far as the markup tells.
    shown: bool
    # Whether it's in an element a browser never draws the text of, such as noscript, whatever its styles.
    never_drawn: bool = False
    letters: str = field(init=False)

    def __post_init__(self) -> None:
        self.letters = letters_of(self.text)

    @property
    def is_drawn_apart(self) -> bool:
        """Whether it's in a drop-down or the page's title, whose text a browser shows but no check of it judges."""
        return self.attribute is None and self.holder.find_parent(("select", "title")) is not None

    @property
    def is_picture_label(self) -> bool:
        return self.attribute is not None and isinstance(self.holder, Tag) and self.holder.name == "img"


@dataclass(frozen=True)
class PageTree:
    """A parsed page and every piece of its text, in document order."""

    soup: BeautifulSoup = field(repr=False)
    places: list[Place] = field(repr=False)

    def hidden_by_markup(self) -> list[bool]:
        return [not place.shown for place in self.places]

    def hidden_in_browser(self, drawn: Sequence[DrawnText], *, read_to_the_end: bool) -> list[bool]:
        """Whether each place's text is hidden, as the browser drew the page. A place a script took only a part of the
        text out of, or a reader sees only a part of, is cut in two or three, so that part is a place of its own.

        The served HTML's texts are matched to drawn, the browser's, by their letters. Where both have as many copies
        of a text, the first goes with the first, and so on. Text that isn't in drawn is text a script took out or
        changed, or cut into nodes of other lengths: a run of it counts as shown where its letters are among those a
        reader sees, and as hidden where its words aren't, or are there but not in sight. Shorter runs than strip can
        compare are left as the markup has them, and so is a sentence a script changed a few words of. read_to_the_end
        is whether the browser read all of the HTML; where it didn't, what it never drew is as the markup has it."""
        copies: dict[str, list[DrawnText]] = {}
        unjudged: set[str] = set()
        for text in drawn:
            if text.seen is Seen.NOT_JUDGED:
                unjudged.add(letters_of(text.text))
            else:
                copies.setdefault(letters_of(text.text), []).append(text)
        served: dict[str, list[int]] = {}
        hidden: list[bool | None] = [None] * len(self.places)
        parts: dict[int, list[tuple[int, int]]] = {}
        for index, place in enumerate(self.places):
            if place.attribute is not None:
                hidden[index] = True
            elif place.never_drawn:
                # A template a script copied onto the page shows through the copy.
                hidden[index] = not any(text.seen is Seen.SHOWN for text in copies.get(place.letters, ()))
                if not hidden[index]:
                    parts[index] = self._cut_in(index, copies[place.letters])
            elif not place.letters or (
                place.letters in unjudged and place.letters not in copies and place.is_drawn_apart
            ):
                hidden[index] = not place.shown
            else:
                served.setdefault(place.letters, []).append(index)
        for letters, indexes in served.items():
            for index, seen in self._matched(indexes, copies.get(letters, [])):
                hidden[index] = not seen
                if seen:
                    parts[index] = self._cut_in(index, seen)
        if read_to_the_end:
            parts |= self._judge_unmatched(hidden, drawn)
        hidden = self._cut(hidden, {index: spans for index, spans in parts.items() if spans})
        return [not self.places[index].shown if value is None else value for index, value in enumerate(hidden)]

    def _matched(
        self, indexes: Sequence[int], copies: Sequence[DrawnText]
    ) -> Iterator[tuple[int, Sequence[DrawnText]]]:
        """The places at indexes, all with the same letters, each with the copies of it the browser shows that it may
        be, or none when it's hidden."""
        if not copies:
            return
        if len(copies) == len(indexes):
            for index, text in zip(indexes, copies, strict=True):
                yield index, [text] if text.seen is Seen.SHOWN else []
            return
        shown = [text for text in copies if text.seen is Seen.SHOWN]
        count = min(len(shown), len(indexes))
        guessed = [index for index in indexes if self.places[index].shown]
        kept = set(guessed if len(guessed) == count else indexes[:count])
        for index in indexes:
            yield index, shown if index in kept else []

    def _cut_in(self, index: int, copies: Iterable[DrawnText]) -> list[tuple[int, int]]:
        """Where the place at index has text out of sight in any of copies, as which of them it is can't be told."""
        return _merged(span for text in copies for span in text.cut_in(self.places[index].text))

    def _judge_unmatched(
        self, hidden: list[bool | None], drawn: Sequence[DrawnText]
    ) -> dict[int, list[tuple[int, int]]]:
        """Settle in hidden each place nothing drawn was matched to that can be, and return where in the others text
        is hidden."""
        everything = "".join(letters_of(text.text) for text in drawn)
        budget = _MAX_LETTERS_READ

        @functools.cache
        def in_sight(apart: bool) -> tuple[str, WordsLeft]:
            """What a reader sees, as letters and as words: with apart, for a place whose text no check judges, the
            text no check judged too."""
            seen = (Seen.SHOWN, Seen.NOT_JUDGED) if apart else (Seen.SHOWN,)
            shown = [text.in_sight() if text.seen in seen else ["", ""] for text in drawn]
            letters = "".join("\0".join(map(letters_of, parts)) for parts in shown)
            return letters, WordsLeft(" ".join(itertools.chain.from_iterable(shown)))

        def sight_for(places: Sequence[int]) -> tuple[str, WordsLeft]:
            return in_sight(all(self.places[index].is_drawn_apart for index in places))

        def judged(places: Sequence[int]) -> bool | None:
            """Whether the text at places, read together, is hidden, or None when only some of it may be."""
            nonlocal budget
            words = normalize_words(" ".join(self.places[index].text for index in places))
            if len(words) < MIN_COMPARABLE_CHARACTERS:
                return None
            budget -= 2 * len(everything)
            letters = words.replace(" ", "")
            seen, left = sight_for(places)
            if budget >= 0 and letters in seen:
                return False
            return True if budget < 0 or letters in everything or left.gone(words.split()) else None

        parts: dict[int, list[tuple[int, int]]] = {}
        for run in self._runs_unmatched(hidden):
            groups = list(self._comparable_groups(run))
            verdicts = [judged(group) for group in groups]
            for position, (group, verdict) in enumerate(zip(groups, verdicts, strict=True)):
                texts = [self.places[index].text for index in group]
                if verdict is None and len(normalize_words(" ".join(texts))) < MIN_COMPARABLE_CHARACTERS:
                    # The end of a text that's gone, such as an order's last word in an element of its own.
                    if (
                        any(verdicts[max(position - 1, 0) : position + 2])
                        and letters_of(" ".join(texts)) not in sight_for(group)[0]
                    ):
                        verdict = True
                elif verdict is None:
                    lost = sight_for(group)[1].lost(" ".join(texts))
                    if len(group) == 1 and lost:
                        parts[group[0]] = lost
                    start = 0
                    for index, text in zip(group, texts, strict=True):
                        if len(group) > 1 and any(first < start + len(text) and start < last for first, last in lost):
                            hidden[index] = True
                        start += len(text) + 1
                    continue
                for index in group:
                    hidden[index] = verdict
        return parts

    def _comparable_groups(self, run: Sequence[int]) -> Iterator[list[int]]:
        """run a place at a time, with those too short to compare on their own joined to the ones beside them."""
        for alone, group in itertools.groupby(
            run, lambda index: len(normalize_words(self.places[index].text)) >= MIN_COMPARABLE_CHARACTERS
        ):
            if alone:
                yield from ([index] for index in group)
            else:
                yield list(group)

    def _cut(self, hidden: list[bool | None], parts: dict[int, list[tuple[int, int]]]) -> list[bool | None]:
        """Cut each place in parts at the ends of its hidden stretches, and return hidden for the places there are
        then."""
        places: list[Place] = []
        verdicts: list[bool | None] = []
        for index, (place, verdict) in enumerate(zip(self.places, hidden, strict=True)):
            if index not in parts:
                places.append(place)
                verdicts.append(verdict)
                continue
            ends = sorted({0, len(place.text), *(end for span in parts[index] for end in span)})
            pieces = [NavigableString(place.text[start:end]) for start, end in itertools.pairwise(ends)]
            place.holder.replace_with(*pieces)
            starts = {start for start, _ in parts[index]}
            for start, piece in zip(ends, pieces):
                places.append(Place(piece, None, str(piece), place.shown))
                verdicts.append(True if start in starts else verdict)
        self.places[:] = places
        return verdicts

    def _runs_unmatched(self, hidden: Sequence[bool | None]) -> Iterator[list[int]]:
        """The places nothing drawn was matched to, with no text a reader sees between them, a run at a time. A picture
        or a star between two words of a sentence leaves it one run, as each word alone is too short to judge."""
        run: list[int] = []
        for index, value in enumerate(hidden):
            if value is None:
                run.append(index)
            elif value is False and self.places[index].letters and run:
                yield run
                run = []
        if run:
            yield run

    def mark(self, hidden: Sequence[bool], findings: Iterable[tuple[str, bool]]) -> bool:
        """Mark in the tree every place hidden says is hidden, and return whether there was any.

        findings are the texts of the page's hidden-text findings, each with whether it's worded like an instruction.
        Places next to each other that spell one finding are one group, and so is what's left between two shown texts.
        A picture's label too short to compare, such as an icon's one word, stays as it is, since it says what the
        picture is, unless the hidden places it's among come to that length, as an order cut into labels would."""
        is_order: dict[str, bool] = {}
        for text, order in findings:
            letters = letters_of(text)
            is_order[letters] = is_order.get(letters, False) or order
        number = 0
        for place in self.places:
            _clean(place)
        for run in self._runs(hidden):
            length = len(normalize_words(" ".join(self.places[index].text for index in run)))
            if length < MIN_COMPARABLE_CHARACTERS:
                run = [index for index in run if not self.places[index].is_picture_label]
            groups = self._groups(run, is_order)
            orders = [is_order.get(letters, False) or bool(find_phrases_in_letters(letters)) for letters, _ in groups]
            rest = "".join(letters for (letters, _), order in zip(groups, orders, strict=True) if not order)
            spelled = bool(find_phrases_in_letters(rest))
            for (_, indexes), order in zip(groups, orders, strict=True):
                number += 1
                for index in indexes:
                    _mark(self.places[index], number, order or spelled)
        return number > 0

    def _runs(self, hidden: Sequence[bool]) -> Iterator[list[int]]:
        """The hidden places with no text a reader sees between them, a run at a time."""
        run: list[int] = []
        for index, place in enumerate(self.places):
            if hidden[index]:
                run.append(index)
            elif place.letters and run:
                yield run
                run = []
        if run:
            yield run

    def _groups(self, run: Sequence[int], findings: dict[str, bool]) -> list[tuple[str, list[int]]]:
        """run cut after each stretch of it that spells a finding, each part with its letters."""
        groups: list[tuple[str, list[int]]] = []
        letters, indexes = "", []
        for index in run:
            letters += self.places[index].letters
            indexes.append(index)
            if letters in findings:
                groups.append((letters, indexes))
                letters, indexes = "", []
        if indexes:
            groups.append((letters, indexes))
        return groups


def _clean(place: Place) -> None:
    """Take the marks' own characters out of a place, so a page can't write a mark."""
    if place.attribute is None or not isinstance(place.holder, Tag):
        if _RESERVED.search(str(place.holder)) is not None:
            _replace(place, _RESERVED.sub("", str(place.holder)))
    elif _RESERVED.search(place.text) is not None:
        place.holder[place.attribute] = _RESERVED.sub("", place.text)


def _replace(place: Place, text: str) -> None:
    new = NavigableString(text)
    place.holder.replace_with(new)
    place.holder = new


def _mark(place: Place, number: int, order: bool) -> None:
    opening = f"{_OPEN}{number}{_ORDER if order else _OTHER}"
    if place.attribute is not None and isinstance(place.holder, Tag):
        place.holder[place.attribute] = f"{opening}{_RESERVED.sub('', place.text)}{_CLOSE}"
        return
    text = str(place.holder)
    inside = text.strip()
    if inside:
        # The white space around it stays outside, where the converter trims it as it would have.
        start = text.index(inside)
        _replace(place, f"{text[:start]}{opening}{inside}{_CLOSE}{text[start + len(inside) :]}")


def cut_marked(markdown: str, *, orders_only: bool, cut: str) -> tuple[str | None, int]:
    """markdown with cut in place of each marked piece, and how many groups of them that took out. With orders_only,
    pieces not worded like an instruction are put back as they were. None when a mark is left without its other half,
    so what it marked can't be told from the rest."""
    groups: set[str] = set()

    def taken(piece: re.Match[str]) -> str:
        number, kind, text = piece.groups()
        if orders_only and kind != _ORDER:
            return text
        if normalize_words(text):
            groups.add(number)
        return cut

    left = _PIECE.sub(taken, markdown)
    return None if _RESERVED.search(left) is not None else left, len(groups)


def marked_letters(markdown: str) -> set[str]:
    """The letters of each marked group in markdown."""
    groups: dict[str, list[str]] = {}
    for number, _, text in _PIECE.findall(markdown):
        groups.setdefault(number, []).append(letters_of(text))
    return {"".join(parts) for parts in groups.values()}
