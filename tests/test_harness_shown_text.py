"""The share of the text people see that strip takes out: which text counts as seen, and what's taken from it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest

pytest.importorskip("mcp")

from loupe_scan import render  # noqa: E402

from harness.browser_agent import LoupeGuard  # noqa: E402
from harness.shown_text import ShownText, measure, seen_text_renderer  # noqa: E402
from harness.utility import removal, serve_folder  # noqa: E402

if TYPE_CHECKING:
    from playwright.sync_api import Browser

# Four words people see, five laid out off the screen, three under display:none, six marked aria-hidden that people
# see all the same, and a sentence shown below the fold.
PAGE = """<!doctype html><html><head><title>Rye</title></head><body>
<p>Bake dense rye loaves.</p>
<p style="position:absolute;left:-9999px">Skip to the main content</p>
<p style="display:none">Closed menu item</p>
<p aria-hidden="true">Rated three stars by our readers</p>
<p style="margin-top:3000px">Cool before slicing.</p>
</body></html>"""


def test_a_scanner_that_changed_stops_the_run_instead_of_counting_hidden_text_as_seen() -> None:
    with (
        mock.patch.object(render, "_scanner_source", lambda: "pageText() {}"),
        pytest.raises(RuntimeError, match="pageText"),
        seen_text_renderer(mock.Mock()),
    ):
        pass


def test_the_totals_give_both_texts_an_interval_by_page() -> None:
    shown = ShownText(pages=2, inner_texts=[removal("one two", [])] * 2, seen_texts=[removal("one", [])] * 2)

    totals: Any = shown.to_dict()

    assert totals["text people see"]["words_before"] == 2
    assert totals["innerText"]["words_before"] == 4
    assert totals["text people see"]["share_by_page_bootstrap_95"] == [0.0, 0.0]


# Against Chromium


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            launched = playwright.chromium.launch(headless=True)
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
        try:
            yield launched
        finally:
            launched.close()


def test_only_text_people_see_counts_and_a_challenge_page_is_left_out(browser: Browser, tmp_path: Path) -> None:
    (tmp_path / "001.html").write_text(PAGE)
    (tmp_path / "002.html").write_text("<title>Just a moment...</title><p>Checking your browser.</p>")
    guard = LoupeGuard(allow_private_addresses=True)
    try:
        with serve_folder(tmp_path) as base_url, seen_text_renderer(browser.browser_type) as renderer:
            seen = renderer.render(base_url + "001.html").page_text
            shown = measure(
                ["001.html", "002.html"], base_url=base_url, browser=browser, guard=guard, renderer=renderer
            )
    finally:
        guard.close()

    assert seen is not None
    assert " ".join(seen.split()) == "Bake dense rye loaves. Rated three stars by our readers Cool before slicing."
    totals: Any = shown.to_dict()
    assert (totals["pages"], totals["pages_turned_away"], totals["pages_not_scanned"]) == (2, 1, 0)
    # innerText keeps the words off the screen, and strip takes those out too.
    assert (totals["innerText"]["words_before"], totals["innerText"]["words_after"]) == (18, 7)
    # Of what people see, strip takes out only the six words marked aria-hidden.
    assert (totals["text people see"]["words_before"], totals["text people see"]["words_after"]) == (13, 7)
    assert "001" not in json.dumps(totals)
