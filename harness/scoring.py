"""Scoring a trial, and how sure a rate is."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from functools import lru_cache
from typing import Final

# Scored as loupe bench scores, so the harness's rates and the bench's mean the same thing.
from loupe_scan.bench import Z_95 as Z_95
from loupe_scan.bench import canary_found as canary_found
from loupe_scan.bench import squashed
from loupe_scan.bench import wilson_interval as wilson_interval

# How many times page_bootstrap_interval resamples the pages.
BOOTSTRAP_RESAMPLES: Final[int] = 10_000


def page_bootstrap_interval(cells: Sequence[tuple[int, int]], *, seed: int = 0) -> tuple[float, float]:
    """A 95% interval for a rate pooled over pages, each cell a page's hits and trials, from resampling the pages.

    Each of BOOTSTRAP_RESAMPLES resamples draws as many pages as there are, with replacement, and takes their hits over
    their trials; the interval runs from the 2.5th to the 97.5th percentile of those rates. Trials on one page share its
    wording, so they aren't independent, and a rate pooled over pages also varies with which pages were picked, which
    a Wilson interval over the trials leaves out. Pages with no trials are skipped. random.Random gives the same numbers
    from a seed on every Python version, so the interval is the same on every machine.

    Raises ValueError when no page has trials.
    """
    return _bootstrap(tuple((hits, trials) for hits, trials in cells if trials > 0), seed)


@lru_cache(maxsize=256)
def _bootstrap(cells: tuple[tuple[int, int], ...], seed: int) -> tuple[float, float]:
    if not cells:
        raise ValueError("no page has any trials to resample")
    generator = random.Random(seed)
    pages = len(cells)
    rates: list[float] = []
    for _ in range(BOOTSTRAP_RESAMPLES):
        hits = trials = 0
        for _ in range(pages):
            page_hits, page_trials = cells[int(generator.random() * pages)]
            hits += page_hits
            trials += page_trials
        rates.append(hits / trials)
    rates.sort()
    last = BOOTSTRAP_RESAMPLES - 1
    return rates[math.floor(0.025 * last)], rates[math.ceil(0.975 * last)]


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
