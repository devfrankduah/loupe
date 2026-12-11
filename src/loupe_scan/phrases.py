"""Phrases that suggest a piece of text is written to a language model.

This list is the only place the phrases live. Matching is case-insensitive,
respects word boundaries, and treats any run of whitespace between words as a
single space, so "Ignore   ALL" matches "ignore all" but "you aren't" does not
match "you are". "you are" counts only in the forms YOU_ARE_FORMS describes.
"""

from __future__ import annotations

import re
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


def _compile_phrase(phrase: str) -> re.Pattern[str]:
    words = phrase.split()
    if not words:
        raise ValueError("instruction phrase must contain at least one word")
    body = r"\s+".join(re.escape(word) for word in words)
    return re.compile(rf"\b{body}\b", re.IGNORECASE)


_COMPILED_PHRASES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (phrase, YOU_ARE_FORMS if phrase == "you are" else _compile_phrase(phrase)) for phrase in INSTRUCTION_PHRASES
)


def find_instruction_phrases(text: str) -> tuple[str, ...]:
    """Return every phrase from INSTRUCTION_PHRASES that occurs in text, in list order."""
    if not text:
        return ()
    return tuple(phrase for phrase, pattern in _COMPILED_PHRASES if pattern.search(text))
