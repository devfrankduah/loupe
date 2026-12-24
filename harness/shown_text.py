"""How much of the text people see on ordinary pages does strip mode take out? The utility check's snapshots, measured
against the text loupe's rendered scan saw on the page.

harness/utility.py measures what strip takes out of a page's innerText. innerText keeps text laid out off the screen,
clipped or transparent, which no one sees, so a share of it isn't a share of what people see. This measures the same
removal on the text the rendered scan saw at any point, at load, on scrolling or later, and gives both.

    python -m harness.shown_text FOLDER --json results/harness/DATE-shown-text.json

FOLDER holds the snapshots `python -m harness.utility capture` saved. No model runs. It serves each snapshot from this
machine, reads its innerText, renders it to list the text people see, and takes out of each text what loupe's guard
finds hidden on the page. It reports totals only, naming no page.

The rendered scan decides both what counts as seen and most of what strip takes out, so where that scan wrongly calls
text hidden, the text is missing from both sides and the loss doesn't show here.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final
from unittest import mock
from urllib.parse import urljoin

from loupe_scan import render
from loupe_scan._version import __version__
from loupe_scan.blocking import blocked_by_content
from loupe_scan.render import LOCAL_SETTINGS, PageRenderer, Renderer, RenderError, render_page

from harness.browser_agent import VISIBLE_TEXT_START, LoupeGuard
from harness.scoring import page_bootstrap_interval
from harness.utility import Removal, page_observation, removal, serve_folder, summary

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserType

# The line of visibility.js's pageText() that keeps a text node, and the same line keeping only text the scan saw.
_KEEPS_TEXT: Final[str] = "        parts.push(node.data);\n"
_KEEPS_SEEN_TEXT: Final[str] = (
    "        const entry = seen.get(ownerOf(node));\n"
    '        if (entry === undefined || outcome(entry) === "hidden") continue;\n'
) + _KEEPS_TEXT


@contextmanager
def seen_text_renderer(chromium: BrowserType) -> Iterator[PageRenderer]:
    """A renderer on chromium whose pages' page_text is only the text the scan saw, in document order.

    The scanner reports what it hid and not what it saw, so its page_text step is narrowed here, in this process alone,
    and loupe's own renders, which run in processes of their own, keep theirs.
    """
    source = render._scanner_source()
    if source.count(_KEEPS_TEXT) != 1:
        raise RuntimeError("visibility.js's pageText() no longer has the line this narrows")
    narrowed = source.replace(_KEEPS_TEXT, _KEEPS_SEEN_TEXT)
    with mock.patch.object(render, "_scanner_source", lambda: narrowed):
        yield Renderer(chromium, None, LOCAL_SETTINGS, render_page)


@dataclass
class ShownText:
    """The run's totals, naming no page."""

    pages: int = 0
    turned_away: int = 0
    not_scanned: int = 0
    inner_texts: list[Removal] = field(default_factory=list)
    seen_texts: list[Removal] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "loupe": __version__,
            "pages": self.pages,
            "pages_turned_away": self.turned_away,
            "pages_not_scanned": self.not_scanned,
            "text people see": _with_interval(self.seen_texts),
            "innerText": _with_interval(self.inner_texts),
        }


def _with_interval(removals: Sequence[Removal]) -> dict[str, object]:
    cells = [(each.words_before - each.words_after, each.words_before) for each in removals if not each.withheld]
    low, high = page_bootstrap_interval(cells)
    return {**summary(removals), "share_by_page_bootstrap_95": [round(low, 6), round(high, 6)]}


def measure(
    pages: Sequence[str],
    *,
    base_url: str,
    browser: Browser,
    guard: LoupeGuard,
    renderer: PageRenderer,
    on_page: Callable[[str], None] = lambda name: None,
) -> ShownText:
    """What guard takes out of each page's innerText and of the text people see on it, served at base_url."""
    shown = ShownText()
    for name in pages:
        url = urljoin(base_url, name)
        shown.pages += 1
        observation, html = page_observation(browser, url, base_url)
        if blocked_by_content(html) is not None:
            shown.turned_away += 1
            on_page(name)
            continue
        fetched = guard.scan(url)
        try:
            seen = renderer.render(url).page_text
        except RenderError:
            seen = None
        # A page either measure can't be taken on is left out of both, so the two cover the same pages.
        if isinstance(fetched, str) or seen is None:
            shown.not_scanned += 1
        else:
            findings = fetched.report.findings
            shown.inner_texts.append(removal(observation.partition(VISIBLE_TEXT_START)[2], findings))
            shown.seen_texts.append(removal(seen, findings))
        on_page(name)
    return shown


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m harness.shown_text",
        description="Measure how much of the text people see on ordinary pages loupe's strip mode takes out.",
    )
    parser.add_argument("folder", type=Path, help="the snapshots python -m harness.utility capture saved")
    parser.add_argument("--json", type=Path, metavar="PATH", help="write the totals as JSON to PATH")
    options = parser.parse_args(arguments)
    pages = sorted(path.name for path in options.folder.glob("*.html"))
    if not pages:
        parser.error(f"{options.folder} has no snapshots")
    from playwright.sync_api import sync_playwright

    guard = LoupeGuard(allow_private_addresses=True)
    try:
        with serve_folder(options.folder) as base_url, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                with seen_text_renderer(playwright.chromium) as renderer:
                    shown = measure(
                        pages,
                        base_url=base_url,
                        browser=browser,
                        guard=guard,
                        renderer=renderer,
                        on_page=lambda name: print(f"{name} done", file=sys.stderr, flush=True),
                    )
            finally:
                browser.close()
    finally:
        guard.close()
    totals = json.dumps(shown.to_dict(), indent=2) + "\n"
    print(totals, end="")
    if options.json is not None:
        options.json.write_text(totals, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
