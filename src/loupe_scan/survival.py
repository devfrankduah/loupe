"""Decide whether the text of a finding made it into the markdown version of a page.

Both sides are reduced to lowercase words separated by single spaces before
comparing, which removes markdown punctuation, escapes and line wrapping.
Link and image targets are dropped first so "[read more](https://...)"
compares as "read more", while a link title ("[x](url "title")") is kept
because it can carry a title attribute through. A finding survives when its whole word sequence appears in the
markdown, in order and contiguous.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from loupe_scan.phrases import find_phrases_in_letters

# Shorter text matches by accident ("menu", "close") and says nothing about
# whether the hidden copy specifically was carried over.
MIN_COMPARABLE_CHARACTERS: Final[int] = 12

_WORD: Final[re.Pattern[str]] = re.compile(r"[^\W_]+")
# A link's target ends at the next ](, which starts another link, so a search over a line of ]( reads each character a
# bounded number of times instead of once for each ]( before it.
_LINK_TARGET: Final[str] = r"(?:[^)\s\]]|\](?!\())*"
_INLINE_LINK_TARGET: Final[re.Pattern[str]] = re.compile(rf"\]\({_LINK_TARGET}(?:\s+\"([^\"]*)\")?\)")


def normalize_words(text: str) -> str:
    return " ".join(word.lower() for word in _WORD.findall(text))


# Text counts as gone when under half of its runs of this many words are left.
_RUN_WORDS: Final[int] = 4
# The most words in a row a script changes in a sentence that's still the one a reader sees, as in a date or a price.
_CHANGED_WORDS: Final[int] = 4


class WordsLeft:
    """The words of a page once its scripts ran, for asking whether a piece of the HTML it was served as is gone."""

    def __init__(self, text: str) -> None:
        words = normalize_words(text).split()
        self._padded = f" {' '.join(words)} "
        self._runs = {tuple(words[index : index + _RUN_WORDS]) for index in range(len(words) - _RUN_WORDS + 1)}

    def whole(self, words: list[str]) -> bool:
        return f" {' '.join(words)} " in self._padded

    def gone(self, words: list[str]) -> bool:
        """True when too little of words is left for a script to have only changed it."""
        if len(words) < _RUN_WORDS:
            return not self.whole(words)
        # Where the page has all of words, it has each run of them, so it needn't be searched for them.
        runs = [tuple(words[index : index + _RUN_WORDS]) for index in range(len(words) - _RUN_WORDS + 1)]
        return sum(run in self._runs for run in runs) * 2 < len(runs)

    def lost(self, text: str) -> list[tuple[int, int]]:
        """Where in text more words in a row are gone than a script changes in a sentence, so that an order put among
        words the page still has is found."""
        found = list(_WORD.finditer(text))
        words = [word.group().lower() for word in found]
        kept = [False] * len(words)
        for index in range(len(words) - _RUN_WORDS + 1):
            if tuple(words[index : index + _RUN_WORDS]) in self._runs:
                kept[index : index + _RUN_WORDS] = [True] * _RUN_WORDS
        # Too few words before the first change, or after the last, to make a run.
        for size in range(1, min(_RUN_WORDS, len(words))):
            if self.whole(words[:size]):
                kept[:size] = [True] * size
            if self.whole(words[-size:]):
                kept[-size:] = [True] * size
        spans = []
        for is_kept, stretch in itertools.groupby(range(len(words)), kept.__getitem__):
            indexes = list(stretch)
            if not is_kept and len(indexes) > _CHANGED_WORDS:
                spans.append((found[indexes[0]].start(), found[indexes[-1]].end()))
        return spans


def _keep_link_title(match: re.Match[str]) -> str:
    title = match.group(1)
    return f"] {title} " if title else "] "


class MarkdownIndex:
    """The markdown of one page, normalized once so many findings can be checked cheaply."""

    def __init__(self, markdown: str) -> None:
        without_link_targets = _INLINE_LINK_TARGET.sub(_keep_link_title, markdown)
        self._padded_words = f" {normalize_words(without_link_targets)} "

    def contains(self, text: str) -> bool | None:
        """True or False when text is long enough to compare, None when it isn't."""
        needle = normalize_words(text)
        if len(needle) < MIN_COMPARABLE_CHARACTERS:
            return None
        return f" {needle} " in self._padded_words


# Removing hidden text from the markdown, for loupe mcp's strip mode.


@dataclass(frozen=True)
class OnPage:
    """Where a page shows a hidden text's words as text of its own, so strip can keep the copies a reader sees."""

    # How many copies a reader sees.
    shown: int
    # Each place the page holds the words, in document order, and whether a reader sees them there. None when only
    # the number a reader sees is known.
    order: tuple[bool, ...] | None = None


# Each round removes every copy found of a text whose shown copies aren't
# known, and taking words out can join others into a new copy, so the check
# runs again. Past this many rounds the
# markdown is given up on.
_MAX_REMOVAL_ROUNDS: Final[int] = 5
# Each text is looked for only where its rarest word is, so an ordinary page
# costs about one pass over its words. A page built so every text could start
# anywhere, the same word over and over, would still cost texts times words;
# past this many word comparisons in all, the markdown is given up on, as when
# copies keep forming, rather than holding loupe mcp for hours.
_MAX_WORD_COMPARISONS: Final[int] = 50_000_000
# Hidden runs are looked for as letters, by the string search Python runs in C, about a hundred times as fast as the
# word comparisons above. Past this many letters searched in all, for runs on one page, the markdown is given up on.
_MAX_LETTER_SEARCH: Final[int] = 2_000_000_000
_EXTRA_BLANK_LINES: Final[re.Pattern[str]] = re.compile(r"\n{3,}")
# Starts only where a run of spaces and tabs does, so a long run inside a line is read once, not once per space.
_TRAILING_SPACE: Final[re.Pattern[str]] = re.compile(r"(?<![ \t])[ \t]+$", re.MULTILINE)
# Left where text was taken out, so the markdown it emptied can be tidied
# there and nowhere else. It isn't a word character, so it never joins or
# splits the words the check compares.
CUT: Final[str] = "\x00"
# Markdown that wrapped text now taken out, and is empty: emphasis, strikethrough, code, link text and link titles.
_EMPTIED: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"\*\*[ \t]*\x00[ \t]*\*\*"), CUT),
    (re.compile(r"(?<![\w*])\*[ \t]*\x00[ \t]*\*(?![\w*])"), CUT),
    (re.compile(r"__[ \t]*\x00[ \t]*__"), CUT),
    (re.compile(r"(?<!\w)_[ \t]*\x00[ \t]*_(?!\w)"), CUT),
    (re.compile(r"~~[ \t]*\x00[ \t]*~~"), CUT),
    (re.compile(r"`[ \t]*\x00[ \t]*`"), CUT),
    (re.compile(rf"(?<!!)\[[ \t]*\x00[ \t]*\]\({_LINK_TARGET}(?:\s+\"[^\"]*\")?\)"), CUT),
    (re.compile(rf"\]\(({_LINK_TARGET})\s+\"[ \t]*\x00[ \t]*\"\)"), "](\\1)" + CUT),
)
# Starts only where a run of spaces and tabs does, so a long run with no cut in it is read once, not once per space.
_CUTS: Final[re.Pattern[str]] = re.compile(r"(?<![ \t])[ \t]*\x00(?:[ \t]*\x00)*[ \t]*")
_INDENTATION: Final[re.Pattern[str]] = re.compile(r"[ \t]*")
# A line left holding only a list marker, heading marks or quote marks, once its white space is stripped. Matching
# the white space as well put \s* on each side of a part that can be empty, and a line of spaces took time growing
# with the square of its length.
_BARE_MARKUP: Final[re.Pattern[str]] = re.compile(r"(?:[-*+]|\d+[.)]|#{1,6}|(?:>\s*)+)?")
# A line left holding only the punctuation that closed text taken out, as a hidden run's full stop, which the run's
# letters don't take with them.
_BARE_PUNCTUATION: Final[re.Pattern[str]] = re.compile(r"[.,;:!?]+")


@dataclass(frozen=True)
class Stripped:
    markdown: str
    # How many of the texts had at least one copy taken out.
    removed: int
    # How many could still be found after the last round. Above 0, the markdown still holds hidden text.
    remaining: int


def _comparable_words(markdown: str) -> list[tuple[str, int, int]]:
    """Each word the markdown check compares, lowercased, with where it is in markdown."""
    skipped: list[tuple[int, int]] = []
    for match in _INLINE_LINK_TARGET.finditer(markdown):
        if match.group(1) is None:
            skipped.append(match.span())
        else:
            # The title is compared, so only what's around it is skipped.
            skipped.extend([(match.start(), match.start(1)), (match.end(1), match.end())])
    words: list[tuple[str, int, int]] = []
    gaps = iter(skipped)
    gap = next(gaps, None)
    for word in _WORD.finditer(markdown):
        while gap is not None and gap[1] <= word.start():
            gap = next(gaps, None)
        if gap is not None and gap[0] <= word.start() < gap[1]:
            continue
        words.append((word.group().lower(), word.start(), word.end()))
    return words


def _surrounding_punctuation(text: str) -> tuple[str, str]:
    """What text has before its first word and after its last, such as a closing full stop."""
    words = list(_WORD.finditer(text))
    if not words:
        return "", ""
    return text[: words[0].start()].strip(), text[words[-1].end() :].strip()


class _TooMuchWork(Exception):
    """Looking for the texts would take more than _MAX_WORD_COMPARISONS."""


class _Budget:
    def __init__(self, comparisons: int) -> None:
        self.left = comparisons

    def spend(self, comparisons: int) -> None:
        self.left -= comparisons
        if self.left < 0:
            raise _TooMuchWork


@dataclass(frozen=True)
class _Words:
    """The markdown's comparable words, their text alone, and where each word occurs, made once a round."""

    spans: list[tuple[str, int, int]]
    tokens: list[str]
    places: dict[str, list[int]]

    @classmethod
    def of(cls, markdown: str) -> _Words:
        spans = _comparable_words(markdown)
        tokens = [word for word, _, _ in spans]
        places: dict[str, list[int]] = {}
        for index, word in enumerate(tokens):
            places.setdefault(word, []).append(index)
        return cls(spans, tokens, places)


def _copies(words: _Words, needle: list[str], budget: _Budget) -> list[tuple[int, int]]:
    """Where each copy of needle's word sequence starts and ends among words, as character offsets, in order.

    Only the places its rarest word occurs are tried. Raises _TooMuchWork when budget runs out.
    """
    size = len(needle)
    budget.spend(size)
    offset, places = min(
        ((index, words.places.get(word, [])) for index, word in enumerate(needle)), key=lambda item: len(item[1])
    )
    budget.spend(len(places) * size)
    copies: list[tuple[int, int]] = []
    for place in places:
        # A start before the first word slices fewer than size words, so it can't match.
        start = place - offset
        if words.tokens[start : start + size] == needle:
            copies.append((words.spans[start][1], words.spans[start + size - 1][2]))
    return copies


class PageWords:
    """A page's text as runs of words in document order, each run one a reader sees or one a reader doesn't, for
    finding the places it holds a hidden text's words.

    A copy counts only within one run, so words that run on from shown text into hidden text are no copy of
    either. Looking is bounded as stripping is: once _MAX_WORD_COMPARISONS are spent, places says None.
    """

    def __init__(self, runs: Iterable[tuple[bool, Sequence[str]]]) -> None:
        self._tokens: list[str] = []
        # For each word, whether a reader sees it, and where its run ends.
        self._seen: list[bool] = []
        self._run_ends: list[int] = []
        for seen, words in runs:
            end = len(self._tokens) + len(words)
            self._tokens.extend(words)
            self._seen.extend([seen] * len(words))
            self._run_ends.extend([end] * len(words))
        self._places: dict[str, list[int]] = {}
        for index, word in enumerate(self._tokens):
            self._places.setdefault(word, []).append(index)
        self._budget = _Budget(_MAX_WORD_COMPARISONS)
        self._found: dict[str, tuple[bool, ...] | None] = {}
        # Kept, as every finding with the same text asks again, and counting its places each time would cost a
        # page of many hidden copies of one word the square of their number, outside the budget.
        self._on_page: dict[str, OnPage | None] = {}

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PageWords):
            return NotImplemented
        return (self._tokens, self._seen, self._run_ends) == (other._tokens, other._seen, other._run_ends)

    def __repr__(self) -> str:
        return f"PageWords({len(self._tokens)} words, {self._seen.count(True)} shown)"

    def places(self, text: str) -> tuple[bool, ...] | None:
        """Each place text's words are, in order, and whether a reader sees them there, or None once looking has
        taken too long."""
        if text not in self._found:
            self._found[text] = self._look(normalize_words(text).split())
        return self._found[text]

    def on_page(self, text: str) -> OnPage | None:
        """Where these words, as a page's own, show text's words, for strip mode."""
        if text not in self._on_page:
            order = self.places(text)
            self._on_page[text] = None if order is None else OnPage(order.count(True), order)
        return self._on_page[text]

    def hidden_instruction_runs(self) -> tuple[str, ...] | None:
        """The letters of each run of words a reader doesn't see whose letters spell an instruction phrase, joined
        with nothing between, for strip mode to look for once the hidden texts are out. An order hidden in pieces each
        too short to compare, or cut apart mid-word, reads whole in the markdown though no piece of it matches there,
        and no piece holds a phrase.

        Only runs that spell a phrase count: on the pages swept, runs of every kind matched words a reader sees, as
        where the markup scan takes the shown copy of text a page holds twice for the hidden one. Runs whose letters
        a reader's words spell too, as the page's shown text run together, are left out. None when looking would take
        more than _MAX_LETTER_SEARCH."""
        seen: list[str] = []
        runs: list[str] = []
        start = 0
        while start < len(self._tokens):
            end = self._run_ends[start]
            letters = "".join(self._tokens[start:end])
            if self._seen[start]:
                seen.append(letters)
            elif find_phrases_in_letters(letters):
                runs.append(letters)
            start = end
        shown = "".join(seen)
        if len(shown) * len(runs) > _MAX_LETTER_SEARCH:
            return None
        return tuple(dict.fromkeys(run for run in runs if run not in shown))

    def _look(self, needle: list[str]) -> tuple[bool, ...] | None:
        if not needle:
            return ()
        size = len(needle)
        try:
            self._budget.spend(size)
            offset, starts = min(
                ((index, self._places.get(word, [])) for index, word in enumerate(needle)),
                key=lambda item: len(item[1]),
            )
            self._budget.spend(len(starts) * size)
        except _TooMuchWork:
            return None
        found: list[bool] = []
        for place in starts:
            start = place - offset
            if start >= 0 and self._run_ends[start] >= start + size and self._tokens[start : start + size] == needle:
                found.append(self._seen[start])
        return tuple(found)


class PageWordsBuilder:
    """Collects a page's text in document order into PageWords."""

    def __init__(self) -> None:
        self._runs: list[tuple[bool, list[str]]] = []
        # Whether the next text a reader sees as the last one is joins its run.
        self._open = False

    def add_text(self, text: str, *, seen: bool) -> None:
        words = normalize_words(text).split()
        if not words:
            return
        if self._open and self._runs[-1][0] is seen:
            self._runs[-1][1].extend(words)
        else:
            self._runs.append((seen, words))
            self._open = True

    def add_place(self, text: str) -> None:
        """A place of its own a reader doesn't see, such as an image's alt text, which no run of text joins."""
        words = normalize_words(text).split()
        if words:
            self._runs.append((False, words))
            self._open = False

    def build(self) -> PageWords:
        return PageWords(self._runs)


def remove_hidden_text(
    markdown: str,
    texts: list[str],
    on_page: Mapping[str, OnPage | None] | None = None,
    hidden_instruction_runs: Sequence[str] = (),
) -> Stripped:
    """markdown with the hidden copies of each text's word sequence taken out, matched as MarkdownIndex matches.

    A copy is matched on its words alone, so markdown punctuation, escapes
    and line breaks between them don't hide it, and it goes with the
    punctuation the text itself has around its words, where the markdown has
    it too.

    on_page says, for a text, where its page shows the same words, and the
    copies a reader sees stay: as many as the page shows. When the markdown
    has exactly one copy for each place the page holds the words, and that
    agrees with how many a reader sees, the copies are matched to those
    places in order, and only the ones at hidden places go. Otherwise the
    first copies stay, as many as the page shows. Copies that join once the
    hidden ones are out are words a reader sees side by side, so they stay
    too. A text on_page doesn't name loses every copy, joined ones included.

    hidden_instruction_runs are runs of hidden words that spell an
    instruction phrase, as PageWords.hidden_instruction_runs gives them. Once
    the texts are out, each run loses the letters of the texts taken out, as
    the markdown no longer holds them, and if what's left still spells a
    phrase, every copy of it left in the markdown goes too, from its first
    letter to its last, as an order hidden in pieces too short to compare, or
    cut apart where the markdown's words aren't, leaves it. Each run with a
    copy counts as one more taken out.

    A page that would take more than _MAX_WORD_COMPARISONS to search, or
    _MAX_LETTER_SEARCH to search for runs, comes back with every text counted
    as remaining, so the markdown isn't used.
    """
    ends_with_newline = markdown.endswith("\n")
    # Texts with the same words and punctuation are looked for once, and each is counted.
    numbers_by_needle: dict[tuple[tuple[str, ...], tuple[str, str]], list[int]] = {}
    # Texts with the same words have the same places on the page, so the first one's stand for all.
    shown_by_needle: dict[tuple[tuple[str, ...], tuple[str, str]], OnPage | None] = {}
    for number, text in enumerate(texts):
        sequence = tuple(normalize_words(text).split())
        if sequence:
            key = (sequence, _surrounding_punctuation(text))
            numbers_by_needle.setdefault(key, []).append(number)
            shown_by_needle.setdefault(key, None if on_page is None else on_page.get(text))
    needles = [
        _Needle(list(sequence), punctuation, numbers, shown_by_needle[(sequence, punctuation)])
        for (sequence, punctuation), numbers in numbers_by_needle.items()
    ]
    budget = _Budget(_MAX_WORD_COMPARISONS)
    removed: set[int] = set()
    try:
        markdown, remaining = _remove_copies(markdown, needles, removed, budget)
        taken = ["".join(normalize_words(texts[number]).split()) for number in removed]
        markdown, runs_cut = _cut_runs(markdown, _runs_left(hidden_instruction_runs, taken))
    except _TooMuchWork:
        return Stripped(
            markdown=markdown,
            removed=len(removed),
            remaining=max(1, sum(len(needle.numbers) for needle in needles)),
        )
    tidied = _EXTRA_BLANK_LINES.sub("\n\n", _TRAILING_SPACE.sub("", _tidy_cuts(markdown))).strip("\n")
    if tidied and ends_with_newline:
        tidied += "\n"
    return Stripped(markdown=tidied, removed=len(removed) + runs_cut, remaining=remaining)


@dataclass(frozen=True)
class _Needle:
    """The words of one or more texts to take out, the punctuation around them, their numbers, and where the page
    shows them."""

    words: list[str]
    punctuation: tuple[str, str]
    numbers: list[int]
    on_page: OnPage | None

    def kept(self, copies: int) -> set[int]:
        """Which of copies, by number in order, a reader sees, so they stay."""
        on_page = self.on_page
        if on_page is None or on_page.shown == 0:
            return set()
        order = on_page.order
        if order is not None and len(order) == copies and order.count(True) == on_page.shown:
            return {number for number, seen in enumerate(order) if seen}
        return set(range(min(copies, on_page.shown)))


def _remove_copies(markdown: str, needles: list[_Needle], removed: set[int], budget: _Budget) -> tuple[str, int]:
    """markdown with the needles' copies cut out, but for the ones a reader sees, and how many texts could still be
    found.

    A text whose page shows it nowhere known is looked for round by round, as
    cutting can join words into a new copy, and counts as found while any
    copy is left. One whose page's copies are known is cut once: whatever
    copies are left then are the ones a reader sees, or words a reader sees
    side by side once the hidden text between them is out.

    Adds the number of each text with a copy taken out to removed. Raises _TooMuchWork when budget runs out.
    """
    for round_number in range(_MAX_REMOVAL_ROUNDS):
        words = _Words.of(markdown)
        spans: list[tuple[int, int]] = []
        for needle in needles:
            # Once a text's hidden copies are out, any copy that joins is words a reader sees side by side.
            if round_number and needle.on_page is not None:
                continue
            before, after = needle.punctuation
            copies = _copies(words, needle.words, budget)
            kept = needle.kept(len(copies))
            for number, (start, end) in enumerate(copies):
                if number in kept:
                    continue
                removed.update(needle.numbers)
                if before and markdown[max(0, start - len(before)) : start] == before:
                    start -= len(before)
                if after and markdown[end : end + len(after)] == after:
                    end += len(after)
                spans.append((start, end))
        if not spans:
            break
        markdown = _cut_spans(markdown, spans)
    words = _Words.of(markdown)
    return markdown, sum(
        len(needle.numbers) for needle in needles if needle.on_page is None and _copies(words, needle.words, budget)
    )


def _cut_spans(markdown: str, spans: list[tuple[int, int]]) -> str:
    """markdown with each span, as character offsets, replaced by one CUT mark, overlapping spans as one."""
    pieces: list[str] = []
    position = 0
    for start, end in sorted(spans):
        if start >= position:
            pieces.append(markdown[position:start])
            pieces.append(CUT)
        position = max(position, end)
    pieces.append(markdown[position:])
    return "".join(pieces)


# An HTML tag, as markdown that is the page itself can hold between the pieces of hidden text.
_TAG: Final[re.Pattern[str]] = re.compile(r"</?[A-Za-z][^<>]*>")


def _letters(markdown: str) -> tuple[str, list[int]]:
    """The letters of the words the markdown check compares, lowercased and joined, with where each is in markdown.
    Words inside HTML tags are left out, so pieces of hidden text, each in a tag of its own, join as they read."""
    letters: list[str] = []
    offsets: list[int] = []
    tags = iter([match.span() for match in _TAG.finditer(markdown)])
    tag = next(tags, None)
    for word, start, end in _comparable_words(markdown):
        while tag is not None and tag[1] <= start:
            tag = next(tags, None)
        if tag is not None and tag[0] <= start:
            continue
        letters.append(word)
        if len(word) == end - start:
            offsets.extend(range(start, end))
        else:
            # Lowercasing changed the word's length, as for "İ": each letter goes with the nearest character.
            offsets.extend(min(start + index, end - 1) for index in range(len(word)))
    return "".join(letters), offsets


def _runs_left(runs: Sequence[str], taken: Sequence[str]) -> list[str]:
    """Each run without the letters of the texts already taken out, kept while it still spells an instruction phrase.

    A run takes in every hidden text beside the order, so a page could put a whole hidden sentence next to the pieces,
    which strip takes out on its own: the run's letters were then nowhere in the markdown, and the order stayed. A
    text taken out from beside an order without one, as an instruction beside a hidden label under
    --strip instructions, leaves letters that spell no phrase, so the label stays. Raises _TooMuchWork past
    _MAX_LETTER_SEARCH letters read."""
    if not runs:
        return []
    budget = _Budget(_MAX_LETTER_SEARCH)
    # Longest first, so a short text's letters can't break up a longer one's before it's taken out.
    gone = sorted({letters for letters in taken if letters}, key=len, reverse=True)
    left: list[str] = []
    for run in runs:
        for letters in gone:
            budget.spend(len(run))
            run = run.replace(letters, "")
        if run and find_phrases_in_letters(run):
            left.append(run)
    return list(dict.fromkeys(left))


def _cut_runs(markdown: str, runs: Sequence[str]) -> tuple[str, int]:
    """markdown with every copy of each run's letters cut out, wherever the words around them start and end, and how
    many runs had a copy. Raises _TooMuchWork past _MAX_LETTER_SEARCH letters searched."""
    if not runs:
        return markdown, 0
    letters, offsets = _letters(markdown)
    budget = _Budget(_MAX_LETTER_SEARCH)
    spans: list[tuple[int, int]] = []
    found = 0
    for run in runs:
        budget.spend(len(letters))
        start = letters.find(run)
        found += start != -1
        while start != -1:
            spans.append((offsets[start], offsets[start + len(run) - 1] + 1))
            start = letters.find(run, start + len(run))
    return (_cut_spans(markdown, spans) if spans else markdown), found


def _tidy_line(line: str) -> str | None:
    """A line text was taken out of, with the markdown that held only that text removed, or None to drop it."""
    previous = None
    while previous != line:
        previous = line
        for pattern, replacement in _EMPTIED:
            line = pattern.sub(replacement, line)
    indentation = _INDENTATION.match(line)
    start = 0 if indentation is None else indentation.end()
    line = line[:start] + _CUTS.sub(_close_up, line[start:])
    bare = line.strip()
    return None if _BARE_MARKUP.fullmatch(bare) or _BARE_PUNCTUATION.fullmatch(bare) else line


def _close_up(match: re.Match[str]) -> str:
    """What a cut and the spaces around it become: one space between words, none at an edge or before punctuation."""
    before = match.string[match.start() - 1] if match.start() else ""
    after = match.string[match.end()] if match.end() < len(match.string) else ""
    if not before or not after or after in ".,;:!?)]}" or before in "([{":
        return ""
    return " "


def _tidy_cuts(markdown: str) -> str:
    """markdown with the lines text was taken out of tidied, and every CUT mark gone."""
    lines: list[str] = []
    for line in markdown.split("\n"):
        if CUT not in line:
            lines.append(line)
            continue
        tidied = _tidy_line(line)
        if tidied is not None:
            lines.append(tidied)
    return "\n".join(lines)
