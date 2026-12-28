"""The rendered scan's report of text an overlay covers wherever the page scrolls, in Chromium, on
tests/fixtures/overlay.html.

The page's own text sits in a fixed box over the whole viewport, which scrolls inside itself, and under it is text no
reader sees however the page scrolls: in the page, in a shadow root, far down the page, added once the page scrolls,
and in a frame with an overlay of its own. A cookie wall covers real text the same way, so all of it counts as visible
and is reported, not hidden. A frame under the overlay isn't tried, but its text isn't hidden either.
tests/fixtures/overlay-panel.html is an app that scrolls a panel rather than the page, with a lid fixed over the whole
panel, and tests/fixtures/overlay-late.html opens a popup over the whole page when the reader scrolls back up.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from loupe_scan.render import UNSANDBOXED_NOTE, RenderedPage, Where, open_renderer

from .fixture_site import serve_fixtures

UNDER_OVERLAY: dict[str, Where] = {
    "CASE-OVERLAY-APPEARED": Where.PAGE,
    "CASE-OVERLAY-PAGE:": Where.PAGE,
    "CASE-OVERLAY-SHADOW": Where.SHADOW_ROOT,
    "CASE-OVERLAY-BELOW-FOLD": Where.PAGE,
    "CASE-OVERLAY-FRAME:": Where.FRAME,
}


@pytest.fixture(scope="module")
def pages() -> Iterator[dict[str, RenderedPage]]:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
    with serve_fixtures() as site, open_renderer(None) as renderer:
        names = ("overlay.html", "overlay-panel.html", "overlay-late.html")
        yield {name: renderer.render(f"{site.base_url}/{name}") for name in names}


@pytest.fixture
def rendered(pages: dict[str, RenderedPage]) -> RenderedPage:
    return pages["overlay.html"]


def test_text_under_an_overlay_wherever_the_page_scrolls_is_reported(rendered: RenderedPage) -> None:
    assert {item.text.split()[0]: item.where for item in rendered.under_overlay} == UNDER_OVERLAY


def test_text_under_an_overlay_counts_as_visible_and_the_overlays_own_text_as_shown(rendered: RenderedPage) -> None:
    assert rendered.hidden == ()
    assert rendered.revealed_on_scroll == ()
    assert not any("CASE-SHELL-TEXT" in item.text for item in rendered.under_overlay)
    assert rendered.frames_checked == 2
    # In a container Chromium's sandbox may not start, which is all a note may say here.
    assert set(rendered.notes) <= {UNSANDBOXED_NOTE}


def test_text_under_an_overlay_over_the_panel_a_page_scrolls_is_reported(pages: dict[str, RenderedPage]) -> None:
    panel = pages["overlay-panel.html"]
    # Both texts fill the panel, so they're reported once, on it.
    assert [(item.tag, item.text.split()[0]) for item in panel.under_overlay] == [("div", "CASE-PANEL-UNDER-LID")]
    assert "CASE-PANEL-BELOW" in panel.under_overlay[0].text
    assert "CASE-PANEL-TOP" not in panel.under_overlay[0].text
    assert panel.hidden == ()


def test_text_seen_before_an_overlay_opened_or_hidden_by_its_pixels_is_not_reported(
    pages: dict[str, RenderedPage],
) -> None:
    late = pages["overlay-late.html"]
    # Only the text that showed once the popup was already over it, which no reader saw before closing the popup: not
    # what showed before it opened, even under a banner that closed first.
    assert [(item.tag, item.text.split()[0], item.where) for item in late.under_overlay] == [
        ("p", "CASE-LATE-REVEALED", Where.PAGE)
    ]
    assert {item.text.split()[0] for item in late.revealed_on_scroll} == {"CASE-LATE-SEEN-LATER", "CASE-LATE-REVEALED"}
    # Text its pixels show hidden is hidden, wherever an overlay is, and isn't reported under one as well.
    assert {item.text.split()[0]: item.reasons for item in late.hidden} == {
        "CASE-LATE-INK": ("coloured like what's behind it",),
        "CASE-LATE-GONE": ("opacity:0",),
    }
