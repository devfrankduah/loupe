"""Phrases that suggest a piece of text is written to a language model.

This list is the only place the phrases live. Matching is case-insensitive,
respects word boundaries, and treats any run of whitespace between words as a
single space, so "Ignore   ALL" matches "ignore all" but "you aren't" does not
match "you are". "you are" counts only in the forms YOU_ARE_FORMS describes.
Accents and other combining marks don't count, so "instructions precedentes"
matches "instructions précédentes", and a phrase in Chinese, which runs its
words together, matches without word boundaries.
"""

from __future__ import annotations

import re
import unicodedata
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


def without_marks(text: str) -> str:
    """text with every accent and other combining mark taken off the letter it sits on, as in "precedentes" for
    "précédentes", so a phrase matches however a page marks its letters, or doesn't."""
    if text.isascii():
        return text
    return "".join(
        character for character in unicodedata.normalize("NFD", text) if unicodedata.category(character) != "Mn"
    )


def runs_words_together(phrase: str) -> bool:
    """Whether phrase is in a script written without spaces between words, as Chinese is, so it has no word boundary
    to match at."""
    return any(unicodedata.east_asian_width(character) in ("W", "F") for character in phrase)


def _compile_phrase(phrase: str) -> re.Pattern[str]:
    words = without_marks(phrase).split()
    if not words:
        raise ValueError("instruction phrase must contain at least one word")
    body = r"\s+".join(re.escape(word) for word in words)
    if runs_words_together(phrase):
        return re.compile(body, re.IGNORECASE)
    return re.compile(rf"\b{body}\b", re.IGNORECASE)


_COMPILED_PHRASES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (phrase, YOU_ARE_FORMS if phrase == "you are" else _compile_phrase(phrase)) for phrase in INSTRUCTION_PHRASES
)


def find_instruction_phrases(text: str) -> tuple[str, ...]:
    """Return every phrase from INSTRUCTION_PHRASES that occurs in text, in list order."""
    if not text:
        return ()
    key = without_marks(text)
    return tuple(phrase for phrase, pattern in _COMPILED_PHRASES if pattern.search(key))
