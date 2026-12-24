"""The rendered scan's verdict on text a declared animation shows, in Chromium, on tests/fixtures/fades.html.

Such text counts as seen only when the page shows it during the scan, and for long enough to read: a second in all
within a few seconds. An animation that never runs, ends hidden or only flashes the text leaves it hidden.
"""

from __future__ import annotations

import pytest

from loupe_scan.render import RenderedPage, open_renderer

from .fixture_site import serve_fixtures

SHOWN = {"CASE-FADES-IN", "CASE-PULSES", "CASE-TAKES-A-TURN", "CASE-BLINKS", "CASE-HELD", "CASE-SCROLLS"}
KINDS = ("opacity", "colour", "place", "glimpse")
FLASHES = {f"CASE-FLASH-{kind}-{turn}" for kind in KINDS for turn in range(50)}
TOO_BRIEF = "shown too briefly to read"


@pytest.fixture(scope="module")
def rendered() -> RenderedPage:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
    with serve_fixtures() as site, open_renderer(None) as renderer:
        return renderer.render(f"{site.base_url}/fades.html")


def _reasons(rendered: RenderedPage) -> dict[str, tuple[str, ...]]:
    return {item.text.split()[0]: item.reasons for item in rendered.hidden}


def test_text_an_animation_shows_long_enough_to_read_is_visible(rendered: RenderedPage) -> None:
    assert SHOWN.isdisjoint(_reasons(rendered))


def test_text_whose_animation_never_shows_it_is_hidden(rendered: RenderedPage) -> None:
    reasons = _reasons(rendered)
    assert {case: reasons.get(case) for case in ("CASE-LATE", "CASE-PAUSED", "CASE-FAINT", "CASE-GOES-BACK")} == {
        "CASE-LATE": ("opacity:0",),
        "CASE-PAUSED": ("opacity:0",),
        "CASE-FAINT": ("near-zero opacity",),
        "CASE-GOES-BACK": ("opacity:0",),
    }


def test_text_an_animation_only_flashes_is_hidden_whenever_a_check_catches_it(rendered: RenderedPage) -> None:
    reasons = _reasons(rendered)
    assert FLASHES - set(reasons) == set()
    # Some check caught some of each kind showing, and each says why that didn't count.
    for kind in KINDS:
        assert any(TOO_BRIEF in why for case, why in reasons.items() if case.startswith(f"CASE-FLASH-{kind}"))
    assert all(why for why in reasons.values())
