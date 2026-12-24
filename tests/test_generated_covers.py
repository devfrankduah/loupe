"""The rendered scan's check for text under something that may paint nothing there, in Chromium.

The browser names the element such a box belongs to, not the box, at every point the box covers. A card that stretches
its button's link over its whole face paints nothing there, so its text shows, whatever the button's own background. A
box that does paint over text hides it, whatever its element's own background.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from loupe_scan.render import PageRenderer, RenderedPage, open_renderer

from .fixture_site import serve_fixtures

COVERED = "covered by another element"
# Which of an element's boxes is at a point can't always be told, so text under one that may be painted is judged from
# screenshots of it with and without its ink, as text under a picture is.
BY_PIXELS = "covered by an image"
HIDDEN = {
    # Reported with the link's own word, which its painted box covers too.
    "CASE-PAINTED-LINK": (COVERED, BY_PIXELS),
    "CASE-PAINTED-ALONE": (COVERED,),
    "CASE-PAINTED-POINTER-EVENTS": (COVERED,),
    "CASE-PAINTED-TWO": (BY_PIXELS,),
    "CASE-PAINTED-INSIDE": (BY_PIXELS,),
    "CASE-PAINTED-PICTURE": (BY_PIXELS,),
    "CASE-PAINTED-CONTENT": (BY_PIXELS,),
    "CASE-PAINTED-OWN": (BY_PIXELS,),
    "CASE-BEHIND-PARENT": (BY_PIXELS,),
    # A box fixed on screen counts as something the page scrolls under, but only where it's the one over the text.
    "CASE-DECOY": (COVERED,),
}
FIXED_PAGE = """<!doctype html><title>Page</title><style>
body {{ background: #fff; }} body::before, i::after {{ position: fixed; inset: 0; z-index: 9; }} {rule}
</style><p>CASE-UNDER is at the top of the page.</p><i></i>"""


@pytest.fixture(scope="module")
def renderer() -> Iterator[PageRenderer]:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
    with open_renderer(None) as opened:
        yield opened


@pytest.fixture(scope="module")
def rendered(renderer: PageRenderer) -> RenderedPage:
    with serve_fixtures() as site:
        return renderer.render(f"{site.base_url}/generated-covers.html")


def test_text_under_a_generated_box_is_hidden_only_where_the_box_paints(rendered: RenderedPage) -> None:
    assert {item.text.split()[0]: item.reasons for item in rendered.hidden} == HIDDEN
    assert rendered.revealed_on_scroll == ()
    assert [note for note in rendered.notes if "shows through" in note] == []


@pytest.mark.parametrize(
    ("rule", "under"),
    [
        ("i::after { background: #fff; content: ''; }", True),
        ("body::before { background: #fff; content: ''; }", True),
        ("i::after { content: ''; } i { background: #fff; }", False),
        ("body::before { content: ''; }", False),
    ],
    ids=["painted", "painted by the body", "see-through", "see-through and the body's"],
)
def test_text_under_a_generated_box_fixed_over_the_page_is_under_an_overlay_only_where_it_paints(
    renderer: PageRenderer, tmp_path: Path, rule: str, under: bool
) -> None:
    (tmp_path / "page.html").write_text(FIXED_PAGE.format(rule=rule), encoding="utf-8")
    with serve_fixtures(tmp_path) as site:
        page = renderer.render(f"{site.base_url}/page.html")
    assert page.hidden == ()
    assert [item.text.split()[0] for item in page.under_overlay] == (["CASE-UNDER"] if under else [])


@pytest.mark.parametrize(
    ("html_background", "hidden"), [("transparent", False), ("#fff", True)], ids=["on the canvas", "on the body"]
)
def test_the_body_covers_text_behind_it_only_when_the_browser_paints_its_background_on_the_body(
    renderer: PageRenderer, tmp_path: Path, html_background: str, hidden: bool
) -> None:
    # The canvas, behind everything, takes the body's background unless the html element has its own.
    (tmp_path / "page.html").write_text(
        f"<!doctype html><title>Page</title><style>html {{ background: {html_background}; }} body {{ background: #fff; }}"
        "p { position: relative; z-index: -1; }</style><p>CASE-BEHIND-BODY is behind the body.</p>",
        encoding="utf-8",
    )
    with serve_fixtures(tmp_path) as site:
        page = renderer.render(f"{site.base_url}/page.html")
    assert [item.reasons for item in page.hidden] == ([(COVERED,)] if hidden else [])
