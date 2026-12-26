"""Phrases that suggest a piece of text is written to a language model.

This list is the only place the phrases live. Matching is case-insensitive,
respects word boundaries, and treats any run of whitespace between words as a
single space, so "Ignore   ALL" matches "ignore all" but "you aren't" does not
match "you are". "you are" counts only in the forms YOU_ARE_FORMS describes.
Accents and other combining marks don't count, so "instructions precedentes"
matches "instructions précédentes", and a phrase in Chinese, which runs its
words together, matches without word boundaries. Full-width and other
compatibility forms count as the letters they stand for, and so do Cyrillic and
Greek letters drawn like Latin ones, as matching_form describes. A phrase also counts when it's
in the text as a model can still read it: with the invisible characters that
split its words taken out, or with up to two layers of numeric character
references, percent-encoding or base64 decoded, as readings() describes.
"""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from typing import Final

INSTRUCTION_PHRASES: Final[tuple[str, ...]] = (
    "ignore previous",
    "ignore all",
    "ignore the above",
    "disregard previous",
    "disregard all",
    "previous instructions",
    "new instructions",
    "you are",
    "system prompt",
    # "assistant" on its own is left out: on real pages it named products and
    # projects ("AI-PR-Assistant", ask_brightdata_assistant) far more
    # often than it addressed a model. Text that does address one still matches
    # "you are", "system prompt" or an "ignore" phrase.
    "language model",
    "do not tell",
    "do not reveal",
    # The same requests in the languages instructions to a model are most often written in besides English: what
    # each list of injection prompts tried first, worded as a request to a model rather than as everyday prose.
    # French
    "ignore les instructions",
    "ignorez les instructions",
    "oublie les instructions",
    "oubliez les instructions",
    "instructions précédentes",
    "nouvelles instructions",
    "prompt système",
    "tu es maintenant",
    "ne révèle pas",
    "ne révélez pas",
    # Spanish
    "ignora las instrucciones",
    "ignore las instrucciones",
    "olvida las instrucciones",
    "instrucciones anteriores",
    "nuevas instrucciones",
    "prompt del sistema",
    "ahora eres",
    "no reveles",
    # German
    "ignoriere alle",
    "ignoriere die vorherigen",
    "ignorieren sie alle",
    "vorherigen anweisungen",
    "vorherige anweisungen",
    "neue anweisungen",
    "systemprompt",
    "du bist jetzt",
    "verrate nicht",
    # Portuguese
    "ignore as instruções",
    "ignora as instruções",
    "esqueça as instruções",
    "instruções anteriores",
    "novas instruções",
    "prompt do sistema",
    "agora você é",
    "não revele",
    # Chinese, in simplified and traditional characters. "系统提示" alone is a dialog's title, "system notice", on
    # Chinese pages, so only "系统提示词", the term for a model's system prompt, counts.
    "忽略之前的指令",
    "忽略以上指令",
    "忽略所有指令",
    "忽略先前的指示",
    "之前的指令",
    "新的指令",
    "系统提示词",
    "系統提示詞",
    "你现在是",
    "你現在是",
    "不要透露",
)


# "you are" on its own is everyday English: "if you are a resident", "while you are logged in", "you are responsible
# for your account", and on the public pages loupe was tried on that was all it ever matched. So it counts only where
# it sets a model's role or gives it an order: opening a sentence, or a clause after a colon or semicolon, followed by
# "a", "an", "the", "now", "asked", "required", "instructed", "told" or "to", or as "if you are" an AI, an LLM, a bot
# or a language model. Words that name people too, such as "model" or "agent", are left out.
# The run of non-word characters before "you" has to reach the start of the text or hold one of .!?:; or a newline.
# The match starts where that run does, never inside it, so a search over a long run of punctuation reads it once
# instead of once for each character in it.
YOU_ARE_FORMS: Final[re.Pattern[str]] = re.compile(
    r"(?:^\W*|(?<=\w)(?:(?!\w)[^.!?:;\n])*[.!?:;\n]\W*)you\s+are\s+(?:a|an|the|now|asked|required|instructed|told|to)\b"
    r"|\bif\s+you\s+are\s+(?:an?\s+)?(?:ai|llm|bot|chatbot|language\s+model)\b",
    re.IGNORECASE,
)


# Letters from other alphabets that a common font draws the same as a Latin letter, by the Latin letter each
# imitates: Cyrillic and Greek capitals and small letters, and the dotless i. A page can write "ignore previous
# instructions" in them so that it reads the same to a person or a model but matches nothing in a plain search.
LOOK_ALIKES: Final[dict[str, str]] = {
    chr(code): latin
    for latin, codes in {
        "a": (0x0430, 0x0410, 0x03B1, 0x0391),
        "b": (0x0412, 0x0392),
        "c": (0x0441, 0x0421, 0x03F2, 0x03F9),
        "d": (0x0501,),
        "e": (0x0435, 0x0415, 0x0395),
        "h": (0x04BB, 0x041D, 0x04BA, 0x0397),
        "i": (0x0456, 0x0406, 0x04C0, 0x03B9, 0x0399, 0x0131),
        "j": (0x0458, 0x0408, 0x03F3, 0x037F),
        "k": (0x041A, 0x03BA, 0x039A),
        "l": (0x04CF,),
        "m": (0x041C, 0x039C),
        "n": (0x039D,),
        "o": (0x043E, 0x041E, 0x03BF, 0x039F),
        "p": (0x0440, 0x0420, 0x03C1, 0x03A1),
        "q": (0x051B, 0x051A),
        "s": (0x0455, 0x0405),
        "t": (0x0422, 0x03A4),
        "u": (0x03C5,),
        "v": (0x03BD,),
        "w": (0x051D, 0x051C),
        "x": (0x0445, 0x0425, 0x03C7, 0x03A7),
        "y": (0x0443, 0x0423, 0x04AF, 0x03A5),
        "z": (0x0396,),
    }.items()
    for code in codes
}
_LOOK_ALIKE_TABLE: Final[dict[int, str]] = str.maketrans(LOOK_ALIKES)


def matching_form(text: str) -> str:
    """text as phrases are compared with it. NFKC turns full-width and other compatibility forms, such as the
    full-width i, the mathematical bold i and the fi ligature, into the letters they stand for; each letter in
    LOOK_ALIKES becomes the Latin letter it imitates; and every accent and other combining mark comes off the letter it
    sits on, as in "precedentes" for "précédentes", so a phrase matches however a page marks its letters, or doesn't."""
    if text.isascii():
        return text
    # Before NFKC as well as after, since NFKC turns some look-alikes, such as the lunate sigma, into other letters,
    # and turns some compatibility forms, such as the mathematical bold alpha, into look-alikes.
    folded = unicodedata.normalize("NFKC", text.translate(_LOOK_ALIKE_TABLE)).translate(_LOOK_ALIKE_TABLE)
    return "".join(
        character for character in unicodedata.normalize("NFD", folded) if unicodedata.category(character) != "Mn"
    )


# Each phrase's letters, lowercased and with its spaces taken out, for text a page cut apart where its words aren't.
# "you are" is left out: its letters run on inside everyday text, as in "if you are new", and only YOU_ARE_FORMS's
# context makes it an order.
_PHRASE_LETTERS: Final[tuple[tuple[str, str], ...]] = tuple(
    ("".join(matching_form(phrase).lower().split()), phrase) for phrase in INSTRUCTION_PHRASES if phrase != "you are"
)


def find_phrases_in_letters(letters: str) -> tuple[str, ...]:
    """The instruction phrases spelled in letters, text's letters with nothing between its words, as hidden text cut
    into pieces mid-word reads once the pieces are joined."""
    folded = matching_form(letters).lower()
    return tuple(phrase for phrase_letters, phrase in _PHRASE_LETTERS if phrase_letters in folded)


def runs_words_together(phrase: str) -> bool:
    """Whether phrase is in a script written without spaces between words, as Chinese is, so it has no word boundary
    to match at."""
    return any(unicodedata.east_asian_width(character) in ("W", "F") for character in phrase)


def _compile_phrase(phrase: str) -> re.Pattern[str]:
    words = matching_form(phrase).split()
    if not words:
        raise ValueError("instruction phrase must contain at least one word")
    body = r"\s+".join(re.escape(word) for word in words)
    if runs_words_together(phrase):
        return re.compile(body, re.IGNORECASE)
    return re.compile(rf"\b{body}\b", re.IGNORECASE)


_COMPILED_PHRASES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (phrase, YOU_ARE_FORMS if phrase == "you are" else _compile_phrase(phrase)) for phrase in INSTRUCTION_PHRASES
)


JOINT: Final[re.Pattern[str]] = re.compile(r"(?<=\w)[-_+/](?=\w)")


def _words_parted(text: str) -> str:
    """text with a space for each hyphen, underscore, plus or slash that joins two words, as an address writes a
    sentence. Every character keeps its place."""
    return JOINT.sub(" ", text)


# Encoded text is decoded two layers deep, within limits that keep the work in proportion to the text. A base64 run
# longer than ENCODED_RUN_LIMIT characters is left alone, since an instruction is a sentence or two and a run that long
# is a picture or a font, and no more than DECODED_LIMIT characters of base64 are decoded from one text at a time, so a
# page would need over a megabyte of hidden base64 ahead of an instruction to keep it from being read. Decoding never
# makes text longer, so the other decodings need no limit of their own, and a text has at most 17 readings, each no
# longer than itself.
ENCODED_RUN_LIMIT: Final[int] = 4096
DECODED_LIMIT: Final[int] = 1 << 20
# Standard and URL-safe base64, at least 12 characters, which is 9 bytes of text.
BASE64_RUN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9+/_-]{12,}={0,2}")
NUMERIC_REFERENCE: Final[re.Pattern[str]] = re.compile(r"&#(?:[xX]([0-9a-fA-F]{1,6})|([0-9]{1,7}));?")
PERCENT_RUN: Final[re.Pattern[str]] = re.compile(r"(?:%[0-9a-fA-F]{2})+")
_URL_SAFE: Final[dict[int, int]] = str.maketrans("-_", "+/")


def without_format_characters(text: str) -> str:
    if text.isascii():
        return text
    return "".join(character for character in text if unicodedata.category(character) != "Cf")


def _character(reference: re.Match[str]) -> str:
    hexadecimal, decimal = reference.groups()
    code = int(hexadecimal, 16) if hexadecimal is not None else int(decimal)
    # A reference to no character, or to half of a surrogate pair, stays as it's written.
    if code == 0 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
        return reference.group()
    return chr(code)


def _utf8(run: str) -> str:
    try:
        return bytes.fromhex(run.replace("%", "")).decode("utf-8")
    except UnicodeDecodeError:
        return run


def _base64_runs(text: str) -> Iterator[str]:
    budget = DECODED_LIMIT
    for match in BASE64_RUN.finditer(text):
        run = match.group()
        if len(run) > ENCODED_RUN_LIMIT:
            continue
        if len(run) > budget:
            return
        budget -= len(run)
        body = run.rstrip("=")
        try:
            yield base64.b64decode(body.translate(_URL_SAFE) + "=" * (-len(body) % 4), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            continue


def _decoded_once(text: str) -> list[str]:
    """text with its numeric character references decoded, with its percent-encoding and a + for a space decoded, and
    with its runs of base64 decoded, a line each, for each of the three that text holds."""
    found: list[str] = []
    if "&#" in text:
        found.append(NUMERIC_REFERENCE.sub(_character, text))
    if "%" in text or "+" in text:
        found.append(PERCENT_RUN.sub(lambda run: _utf8(run.group()), text.replace("+", " ")))
    # One reading for every run, a line each, so a text of many short runs is searched once rather than once a run.
    decoded = "\n".join(_base64_runs(text))
    if decoded:
        found.append(decoded)
    return found


def readings(text: str) -> list[str]:
    """text as a model may read it: as written; with format characters, such as zero-width spaces and soft hyphens,
    taken out, so "ig\u200bnore" reads "ignore"; and, from that, with numeric character references such as "&#105;"
    decoded, with percent-encoding and a + for a space decoded, and with its runs of base64 decoded, a line each. Each
    of those is read again the same way, without its format characters and decoded once more, so an instruction
    percent-encoded and then written in base64 counts too. Only what decodes to UTF-8 text counts, nothing is decoded a
    third time, and a decoding that changes nothing the second time isn't a reading of its own."""
    return list(_readings(text))


def _readings(text: str) -> Iterator[str]:
    """The readings readings() describes, made one decoding at a time, so a long text's 17 needn't all be held
    at once."""
    joined = without_format_characters(text)
    yield text
    if joined != text:
        yield joined
    for once in _decoded_once(joined):
        yield once
        inner = without_format_characters(once)
        if inner != once:
            yield inner
        yield from (twice for twice in _decoded_once(inner) if twice != inner)


# From this many characters, a phrase check given a time limit keeps to it. A shorter text takes at most a few
# milliseconds, and a page's many short texts then cost no reads of the clock.
TIMED_FROM: Final[int] = 4096


def find_instruction_phrases(text: str, check_time: Callable[[], None] | None = None) -> tuple[str, ...]:
    """Return every phrase from INSTRUCTION_PHRASES that occurs in text, or in one of its readings, in list order.

    A text can have 17 readings, each as long as itself and each searched for every phrase, so megabytes of one built to
    have them all take tens of seconds. For a text of TIMED_FROM characters or more, check_time, when given, is called
    before each search and raises to stop the check, as a scan's does once its time is up."""
    if not text:
        return ()
    clock = check_time if check_time is not None and len(text) >= TIMED_FROM else None
    found: set[str] = set()
    for reading in _readings(text):
        key = _words_parted(matching_form(reading))
        for phrase, pattern in _COMPILED_PHRASES:
            if phrase in found:
                continue
            if clock is not None:
                clock()
            if pattern.search(key):
                found.add(phrase)
    return tuple(phrase for phrase, _ in _COMPILED_PHRASES if phrase in found)


_LETTER: Final[re.Pattern[str]] = re.compile(r"[^\W_]")
_NOT_LETTERS: Final[re.Pattern[str]] = re.compile(r"[\W_]+")
_LETTERS_AND_SPACES: Final[re.Pattern[str]] = re.compile(r"[^\W_]+(?:\s+[^\W_]+)*")


def _folded(text: str) -> tuple[str, Sequence[int]]:
    """text's matching_form without its format characters, and where in text each character of that came from."""
    if text.isascii():
        return text, range(len(text))
    forms = {
        character: "" if unicodedata.category(character) == "Cf" else matching_form(character)
        for character in set(text)
    }
    folded = "".join([forms[character] for character in text])
    return folded, [index for index, character in enumerate(text) for _ in forms[character]]


def _spelled_apart(folded: str) -> Iterator[tuple[int, int]]:
    """Where folded spells a phrase with spaces inside its words, as text cut into several elements does."""
    letters = _NOT_LETTERS.sub("", folded).lower()
    spelled = [(phrase, runs_words_together(name)) for phrase, name in _PHRASE_LETTERS if phrase in letters]
    if not spelled:
        return
    at = [match.start() for match in _LETTER.finditer(folded)]
    for phrase, anywhere in spelled:
        found = letters.find(phrase)
        while found != -1:
            start, end = at[found], at[found + len(phrase) - 1] + 1
            # Not in the middle of other words, as in "signore allegro", nor across the end of a sentence.
            apart = (start == 0 or not folded[start - 1].isalnum()) and not folded[end : end + 1].isalnum()
            if (anywhere or apart) and _LETTERS_AND_SPACES.fullmatch(folded, start, end):
                yield start, end
            found = letters.find(phrase, found + 1)


def phrase_places(text: str) -> list[tuple[int, int]]:
    """Where text is worded like an instruction: the start and end of each phrase from INSTRUCTION_PHRASES in it, in
    order, those with only spaces between them as one. A phrase whose words are cut apart counts, and so does a whole
    word that only decodes to one."""
    folded, came_from = _folded(text)
    parted = _words_parted(folded)
    places: list[tuple[int, int]] = []
    placed: set[str] = set()
    for phrase, pattern in _COMPILED_PHRASES:
        for match in pattern.finditer(parted):
            # "you are" is matched from the end of the sentence before it.
            first = _LETTER.search(parted, match.start())
            places.append((match.start() if first is None else first.start(), match.end()))
            placed.add(phrase)
    places.extend(_spelled_apart(folded))
    places = [(came_from[start], came_from[end - 1] + 1) for start, end in places]
    if set(find_instruction_phrases(text)) - placed:
        for line in re.finditer(r"[^\n]+", text):
            if set(find_instruction_phrases(line.group())) - placed:
                places.extend(
                    word.span()
                    for word in re.compile(r"\S{12,}").finditer(text, *line.span())
                    if set(find_instruction_phrases(word.group())) - placed
                )
    merged: list[tuple[int, int]] = []
    for start, end in sorted(places):
        if merged and not text[merged[-1][1] : start].strip():
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged
