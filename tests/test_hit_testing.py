"""The rendered scan makes every element hit-testable while it checks for covers, and moves the page's animations to
other moments while it checks how long they show text, and puts the page back after both.

It runs on tests/fixtures/covered.html, whose covers let the pointer pass through in each way a page can set it, and on
tests/fixtures/generated-covers.html, where a painted box may be over its own element's text.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

from .fixture_site import serve_fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Page

# Every element in the document and its open shadow roots, with its style attribute and how it takes the pointer,
# and how many stylesheets each root has adopted, as the page's own scripts see them.
PAGE_STATE = """() => {
  const roots = [document];
  const elements = [];
  for (let index = 0; index < roots.length; index += 1) {
    for (const element of roots[index].querySelectorAll("*")) {
      elements.push([element.localName, element.id, element.getAttribute("style"), getComputedStyle(element).pointerEvents]);
      if (element.shadowRoot !== null) roots.push(element.shadowRoot);
    }
  }
  return { elements, adopted: roots.map((root) => root.adoptedStyleSheets.length) };
}"""
WATCH_STYLE_CHANGES = """() => {
  window.styleChanges = [];
  new MutationObserver((records) => window.styleChanges.push(...records.map((record) => record.target.id)))
    .observe(document, { attributes: true, attributeFilter: ["style"], subtree: true });
}"""
# An element in no namespace a browser styles has no style attribute to set, so the scan must leave it be.
FOREIGN_ELEMENT = """() => {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync("@layer foreign { thing { pointer-events: none !important; } }");
  document.adoptedStyleSheets = [sheet];
  document.body.append(document.createElementNS("urn:loupe-test", "thing"));
}"""
COVERED_TEXT = "CASE-COVERED-SOLID is under a box painted the page's colour."


@pytest.fixture(scope="module")
def open_page() -> Iterator[Page]:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
        try:
            with serve_fixtures() as site:
                page = browser.new_page()
                page.goto(f"{site.base_url}/covered.html")
                page.evaluate(FOREIGN_ELEMENT)
                yield page
        finally:
            browser.close()


def test_checks_and_the_watch_leave_the_page_as_they_found_it(open_page: Page) -> None:
    from loupe_scan.render import _IsolatedWorld, _scanner_source

    before = open_page.evaluate(PAGE_STATE)
    assert ["div", "inline-ghost", "pointer-events: none !important", "none"] in before["elements"]
    open_page.evaluate(WATCH_STYLE_CHANGES)
    world = _IsolatedWorld(open_page.context.new_cdp_session(open_page))
    world.evaluate(_scanner_source())
    world.call_with_data("watchStatic", [{"tag": "p", "text": COVERED_TEXT}])
    # The watch samples on a timer, outside any call, and the covered text is checked at every sample. The page is
    # read before watchStatus(), since a call puts back whatever was left in place before it returns.
    open_page.wait_for_timeout(800)
    assert open_page.evaluate(PAGE_STATE) == before
    status = world.call("watchStatus")
    assert isinstance(status, dict) and status["error"] is None and status["samples"] >= 2
    world.call("recordLoad")
    result = world.call("finish")
    assert isinstance(result, dict) and result["hidden"] > 0, "the scan found none of the covered text"
    assert open_page.evaluate(PAGE_STATE) == before
    # Only the boxes whose own style or a cascade layer outranks the scan's stylesheet had their style attribute
    # set, and put back, by a check.
    assert set(open_page.evaluate("() => window.styleChanges")) == {"inline-ghost", "layered-ghost"}


def test_checking_an_elements_own_boxes_leaves_the_page_as_it_was(open_page: Page) -> None:
    from loupe_scan.render import _IsolatedWorld, _scanner_source

    browser = open_page.context.browser
    assert browser is not None
    page = browser.new_page()
    try:
        page.goto(open_page.url.replace("covered.html", "generated-covers.html"))
        before = page.evaluate(PAGE_STATE)
        world = _IsolatedWorld(page.context.new_cdp_session(page))
        world.evaluate(_scanner_source())
        world.call("recordLoad")
        assert page.evaluate(PAGE_STATE) == before
        world.call("finish")
        assert page.evaluate(PAGE_STATE) == before
    finally:
        page.close()


ANIMATIONS = """() => document.getAnimations().map((animation) =>
  [animation.animationName, animation.playState, animation.startTime])"""
RECORD_ANIMATION_EVENTS = """() => {
  window.animationEvents = [];
  for (const name of ["animationstart", "animationend", "animationcancel", "animationiteration"]) {
    addEventListener(name, (event) => window.animationEvents.push([name, event.animationName]), true);
  }
}"""


def test_looking_at_other_moments_leaves_the_pages_animations_running_as_they_were(open_page: Page) -> None:
    from loupe_scan.render import _IsolatedWorld, _scanner_source

    browser = open_page.context.browser
    assert browser is not None
    page = browser.new_page()
    try:
        page.goto(open_page.url.replace("covered.html", "fades.html"))
        # Until the animations that end have ended, leaving the ones that repeat.
        page.wait_for_timeout(1500)
        world = _IsolatedWorld(page.context.new_cdp_session(page))
        world.evaluate(_scanner_source())
        before = page.evaluate(ANIMATIONS)
        assert len(before) > 150
        page.evaluate(RECORD_ANIMATION_EVENTS)
        world.call("recordLoad")
        assert page.evaluate(ANIMATIONS) == before
        page.wait_for_timeout(200)
        # Repeats that came round on their own in that time are the only events the page hears of.
        assert {name for name, _ in page.evaluate("() => window.animationEvents")} <= {"animationiteration"}
    finally:
        page.close()
