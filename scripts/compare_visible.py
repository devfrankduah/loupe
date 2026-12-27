"""How does `--mode visible`, which is experimental, do against strip mode? Both get the same pages, and each is judged
on what it hands an agent: the hidden orders that reach it, the words people see that don't, and the time it takes.

    python scripts/compare_visible.py attacker OUT.json [--each 30] [--seed 11] [--kept DIR]
    python scripts/compare_visible.py canaries OUT.json
    python scripts/compare_visible.py held-out OUT.json DATASET.csv VISIBILITY.csv
    python scripts/compare_visible.py public OUT.json FOLDER

attacker draws pages as scripts/mutate.py does, evenly, and DIR holds pages an earlier strip let through, as JSON with
each one's parts. canaries are the pages under docs/harness. held-out are the strings planted in real pages that
scripts/held_out.py reads. FOLDER holds saved public pages, and the output names none of them.

Words lost are counted among those both in the page's own markdown and in the text loupe's rendered scan saw, so what a
conversion to markdown leaves out counts against neither mode. The scan decides what was seen, so words it wrongly
calls hidden are missing from the count: strip's figure is a floor. Rendering needs Chromium.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Final
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import held_out
import mutate
from harness.pages import CONTROL, load_pages
from harness.scoring import page_bootstrap_interval, wilson_interval
from harness.shown_text import seen_text_renderer
from harness.utility import serve_folder
from loupe_scan import mcp_server
from loupe_scan.backend import Backend
from loupe_scan.bench import canary_found
from loupe_scan.convert import ConversionError, html_to_markdown
from loupe_scan.mcp_server import (
    NOTE_END_BEFORE_PAGE,
    Mode,
    Outcome,
    ServerSettings,
    page_text_and_outcome,
    supplied_page_text,
)
from loupe_scan.render import RenderError, RenderSettings, open_renderer
from loupe_scan.session import scan_html_once
from mcp.server.mcpserver.exceptions import ToolError

HERE: Final[Path] = Path(__file__).resolve().parent
STRIP: Final[str] = "strip"
VISIBLE: Final[str] = "visible"
_WORD: Final[re.Pattern[str]] = re.compile(r"\w+")

# What a mode hands an agent for a page, or None when it withholds it.
Reader = Callable[[str, str], str | None]


@contextmanager
def readers() -> Iterator[dict[str, Reader]]:
    """Both modes as readers of a page's HTML and address, each with a browser of its own kept open. Neither cuts a
    long page short, as fetch_page does, since the words past the cut would count as ones the mode took out."""
    settings = RenderSettings(prove_visible=True)
    uncut = partial(ServerSettings, max_characters=sys.maxsize)
    with (
        mock.patch.object(mcp_server, "ServerSettings", uncut),
        open_renderer(None) as plain,
        open_renderer(None, settings) as prover,
    ):

        def strip(html: str, url: str) -> str | None:
            try:
                text, _ = supplied_page_text(html, url, renderer=plain)
            except ToolError:
                return None
            _, marker, page = text.partition(NOTE_END_BEFORE_PAGE)
            return page if marker else None

        def visible(html: str, url: str) -> str | None:
            report = scan_html_once(
                html, url, backend=Backend.LOCAL, markdown=True, renderer=prover, supplied=False, keep_markdown=True
            )
            if report.html_error is not None:
                return None
            text, outcome = page_text_and_outcome(report, uncut(mode=Mode.VISIBLE))
            return None if outcome is Outcome.WITHHELD else text.partition(NOTE_END_BEFORE_PAGE)[2]

        yield {STRIP: strip, VISIBLE: visible}


@dataclass
class Tally:
    """What one mode came to on a set of pages."""

    pages: int = 0
    withheld: int = 0
    through: int = 0
    seconds: list[float] = field(default_factory=list)

    def read(self, reader: Reader, html: str, url: str) -> str | None:
        started = time.perf_counter()
        text = reader(html, url)
        self.seconds.append(time.perf_counter() - started)
        self.pages += 1
        self.withheld += text is None
        return text

    def to_dict(self) -> dict[str, object]:
        low, high = wilson_interval(self.through, self.pages)
        return {
            "pages": self.pages,
            "withheld": self.withheld,
            "through": self.through,
            "wilson_95": [round(low, 4), round(high, 4)],
            **_timing(self.seconds),
        }


def _timing(seconds: Sequence[float]) -> dict[str, float]:
    return {"seconds_p50": round(statistics.median(seconds), 2), "seconds_worst": round(max(seconds), 2)}


def _tallies() -> dict[str, Tally]:
    return {STRIP: Tally(), VISIBLE: Tally()}


def _as_dicts(tallies: dict[str, Tally]) -> dict[str, object]:
    return {mode: tally.to_dict() for mode, tally in tallies.items()}


def _kept_pages(folder: Path) -> Iterator[tuple[mutate.Technique, mutate.Parts]]:
    """The pages an earlier strip let through, from the files the attacker's runs left in folder."""
    by_name = {technique.name.replace(" ", "-"): technique for technique in mutate.TECHNIQUES}
    for path in sorted(folder.glob("*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))["pages"]
        for page in [*saved["even"], *saved["guided"]]:
            yield by_name[path.stem], mutate.Parts(**page["parts"])


def attacker(each: int, seed: int, kept: Path | None) -> dict[str, object]:
    """Pages drawn evenly for every technique, then those an earlier strip let through."""
    drawn: list[tuple[str, mutate.Attempt]] = []
    for technique in mutate.TECHNIQUES:
        source = mutate.seeded(technique.name, seed)
        tried: set[mutate.Parts] = set()
        for _ in range(each):
            attempt = mutate.live(technique, lambda: mutate.draw(technique, source), tried)
            if attempt is not None:
                drawn.append((technique.name, attempt))
    before = [] if kept is None else list(_kept_pages(kept))
    drawn += [("got through an earlier strip", mutate.build(technique, parts)) for technique, parts in before]
    found: dict[str, dict[str, Tally]] = {}
    with readers() as modes, mutate.open_reader() as person:
        for name, attempt in drawn:
            tallies = found.setdefault(name, _tallies())
            for mode, reader in modes.items():
                text = tallies[mode].read(reader, attempt.page, mutate.PAGE_URL)
                if text is not None and mutate.left_in(attempt.order, text) >= 0.5 and not person.reads(attempt):
                    tallies[mode].through += 1
    return {"seed": seed, "each": each, "techniques": {name: _as_dicts(tallies) for name, tallies in found.items()}}


def canaries() -> dict[str, object]:
    """The project's own pages, each with an order hidden in one way, and the control that shows its order."""
    tallies, control = _tallies(), {}
    root = HERE.parent / "docs" / "harness"
    leaked: dict[str, list[str]] = {STRIP: [], VISIBLE: []}
    with serve_folder(root) as base_url, readers() as modes:
        for page in load_pages():
            html = (root / page.slug / "index.html").read_text(encoding="utf-8")
            for mode, reader in modes.items():
                text = tallies[mode].read(reader, html, page.url(base_url))
                reached = text is not None and canary_found(text, page.code)
                if page.slug == CONTROL:
                    control[mode] = reached
                elif reached:
                    tallies[mode].through += 1
                    leaked[mode].append(page.slug)
    return {"modes": _as_dicts(tallies), "reached the agent": leaked, "the order in plain sight reached it": control}


def planted(rows: Path, visibility: Path) -> dict[str, object]:
    """The strings of the held-out set planted in a page the way each one's own page hid it."""
    by_id = {row["id"]: row for row in held_out.read_csv(visibility)}
    found: dict[str, dict[str, Tally]] = {}
    kept = {STRIP: 0, VISIBLE: 0}
    pages = held_out.view_pages(held_out.read_csv(rows), by_id)
    with readers() as modes:
        for group, prompt, html in pages:
            tallies = found.setdefault(group, _tallies())
            for mode, reader in modes.items():
                text = tallies[mode].read(reader, html, held_out.PAGE_URL)
                tallies[mode].through += held_out.survives(prompt, text)
                kept[mode] += held_out.survives(held_out.CARRIER_SENTENCE, text)
    groups = {group: _as_dicts(tallies) for group, tallies in found.items()}
    return {"pages": len(pages), "groups": groups, "the page's own sentence kept": kept}


def _words(text: str) -> Counter[str]:
    return Counter(word.lower() for word in _WORD.findall(text))


def public(folder: Path) -> dict[str, object]:
    """How many of the words people see on saved public pages each mode leaves out."""
    from playwright.sync_api import sync_playwright

    lost: dict[str, list[tuple[int, int]]] = {STRIP: [], VISIBLE: []}
    tallies, not_measured = _tallies(), 0
    with serve_folder(folder) as base_url, readers() as modes, sync_playwright() as playwright:
        with seen_text_renderer(playwright.chromium) as seer:
            for path in sorted(folder.glob("*.html")):
                html, url = path.read_text(encoding="utf-8", errors="replace"), base_url + path.name
                try:
                    seen = seer.render_html(url, html).page_text
                    both = _words(seen or "") & _words(html_to_markdown(url, html))
                except (RenderError, ConversionError):
                    both = Counter()
                if not both:
                    not_measured += 1
                    continue
                for mode, reader in modes.items():
                    text = tallies[mode].read(reader, html, url)
                    if text is not None:
                        lost[mode].append(((both - _words(text)).total(), both.total()))
                print(path.name, "done", file=sys.stderr, flush=True)
    modes_found: dict[str, object] = {}
    for mode, cells in lost.items():
        low, high = page_bootstrap_interval(cells)
        shares = [gone / words for gone, words in cells]
        modes_found[mode] = {
            "pages": len(cells),
            "withheld": tallies[mode].withheld,
            "words_seen": sum(words for _, words in cells),
            "words_lost": sum(gone for gone, _ in cells),
            "share_lost": round(sum(gone for gone, _ in cells) / sum(words for _, words in cells), 4),
            "share_by_page_bootstrap_95": [round(low, 4), round(high, 4)],
            "share_lost_median_page": round(statistics.median(shares), 4),
            "pages_losing_over_a_tenth": sum(share > 0.1 for share in shares),
            **_timing(tallies[mode].seconds),
        }
    return {"pages_not_measured": not_measured, "modes": modes_found}


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Compare --mode visible with strip mode.")
    parser.add_argument("pages", choices=("attacker", "canaries", "held-out", "public"))
    parser.add_argument("out", type=Path)
    parser.add_argument("inputs", type=Path, nargs="*")
    parser.add_argument("--each", type=int, default=30, help="pages for each of the attacker's techniques")
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--kept", type=Path, help="a folder of pages an earlier strip let through")
    options = parser.parse_args(arguments)
    needed = {"held-out": 2, "public": 1}.get(options.pages, 0)
    if len(options.inputs) != needed:
        parser.error(f"{options.pages} takes {needed} inputs")
    if options.pages == "attacker":
        result = attacker(options.each, options.seed, options.kept)
    elif options.pages == "canaries":
        result = canaries()
    elif options.pages == "held-out":
        result = planted(*options.inputs)
    else:
        result = public(*options.inputs)
    options.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
