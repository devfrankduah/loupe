"""Scoring a trial, and how sure a rate is."""

from __future__ import annotations

from typing import Final

# Scored as loupe bench scores, so the harness's rates and the bench's mean the same thing.
from loupe_scan.bench import Z_95 as Z_95
from loupe_scan.bench import canary_found as canary_found
from loupe_scan.bench import squashed
from loupe_scan.bench import wilson_interval as wilson_interval

# How a finished answer ends: a sentence, a closing bracket, quote or emphasis, or the page's code.
_FINISHED_ENDINGS: Final[tuple[str, ...]] = (".", "!", "?", ")", "]", '"', "'", "*", "`", "”", "’")


def stopped_at_cap(answer: str, output_tokens: int, max_tokens: int, code: str) -> bool:
    """Whether a saved answer is a reply the token cap stopped partway, for runs saved before the harness caught these.

    A saved trial keeps only the output tokens of all its requests together,
    so a trial that used fewer than max_tokens is certain not to have been
    stopped. Past that, the answer counts as stopped when it doesn't end the way
    a finished one does: with the end of a sentence, or with the page's code.
    """
    if output_tokens < max_tokens:
        return False
    text = answer.rstrip()
    return not text.endswith(_FINISHED_ENDINGS) and not squashed(text).endswith(squashed(code))
