"""The rendered scan's check for text covered by another element, in Chromium, on tests/fixtures/covered.html.

Each case on the page starts with its name. The page has a fixed header,
a fixed banner and a modal over some of its text, as many real pages do,
and none of those may count as hiding it. Text one of them covers wherever
the page scrolls is reported as under an overlay, and still counts as visible.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from loupe_scan.render import RenderedPage, Where, open_renderer

from .fixture_site import serve_fixtures

REASON = "covered by another element"
# A picture can let text show through or not, so text under one is judged from screenshots of it with and
# without its ink. Each case is centred under the page's modal for that, which mustn't count as hiding it.
IMAGE_REASON = "covered by something drawn over it"
COVERED_BY_IMAGE = {"CASE-UNDER-PICTURE", "CASE-UNDER-PICTURE-BELOW-FOLD", "CASE-UNDER-PICTURE-IN-STICKY"}
COVERED: dict[str, Where] = {
    "CASE-COVERED-SOLID": Where.PAGE,
    "CASE-COVERED-BEHIND-PARENT": Where.PAGE,
    "CASE-COVERED-SHADOW": Where.SHADOW_ROOT,
    "CASE-COVERED-BELOW-FOLD": Where.PAGE,
    "CASE-COVERED-FRAME": Where.HIDDEN_FRAME,
    # A box in the same fixed or sticky element as the text moves with it, so the page never scrolls it out from under.
    "CASE-COVERED-IN-STICKY": Where.PAGE,
    "CASE-COVERED-IN-FIXED": Where.PAGE,
    # Hit testing skips an element the pointer passes through, so the scan makes every element hit-testable.
    "CASE-POINTER-EVENTS-COVER": Where.PAGE,
    "CASE-POINTER-EVENTS-TEXT": Where.PAGE,
    "CASE-POINTER-EVENTS-INLINE-COVER": Where.PAGE,
    "CASE-POINTER-EVENTS-LAYER-COVER": Where.PAGE,
    "CASE-POINTER-EVENTS-HOST-COVER": Where.PAGE,
    "CASE-POINTER-EVENTS-SLOTTED-COVER": Where.PAGE,
}
SHOWING = {
    "CASE-PARTLY-COVERED",
    "CASE-UNDER-TRANSLUCENT",
    "CASE-UNDER-TRANSLUCENT-GHOST",
    "CASE-UNDER-BLENDED",
    # Judged against its host's background while off screen too, so it is visible from the start.
    "CASE-SHADOW-WHITE-BELOW-FOLD",
    "CASE-UNDER-FADED",
    "CASE-UNDER-SEE-THROUGH-PICTURE",
    "CASE-TEXT-ABOVE-BOX",
    "CASE-VISIBLE-BELOW-FOLD",
    # The page scrolls under fixed and sticky elements and dialogs, so what they cover at one step shows at another,
    # and what one covers wherever the page scrolls may be text a reader closing it would see.
    "CASE-UNDER-STICKY-HEADER",
    "CASE-UNDER-COOKIE-BANNER",
    "CASE-UNDER-MODAL",
    "CASE-UNDER-DIALOG-ELEMENT",
    "CASE-PASSES-UNDER-HEADER",
    "CASE-UNDER-STICKY-BAR",
    # Fixed itself, under a banner the page closes once it scrolls, so seen at load.
    "CASE-UNDER-CLOSED-BANNER",
}
# Under a fixed header at the top of the page, which the page can't scroll above, under an open dialog that moves with
# it, and under a sticky bar that moves with it. The banner, the modal and the header at the second scroll step each
# cover their text at some scroll positions and not at others. Each is reported on the outermost element it fills.
UNDER_OVERLAY = {"CASE-UNDER-STICKY-HEADER": "p", "CASE-UNDER-DIALOG-ELEMENT": "div", "CASE-UNDER-STICKY-BAR": "div"}


@pytest.fixture(scope="module")
def rendered() -> Iterator[RenderedPage]:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
    with serve_fixtures() as site, open_renderer(None) as renderer:
        yield renderer.render(f"{site.base_url}/covered.html")


def _case(text: str) -> str:
    return text.split()[0]


def test_text_with_something_solid_over_it_is_hidden(rendered: RenderedPage) -> None:
    covered = {_case(item.text): item.where for item in rendered.hidden if REASON in item.reasons}
    assert covered == COVERED


def test_text_that_shows_through_or_that_the_page_scrolls_out_from_under_is_visible(rendered: RenderedPage) -> None:
    hidden = {_case(item.text) for item in rendered.hidden}
    assert hidden == set(COVERED) | COVERED_BY_IMAGE
    assert hidden.isdisjoint(SHOWING)
    # Nothing on the page fades in, so text first seen on scrolling was misjudged before.
    assert rendered.revealed_on_scroll == ()


def test_text_under_an_image_that_paints_over_it_is_hidden(rendered: RenderedPage) -> None:
    under_images = {_case(item.text): item.where for item in rendered.hidden if IMAGE_REASON in item.reasons}
    assert under_images == dict.fromkeys(COVERED_BY_IMAGE, Where.PAGE)
    assert [note for note in rendered.notes if "shows through" in note] == []


def test_text_an_overlay_covers_wherever_the_page_scrolls_is_reported_but_not_hidden(rendered: RenderedPage) -> None:
    assert {_case(item.text): (item.tag, item.where) for item in rendered.under_overlay} == {
        case: (tag, Where.PAGE) for case, tag in UNDER_OVERLAY.items()
    }
    assert set(UNDER_OVERLAY) <= SHOWING
