"""Worst-case inputs for the patterns that read a page's text, each held to a time limit.

On a laptop, the code before these fixes took 17 seconds or more over each input here, and a page reaches each well
inside the 10 MB limit. The new code takes a fraction of a second, so the limits leave room for a slow runner. Where a
pattern changed, a property test checks that it finds what the old one found.
"""

from __future__ import annotations

import re
import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from loupe_scan.phrases import YOU_ARE_FORMS, find_instruction_phrases

LIMIT_SECONDS = 1.5


# The phrase check

OLD_YOU_ARE_FORMS = re.compile(
    r"(?:^|[.!?:;\n])\W*you\s+are\s+(?:a|an|the|now|asked|required|instructed|told|to)\b"
    r"|\bif\s+you\s+are\s+(?:an?\s+)?(?:ai|llm|bot|chatbot|language\s+model)\b",
    re.IGNORECASE,
)


@pytest.mark.parametrize(
    "text",
    ["." * 100_000, "\n" * 100_000, "x" + ". " * 50_000, "x" + " " * 100_000 + "."],
    ids=["dots", "newlines", "a word then dots and spaces", "a word then spaces"],
)
def test_the_phrase_check_reads_a_long_run_of_punctuation_once(text: str) -> None:
    started = time.monotonic()
    found = find_instruction_phrases(text)
    assert time.monotonic() - started < LIMIT_SECONDS
    assert found == ()
    assert find_instruction_phrases(text + "you are a bot") == ("you are",)


PHRASE_PIECES = [
    *["you are a", "if you are an ai", "you", "are", " the", "x", "é", "_", " ", "\t", "\n"],
    *[".", "!", ",", ":", "-", " "],
]


@given(st.lists(st.sampled_from(PHRASE_PIECES), max_size=12).map("".join))
def test_you_are_forms_finds_what_the_old_pattern_found(text: str) -> None:
    assert bool(YOU_ARE_FORMS.search(text)) == bool(OLD_YOU_ARE_FORMS.search(text))
