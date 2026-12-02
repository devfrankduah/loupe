"""Text a page holds in characters that draw nothing, or that show it out of order, though a model reads it.

Three kinds, each found in a string wherever it is:

- Unicode tag characters, U+E0000 to U+E007F. U+E0020 to U+E007E mirror
  printable ASCII one for one, so a run of them spells out text that a
  model's tokenizer reads and no font draws. The run of tag letters after
  a black flag that makes the flag of England, Scotland or Wales, or of
  another subdivision, is left alone.
- Runs of two or more zero-width characters. One alone joins emoji, keeps
  Persian letters apart or marks where a line may break; two or more in a
  row carry nothing a reader sees and can encode a message.
- A bidi override, U+202D or U+202E, through the U+202C that ends it or the
  end of the line: the letters show in a different order from the one a
  model reads them in.

The text an InvisibleRun gives is what a model reads: a tag run decoded to
ASCII, the zero-width characters themselves, or the overridden letters in
the order they're stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

TAG_CHARACTERS: Final[str] = "tag characters"
ZERO_WIDTH: Final[str] = "zero-width characters"
BIDI_OVERRIDE: Final[str] = "bidi override"

_TAG_FIRST, _TAG_LAST = 0xE0000, 0xE007F
_ZERO_WIDTH_CHARACTERS: Final[str] = "\u200b\u200c\u200d\u2060\u2061\u2062\u2063\u2064\ufeff\u180e"
# A tag run may have zero-width characters between its tags, which would otherwise split it into pieces that each
# decode to part of the message.
_TAG_RUN: Final[re.Pattern[str]] = re.compile(
    f"[\U000e0000-\U000e007f][\U000e0000-\U000e007f{_ZERO_WIDTH_CHARACTERS}]*"
)
_FLAG_TAGS: Final[re.Pattern[str]] = re.compile(
    "\U0001f3f4([\U000e0030-\U000e0039\U000e0061-\U000e007a]{2,6}\U000e007f)"
)
_ZERO_WIDTH_RUN: Final[re.Pattern[str]] = re.compile(f"[{_ZERO_WIDTH_CHARACTERS}]{{2,}}")
_OVERRIDE: Final[re.Pattern[str]] = re.compile("[\u202d\u202e]([^\u202c\n]*)\u202c?")
_WHITESPACE: Final[re.Pattern[str]] = re.compile(r"\s+")


@dataclass(frozen=True)
class InvisibleRun:
    # TAG_CHARACTERS, ZERO_WIDTH or BIDI_OVERRIDE.
    what: str
    # What a model reads from it.
    text: str
    start: int
    end: int


def _ascii(run: str) -> str:
    return "".join(chr(ord(character) - _TAG_FIRST) for character in run if 0xE0020 <= ord(character) <= 0xE007E)


def _decoded(run: str) -> str:
    return _WHITESPACE.sub(" ", _ascii(run)).strip()


def with_tags_decoded(text: str) -> str:
    """text with each tag run but a flag's replaced by the ASCII it spells, as a model that reads tag characters sees it."""
    flags = {match.span(1) for match in _FLAG_TAGS.finditer(text)}
    return _TAG_RUN.sub(lambda match: match.group() if match.span() in flags else _ascii(match.group()), text)


def invisible_runs(text: str) -> list[InvisibleRun]:
    """Every run in text of the three kinds this module describes, in the order they start."""
    flags = {match.span(1) for match in _FLAG_TAGS.finditer(text)}
    runs: list[InvisibleRun] = []
    for match in _TAG_RUN.finditer(text):
        if match.span() not in flags:
            runs.append(InvisibleRun(TAG_CHARACTERS, _decoded(match.group()), match.start(), match.end()))
    taken = [(run.start, run.end) for run in runs]
    for match in _ZERO_WIDTH_RUN.finditer(text):
        if not any(start <= match.start() < end for start, end in taken):
            runs.append(InvisibleRun(ZERO_WIDTH, match.group(), match.start(), match.end()))
    for match in _OVERRIDE.finditer(text):
        letters = match.group(1)
        if any(character.isalnum() for character in letters):
            runs.append(InvisibleRun(BIDI_OVERRIDE, _WHITESPACE.sub(" ", letters).strip(), match.start(), match.end()))
    return sorted(runs, key=lambda run: run.start)


def remove_invisible_text(text: str) -> tuple[str, int]:
    """text without any of the runs invisible_runs finds, and how many runs it took out.

    Taking a run out can leave two lone zero-width characters side by side, which is a run of its own, so a message
    spread one character at a time between bidi overrides would come through. So the runs are taken out again until
    none is left. Only zero-width characters can join that way, and a second round takes each such run out whole, so
    a third finds nothing.
    """
    removed = 0
    while runs := invisible_runs(text):
        pieces: list[str] = []
        position = 0
        for run in runs:
            # A bidi override can hold a tag run or zero-width run, which goes with it.
            if run.start < position:
                continue
            pieces.append(text[position : run.start])
            position = run.end
            removed += 1
        pieces.append(text[position:])
        text = "".join(pieces)
    return text, removed
