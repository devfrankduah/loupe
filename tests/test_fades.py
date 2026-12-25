"""The rendered scan's verdict on text a declared animation shows, in Chromium, on tests/fixtures/fades.html.

Such text counts as seen only when the page shows it during the scan, and for long enough to read: a second in all
within a few seconds. An animation that never runs, ends hidden or only flashes the text leaves it hidden.
"""

from __future__ import annotations

import pytest

from loupe_scan.render import RenderedPage, _IsolatedWorld, _scanner_source, open_renderer

from .fixture_site import serve_fixtures

SHOWN = {"CASE-FADES-IN", "CASE-PULSES", "CASE-TAKES-A-TURN", "CASE-BLINKS", "CASE-HELD", "CASE-SCROLLS"}
KINDS = ("opacity", "colour", "place", "glimpse")
FLASHES = {f"CASE-FLASH-{kind}-{turn}" for kind in KINDS for turn in range(50)}
TOO_BRIEF = "shown too briefly to read"


@pytest.fixture(scope="module")
def rendered(chromium: None) -> RenderedPage:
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


def test_text_shown_after_the_last_check_says_why_it_was_hidden(chromium: None) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(
                "<p>Shown all along.</p><p id=late style='opacity: 0'>CASE-LAST-MOMENT shows too late.</p>"
            )
            world = _IsolatedWorld(page.context.new_cdp_session(page))
            world.evaluate(_scanner_source())
            world.call("recordLoad", 5000)
            # finish() makes its last check before it returns, and reads the reasons later, as its promise settles.
            result = world.evaluate(
                "(() => { const result = loupeScanner.finish(); document.getElementById('late').style.opacity = 1;"
                " return result; })()"
            )
        finally:
            browser.close()
    assert isinstance(result, dict)
    assert [(unit["text"], unit["reasons"]) for unit in result["hidden_units"]] == [
        ("CASE-LAST-MOMENT shows too late.", ["in sight only after the last check"])
    ]
