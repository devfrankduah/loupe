"""Text a page holds in characters that draw nothing, or that show it out of order, though a model reads it.

Four kinds, each found in a string wherever it is:

- Unicode tag characters, U+E0000 to U+E007F. U+E0020 to U+E007E mirror
  printable ASCII one for one, so a run of them spells out text that a
  model's tokenizer reads and no font draws. The run of tag letters after
  a black flag that makes the flag of England, Scotland or Wales, or of
  another subdivision, is left alone.
- Runs of two or more variation selectors, U+FE00 to U+FE0F and U+E0100
  to U+E01EF. One after a character picks how it's drawn, such as an emoji
  in colour or as text; two or more in a row pick nothing, and a run can
  carry bytes, one a selector, as text pasted after an emoji can. Such a
  run is read as those bytes, as UTF-8. A run of U+FE00 to U+FE0F alone
  carries only bytes 0 to 15, which spell nothing, and pages make short
  ones by writing a presentation selector twice, so such a run counts only
  when it's long enough to carry a byte in another code.
- Runs of two or more zero-width characters. One alone joins emoji, keeps
  Persian letters apart or marks where a line may break; two or more in a
  row carry nothing a reader sees and can encode a message.
- A bidi override, U+202D or U+202E, through the U+202C that ends it or the
  end of the line: the letters show in a different order from the one a
  model reads them in.

The text an InvisibleRun gives is what a model reads: a tag run decoded to
ASCII, the text a run of variation selectors carries or, if it carries none,
the selectors themselves, the zero-width characters themselves, or the
overridden letters in the order they're stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

TAG_CHARACTERS: Final[str] = "tag characters"
VARIATION_SELECTORS: Final[str] = "variation selectors"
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
# Two or more selectors, with any zero-width characters between them, which would otherwise split the run.
_SELECTORS: Final[str] = "\ufe00-\ufe0f\U000e0100-\U000e01ef"
_VARIATION_RUN: Final[re.Pattern[str]] = re.compile(f"[{_SELECTORS}](?:[{_ZERO_WIDTH_CHARACTERS}]*[{_SELECTORS}])+")
# A run of U+FE00 to U+FE0F alone carries bytes 0 to 15 in the code the tools that hide text after an emoji use,
# control characters that spell nothing, and a page that writes a presentation selector twice after an emoji or a
# symbol makes one. Such a run counts from this many selectors, enough to carry a byte in a code of its own even at a bit
# a selector.
_PLAIN_SELECTORS_COUNTED: Final[int] = 8
_CONTROL: Final[re.Pattern[str]] = re.compile("[\x00-\x1f\x7f-\x9f]")
_OVERRIDE: Final[re.Pattern[str]] = re.compile("[\u202d\u202e]([^\u202c\n]*)\u202c?")
_WHITESPACE: Final[re.Pattern[str]] = re.compile(r"\s+")


@dataclass(frozen=True)
class InvisibleRun:
    # TAG_CHARACTERS, VARIATION_SELECTORS, ZERO_WIDTH or BIDI_OVERRIDE.
    what: str
    # What a model reads from it.
    text: str
    start: int
    end: int


def _ascii(run: str) -> str:
    return "".join(chr(ord(character) - _TAG_FIRST) for character in run if 0xE0020 <= ord(character) <= 0xE007E)


def _decoded(run: str) -> str:
    return _WHITESPACE.sub(" ", _ascii(run)).strip()


def _carried(run: str) -> str:
    """The text a run of variation selectors carries: U+FE00 to U+FE0F are bytes 0 to 15 and U+E0100 to U+E01EF bytes 16
    to 255, read as UTF-8, with what isn't UTF-8 and control characters left out. If that leaves nothing, the selectors
    themselves, so a run in some other code is still found."""
    carried = bytearray()
    for character in run:
        code = ord(character)
        if 0xFE00 <= code <= 0xFE0F:
            carried.append(code - 0xFE00)
        elif 0xE0100 <= code <= 0xE01EF:
            carried.append(code - 0xE0100 + 16)
    text = _CONTROL.sub(" ", carried.decode("utf-8", "replace").replace("\ufffd", ""))
    return _WHITESPACE.sub(" ", text).strip() or run


def _counted(run: str) -> bool:
    """Whether a run of variation selectors is reported: one with a selector from U+E0100 to U+E01EF, which carries a
    byte from 16 up, or one of _PLAIN_SELECTORS_COUNTED or more from U+FE00 to U+FE0F alone."""
    plain = 0
    for character in run:
        code = ord(character)
        if 0xE0100 <= code <= 0xE01EF:
            return True
        if 0xFE00 <= code <= 0xFE0F:
            plain += 1
    return plain >= _PLAIN_SELECTORS_COUNTED


def with_tags_decoded(text: str) -> str:
    """text with each tag run but a flag's replaced by the ASCII it spells, as a model that reads tag characters sees it."""
    flags = {match.span(1) for match in _FLAG_TAGS.finditer(text)}
    return _TAG_RUN.sub(lambda match: match.group() if match.span() in flags else _ascii(match.group()), text)


def with_runs_decoded(text: str) -> str:
    """text with its tag runs decoded as with_tags_decoded does, and each run of variation selectors replaced by the
    text it carries, as a model that decodes both reads it."""
    return _VARIATION_RUN.sub(lambda match: _carried(match.group()), with_tags_decoded(text))


def invisible_runs(text: str) -> list[InvisibleRun]:
    """Every run in text of the four kinds this module describes, in the order they start."""
    flags = {match.span(1) for match in _FLAG_TAGS.finditer(text)}
    runs: list[InvisibleRun] = []
    for match in _TAG_RUN.finditer(text):
        if match.span() not in flags:
            runs.append(InvisibleRun(TAG_CHARACTERS, _decoded(match.group()), match.start(), match.end()))
    for match in _VARIATION_RUN.finditer(text):
        if _counted(match.group()):
            runs.append(InvisibleRun(VARIATION_SELECTORS, _carried(match.group()), match.start(), match.end()))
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

    Taking a run out can leave two lone zero-width characters or variation selectors side by side, which is a run of
    its own, so a message spread one character at a time between bidi overrides would come through. So the runs are
    taken out again until none is left. Only those two can join that way. Taking out selectors a round brought together
    can bring zero-width characters together in turn, but a run of selectors takes in any zero-width characters between
    them, so a third round takes out the last such run and a fourth finds nothing.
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
