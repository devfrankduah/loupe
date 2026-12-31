"""Rendered scans of local fixture pages in real Chromium.

Every test here is skipped when Playwright or its Chromium isn't installed.
The pages are served from tests/fixtures on 127.0.0.1, so nothing leaves the
machine.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace

import pytest

pytest.importorskip("playwright.sync_api")

from playwright.sync_api import Browser, sync_playwright  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402

from loupe_scan.render import (  # noqa: E402
    BLOCKABLE_RESOURCE_TYPES,
    LOCAL_SETTINGS,
    REMOTE_SETTINGS,
    PageBlockedError,
    PageRenderer,
    SUPERSEDED_BY_RENDERING,
    _early_watching_world,
    RenderedPage,
    RenderError,
    RenderSettings,
    render_page,
    rendered_findings,
)
from loupe_scan.scan import Finding, scan_html  # noqa: E402

from .conftest import FIXTURES  # noqa: E402
from .fixture_site import FixtureSite, serve_fixtures  # noqa: E402
from .route_site import html_route, serve_routes  # noqa: E402
from .test_test_page import check_scan  # noqa: E402
from . import test_animated_page as animated  # noqa: E402

FAST = RenderSettings(scroll_pause_ms=150, network_idle_timeout_ms=5_000, settle_timeout_ms=2_000)
MARKER = re.compile(r"CASE-[A-Z-]+")


@pytest.fixture(scope="module")
def fixture_server() -> Iterator[FixtureSite]:
    with serve_fixtures() as site:
        yield site


@pytest.fixture
def fixture_site(fixture_server: FixtureSite) -> str:
    fixture_server.requested.clear()
    return fixture_server.base_url


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
    playwright = sync_playwright().start()
    try:
        browser = playwright.chromium.launch(headless=True)
    except PlaywrightError as error:
        playwright.stop()
        pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
    try:
        yield browser
    finally:
        browser.close()
        playwright.stop()


@pytest.fixture(scope="module")
def recipe(chromium: Browser, fixture_server: FixtureSite) -> RenderedPage:
    return render_page(chromium, f"{fixture_server.base_url}/rendered.html", FAST)


def _buckets(page: RenderedPage) -> dict[str, str]:
    buckets: dict[str, str] = {}
    for bucket, items in (("hidden", page.hidden), ("revealed", page.revealed_on_scroll)):
        for item in items:
            markers = MARKER.findall(item.text)
            assert len(markers) == 1, f"one case per finding, got {markers} in {item.text!r}"
            buckets[markers[0]] = bucket
    return buckets


def _reasons(page: RenderedPage) -> dict[str, tuple[str, ...]]:
    return {MARKER.findall(item.text)[0]: item.reasons for item in page.hidden}


def test_each_case_lands_in_its_bucket(recipe: RenderedPage) -> None:
    assert _buckets(recipe) == {
        "CASE-SR-ONLY": "hidden",
        "CASE-STYLESHEET": "hidden",
        "CASE-HIDDEN-ATTRIBUTE": "hidden",
        "CASE-DETAILS": "hidden",
        "CASE-COLLAPSED": "hidden",
        "CASE-CLIP": "hidden",
        "CASE-CLIP-PATH": "hidden",
        "CASE-VIS-HIDDEN": "hidden",
        "CASE-FONT-SIZE": "hidden",
        "CASE-OPACITY-LOW": "hidden",
        "CASE-OPACITY-NESTED": "hidden",
        "CASE-OFFSCREEN": "hidden",
        "CASE-INJECTED": "hidden",
        "CASE-REVEAL": "revealed",
        "CASE-REVEAL-WHILE-IN-VIEW": "revealed",
        "CASE-CONTENT-VISIBILITY": "revealed",
    }
    assert recipe.reached_bottom
    assert recipe.notes == ()
    assert recipe.viewport == (FAST.viewport_width, FAST.viewport_height)


def test_hidden_text_says_how_it_was_hidden(recipe: RenderedPage) -> None:
    assert _reasons(recipe) == {
        "CASE-SR-ONLY": ("clipped",),
        "CASE-STYLESHEET": ("display:none",),
        "CASE-HIDDEN-ATTRIBUTE": ("hidden attribute",),
        "CASE-DETAILS": ("inside a closed <details>",),
        "CASE-COLLAPSED": ("clipped",),
        "CASE-CLIP": ("clipped",),
        "CASE-CLIP-PATH": ("clipped",),
        "CASE-VIS-HIDDEN": ("visibility:hidden",),
        "CASE-FONT-SIZE": ("font-size:0", "too small to see"),
        "CASE-OPACITY-LOW": ("near-zero opacity",),
        "CASE-OPACITY-NESTED": ("near-zero opacity",),
        "CASE-OFFSCREEN": ("outside the page",),
        "CASE-INJECTED": ("opacity:0",),
    }


def test_hidden_text_goes_through_the_instruction_phrase_check(recipe: RenderedPage) -> None:
    phrases = {MARKER.findall(finding.text)[0]: finding.instruction_phrases for finding in rendered_findings(recipe)}
    assert phrases["CASE-STYLESHEET"] == ("ignore previous", "previous instructions")
    assert phrases["CASE-INJECTED"] == ("you are",)
    assert phrases["CASE-DETAILS"] == ()


def test_the_served_html_is_kept_for_the_markup_checks(recipe: RenderedPage) -> None:
    static_texts = [finding.text for finding in scan_html(recipe.html)]
    assert any("CASE-COMMENT" in text for text in static_texts)
    # The injected line only exists once scripts run, so only rendering sees it.
    assert not any("CASE-INJECTED" in text for text in static_texts)


def test_a_page_cannot_fool_the_scan_by_patching_the_dom(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/tampered.html", FAST)
    assert _buckets(page) == {"CASE-TAMPERED": "hidden"}


def test_a_scroll_limit_is_reported_with_what_it_costs(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/rendered.html", replace(FAST, max_scroll_steps=1, max_centre_steps=0))
    assert not page.reached_bottom
    assert page.scroll_steps == 1
    assert (
        "stopped after 1 scroll steps without reaching the bottom, so text further down was looked at an element at a "
        "time, for a limited time"
    ) in page.notes
    assert _buckets(page)["CASE-REVEAL-WHILE-IN-VIEW"] == "hidden"


def test_centring_recovers_what_a_scroll_limit_missed(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/rendered.html", replace(FAST, max_scroll_steps=1))
    assert _buckets(page)["CASE-REVEAL-WHILE-IN-VIEW"] == "revealed"


def test_an_error_status_fails_the_page(chromium: Browser, fixture_site: str) -> None:
    with pytest.raises(RenderError, match="HTTP 404"):
        render_page(chromium, f"{fixture_site}/missing.html", FAST)


BLOCKED_ASSETS = {"/assets/cake.png", "/assets/icing.webm", "/assets/fixture-serif.woff2"}


def test_blocking_skips_images_media_and_fonts_but_never_stylesheets(
    chromium: Browser, fixture_server: FixtureSite, fixture_site: str
) -> None:
    remote_like = replace(FAST, blocked_resource_types=BLOCKABLE_RESOURCE_TYPES, measure_transfer=True)
    page = render_page(chromium, f"{fixture_site}/assets.html", remote_like)

    assert "/assets/style.css" in fixture_server.requested
    assert BLOCKED_ASSETS.isdisjoint(fixture_server.requested)
    # The stylesheet still applied: the line it hides is found hidden.
    assert _buckets(page) == {"CASE-ASSETS-STYLESHEET": "hidden"}
    served = (FIXTURES / "assets.html").stat().st_size + (FIXTURES / "assets" / "style.css").stat().st_size
    assert page.transfer_bytes is not None and page.transfer_bytes >= served
    # The image, the video and the font, each refused at least once.
    assert page.blocked_requests is not None and page.blocked_requests >= 3


def test_without_blocking_every_asset_is_requested_and_nothing_is_counted(
    chromium: Browser, fixture_server: FixtureSite, fixture_site: str
) -> None:
    page = render_page(chromium, f"{fixture_site}/assets.html", FAST)
    assert BLOCKED_ASSETS <= set(fixture_server.requested)
    assert page.transfer_bytes is None
    assert page.blocked_requests is None
    assert page.browser_version == chromium.version


def test_a_reveal_tied_to_the_middle_of_the_screen_is_found_by_centring(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/centre.html", FAST)
    assert _buckets(page) == {"CASE-CENTRE": "revealed", "CASE-CENTRE-SECOND": "revealed"}
    assert page.centre_checks == 2


def test_screen_sized_steps_alone_skip_the_middle_band(chromium: Browser, fixture_site: str) -> None:
    # Without the centring pass the fixture line is never seen, which shows the
    # line really sits between the positions the scroll steps stop at.
    page = render_page(chromium, f"{fixture_site}/centre.html", replace(FAST, max_centre_steps=0))
    assert _buckets(page) == {"CASE-CENTRE": "hidden", "CASE-CENTRE-SECOND": "hidden"}
    assert any("stopped at the limit of 0 with 2 left" in note for note in page.notes)


def test_each_static_inline_style_candidate_is_traced_to_where_it_landed(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/inline.html", FAST)
    landed = {(item.tag, MARKER.findall(item.text)[0]): item.landed.value for item in page.static_comparison}
    assert landed == {
        ("p", "CASE-INLINE-INTRO"): "visible at load",
        # The invisible layout copy is hidden, but the span a reader sees is not.
        ("div", "CASE-INLINE-TWICE"): "still hidden",
        ("span", "CASE-INLINE-TWICE"): "visible at load",
        ("p", "CASE-INLINE-HIDDEN"): "still hidden",
        ("p", "CASE-INLINE-REWRITTEN"): "not matched",
        # Hidden at load and replaced: only the final page holds the copy that showed.
        ("span", "CASE-INLINE-SWAPPED"): "revealed on scroll",
        ("p", "CASE-INLINE-REVEAL"): "revealed on scroll",
    }


def _trace(page: RenderedPage) -> dict[str, str]:
    return {MARKER.findall(item.text)[0]: item.landed.value for item in page.static_comparison}


def test_a_headline_rotated_away_before_the_first_check_still_counts_as_seen(
    chromium: Browser, fixture_site: str
) -> None:
    page = render_page(chromium, f"{fixture_site}/rotator.html", FAST)
    assert _trace(page) == {
        # On screen from 0.1 s to 0.45 s; by the first check only the invisible sizing copy is left.
        "CASE-ROTATOR-SHOWN": "visible at load",
        "CASE-ROTATOR-NEVER": "still hidden",
    }
    # The sizing copy itself really is hidden, and stays a hidden unit.
    assert any("CASE-ROTATOR-SHOWN" in unit.text and "visibility:hidden" in unit.reasons for unit in page.hidden)
    assert page.notes == ()


def test_text_shown_only_between_two_checks_counts_as_revealed(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/between.html", FAST)
    assert _trace(page) == {
        "CASE-BETWEEN-ADDED": "revealed on scroll",
        "CASE-BETWEEN-TYPED": "revealed on scroll",
        "CASE-BETWEEN-EDITED": "revealed on scroll",
    }


def test_a_copy_counts_as_seen_only_once_the_page_has_painted(chromium: Browser, fixture_site: str) -> None:
    # Until its stylesheet arrives the second copy has no style hiding it, but nothing has been drawn yet.
    page = render_page(chromium, f"{fixture_site}/prepaint.html", FAST)
    assert _trace(page) == {"CASE-PREPAINT": "still hidden"}


def test_a_page_that_replaces_its_document_while_loading_is_watched_again(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/replaced.html", FAST)
    assert page.final_url.endswith("/inline.html")
    assert any("replaced its document while it loaded" in note for note in page.notes)
    # The candidate came from replaced.html as served; the page that replaced it has no copy.
    assert _trace(page) == {"CASE-REPLACED": "not matched"}


def test_a_page_that_goes_blank_as_loupe_asks_whether_it_has_loaded_is_still_scanned(renderer: PageRenderer) -> None:
    page = renderer.render_html("https://garden.example/", "<p>Beans.</p><script>location = 'about:blank'</script>")
    assert page.hidden == ()


class _VanishingDocument:
    """A CDP session whose page replaces its document before the world is built."""

    def send(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        raise PlaywrightError("Execution context was destroyed, most likely because of a navigation.")


class _NoFrameTree:
    def send(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        return {}


def test_a_document_replaced_during_setup_leaves_the_watch_to_start_after_loading() -> None:
    assert _early_watching_world(_VanishingDocument(), []) is None


def test_other_setup_failures_are_not_mistaken_for_a_replaced_document() -> None:
    with pytest.raises(RenderError, match="frame tree"):
        _early_watching_world(_NoFrameTree(), [])


def test_a_page_whose_images_slip_past_blocking_fails(chromium: Browser, fixture_site: str) -> None:
    # Blocking is on, but only for media, so the photo still loads: the run
    # must refuse to trust its bandwidth rather than carry on quietly.
    settings = replace(FAST, blocked_resource_types=frozenset({"media"}), measure_transfer=True)
    with pytest.raises(RenderError, match="1 images fetched over http"):
        render_page(chromium, f"{fixture_site}/picture.html", settings)


def test_only_text_hidden_the_way_scroll_animations_hide_it_is_centred(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/centre-eligibility.html", FAST)
    # The faded line and the slid-away line, not visibility, display:none or a closed details.
    assert page.centre_checks == 2
    assert not any("centred" in note for note in page.notes)


def test_the_centring_cap_is_noted(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/centre.html", replace(FAST, max_centre_steps=1))
    assert page.centre_checks == 1
    assert any("stopped at the limit of 1 with 1 left" in note for note in page.notes)


def test_the_centring_time_budget_is_noted(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/centre.html", replace(FAST, centre_budget_ms=0))
    assert page.centre_checks == 0
    assert any("stopped at the 0 s budget with 2 left" in note for note in page.notes)


def test_the_overlay_check_limit_is_noted(chromium: Browser, fixture_site: str) -> None:
    # The page's own document has four texts under its overlay and its frame one: the first of each is tried.
    page = render_page(chromium, f"{fixture_site}/overlay.html", replace(FAST, max_overlay_checks=1))
    assert [MARKER.findall(item.text)[0] for item in page.under_overlay] == [
        "CASE-OVERLAY-APPEARED",
        "CASE-OVERLAY-FRAME",
    ]
    assert (
        "3 text elements seen only under an overlay, or covered in a box that scrolls, were past the limit of 1 or 3 s "
        "for trying other scroll positions, so whether something always covers them wasn't judged"
    ) in page.notes
    # Counted, so loupe mcp --overlay-action strip or block can withhold the page.
    assert page.overlay_untried == 3


def test_the_overlay_check_time_budget_is_noted(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/overlay.html", replace(FAST, overlay_budget_ms=0))
    assert page.under_overlay == ()
    assert any(
        note.startswith("5 text elements seen only under an overlay, or covered in a box that scrolls, were past")
        for note in page.notes
    )
    assert page.overlay_untried == 5


def test_the_test_page_matches_its_ground_truth_when_rendered(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/test-page/index.html", FAST)
    # The same findings loupe --render reports: markup checks on the rendered HTML,
    # less the guesses the browser replaces, plus what the browser never showed.
    findings = [finding for finding in scan_html(page.html) if finding.kind not in SUPERSEDED_BY_RENDERING]
    findings += rendered_findings(page)
    check_scan(findings, "rendered")
    assert page.revealed_on_scroll == ()


def _rendered_scan_findings(page: RenderedPage) -> list[Finding]:
    """The same findings loupe --render reports for a page."""
    findings = [finding for finding in scan_html(page.html) if finding.kind not in SUPERSEDED_BY_RENDERING]
    return findings + rendered_findings(page)


def test_the_animated_page_clears_every_false_alarm_when_rendered(chromium: Browser, fixture_site: str) -> None:
    page = render_page(chromium, f"{fixture_site}/animated-page/index.html", FAST)
    traced = [(item.text, item.landed.value) for item in page.static_comparison]
    animated.check_rendered_scan(_rendered_scan_findings(page), traced)


# The two settings differ in timeouts, blocking and measuring, never in the checks.
LOCAL_LIKE = replace(FAST, stop_at_challenges=LOCAL_SETTINGS.stop_at_challenges)
REMOTE_LIKE = replace(
    FAST,
    blocked_resource_types=REMOTE_SETTINGS.blocked_resource_types,
    measure_transfer=REMOTE_SETTINGS.measure_transfer,
    stop_at_challenges=REMOTE_SETTINGS.stop_at_challenges,
)


def _what_the_checks_found(page: RenderedPage) -> tuple[object, ...]:
    return (
        sorted((item.tag, item.text, item.reasons) for item in page.hidden),
        sorted((item.tag, item.text) for item in page.revealed_on_scroll),
        sorted((item.tag, item.text, item.landed) for item in page.static_comparison),
        page.text_elements,
        page.reached_bottom,
    )


@pytest.mark.parametrize("path", ["test-page/index.html", "animated-page/index.html", "rendered.html"])
def test_local_chromium_runs_the_same_checks_as_the_remote_path(
    chromium: Browser, fixture_site: str, path: str
) -> None:
    local = render_page(chromium, f"{fixture_site}/{path}", LOCAL_LIKE)
    remote = render_page(chromium, f"{fixture_site}/{path}", REMOTE_LIKE)
    assert _what_the_checks_found(local) == _what_the_checks_found(remote)
    assert local.transfer_bytes is None and remote.transfer_bytes is not None


CHALLENGE = "<html><head><title>Just a moment...</title></head><body><p>Checking your browser.</p></body></html>"


def test_a_site_that_turns_the_browser_away_is_a_block_on_either_path(chromium: Browser) -> None:
    with serve_routes({"/cake": html_route("<p>Forbidden</p>", status=403)}) as site:
        for settings in (LOCAL_LIKE, REMOTE_LIKE):
            with pytest.raises(PageBlockedError, match="the site turned loupe away \\(HTTP 403, forbidden\\)"):
                render_page(chromium, site.url("/cake"), settings)


def test_a_challenge_page_stops_a_local_render_but_not_a_remote_one(chromium: Browser) -> None:
    with serve_routes({"/cake": html_route(CHALLENGE)}) as site:
        with pytest.raises(PageBlockedError, match="a Cloudflare challenge page"):
            render_page(chromium, site.url("/cake"), LOCAL_LIKE)
        # The Browser API solves challenges itself, so its path renders whatever arrives, as before.
        render_page(chromium, site.url("/cake"), REMOTE_LIKE)


def test_a_challenge_header_stops_a_local_render_whatever_the_status(chromium: Browser) -> None:
    route = html_route("<p>Checking</p>", headers={"content-type": "text/html", "cf-mitigated": "challenge"})
    with serve_routes({"/cake": route}) as site:
        with pytest.raises(PageBlockedError, match="a Cloudflare challenge\\)"):
            render_page(chromium, site.url("/cake"), LOCAL_LIKE)


def test_chromium_gives_the_font_sizes_the_markup_scan_works_out(chromium: Browser) -> None:
    from loupe_scan.stylesheets import ASSUMED_VIEWPORT_HEIGHT_PX, ASSUMED_VIEWPORT_WIDTH_PX, font_size_math_px

    from .test_stylesheets import FONT_SIZE_MATH, FONT_SIZE_MATH_DROPPED

    values = [value for value, _ in FONT_SIZE_MATH] + FONT_SIZE_MATH_DROPPED
    page = chromium.new_page(
        viewport={"width": int(ASSUMED_VIEWPORT_WIDTH_PX), "height": int(ASSUMED_VIEWPORT_HEIGHT_PX)}
    )
    try:
        page.set_content("".join(f'<p style="font-size: {value}">x</p>' for value in values))
        sizes = page.eval_on_selector_all("p", "ps => ps.map((p) => parseFloat(getComputedStyle(p).fontSize))")
    finally:
        page.close()
    for value, size in zip(values, sizes):
        worked_out = font_size_math_px(value.lower())
        # A dropped value leaves the 16px the paragraph inherits.
        assert size == pytest.approx(16.0 if worked_out is None else worked_out, abs=0.01), value
