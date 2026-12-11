"""The limits a rendered scan holds a page to in Chromium: its elements and its scripts' heap."""

from __future__ import annotations

import importlib
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING

import pytest

from loupe_scan.backend import Backend
from loupe_scan.errors import PageTooLargeError
from loupe_scan.render import (
    LOCAL_SETTINGS,
    RenderedPage,
    Renderer,
    RenderError,
    RenderSettings,
    open_renderer,
    render_page,
)
from loupe_scan.report import FailureKind
from loupe_scan.scan import MAX_ELEMENTS
from loupe_scan.session import scan_html_once

from .route_site import Route, html_route, serve_routes

if TYPE_CHECKING:
    from playwright.sync_api import Browser, ProxySettings

RENDER_MODULE = importlib.import_module("loupe_scan.render")
# A page tall enough to scroll, so a scroll step moves it.
TALL = "<style>body { height: 5000px }</style>"


@pytest.fixture(scope="module")
def chromium() -> None:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


def _render(html: str, settings: RenderSettings = LOCAL_SETTINGS) -> RenderedPage:
    """html served from this machine and rendered in Chromium in this process, with the arguments loupe launches it
    with."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:

        class Launcher:
            def launch(
                self,
                *,
                headless: bool | None = None,
                chromium_sandbox: bool | None = None,
                proxy: ProxySettings | None = None,
                args: Sequence[str] | None = None,
            ) -> Browser:
                return playwright.chromium.launch(headless=True, chromium_sandbox=chromium_sandbox, args=args)

            def connect_over_cdp(self, endpoint_url: str, *, timeout: float | None = None) -> Browser:
                raise AssertionError("these tests render locally")

        with serve_routes({"/robots.txt": Route(status=404), "/page": html_route(html)}) as site:
            return Renderer(Launcher(), None, settings, render_page).render(site.url("/page"))


def _elements(count: int, extra: str = "") -> str:
    """A page whose document has count elements once its body holds extra's: html, head and body, and the rest."""
    return f"<!doctype html><html><head></head><body>{extra}{'<i>x</i>' * (count - 3)}</body></html>"


def test_the_page_the_browser_built_may_have_as_many_elements_as_a_markup_scan_judges(
    chromium: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RENDER_MODULE, "MAX_ELEMENTS", 100)
    _render(_elements(100))
    with pytest.raises(PageTooLargeError) as raised:
        _render(_elements(101))
    assert str(raised.value) == "the page the browser built has more than 100 elements, the most loupe judges"


def test_elements_in_a_shadow_root_count(chromium: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RENDER_MODULE, "MAX_ELEMENTS", 100)
    script = (
        "<div id=host></div><script>const root = document.getElementById('host').attachShadow({mode: 'open'});"
        "for (let i = 0; i < 150; i++) root.appendChild(document.createElement('i'));</script>"
    )
    with pytest.raises(PageTooLargeError):
        _render(_elements(3, script))


def test_a_page_too_large_once_it_settles_is_refused_though_it_shrinks_when_scrolled(
    chromium: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RENDER_MODULE, "MAX_ELEMENTS", 100)
    shrink = (
        "<script>addEventListener('scroll', () => document.querySelectorAll('i').forEach((element, index) => "
        "index > 10 && element.remove()), {once: true});</script>"
    )
    with pytest.raises(PageTooLargeError):
        _render(_elements(150, TALL + shrink))


def test_a_page_that_grows_past_the_limit_as_it_scrolls_is_refused(
    chromium: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RENDER_MODULE, "MAX_ELEMENTS", 100)
    grow = (
        "<script>addEventListener('scroll', () => { for (let i = 0; i < 100; i++) "
        "document.body.appendChild(document.createElement('i')); }, {once: true});</script>"
    )
    with pytest.raises(PageTooLargeError):
        _render(_elements(20, TALL + grow))


def test_a_rendered_scan_reports_a_page_its_scripts_built_too_large_as_not_scanned(chromium: None) -> None:
    # The renderer's own process, at the real limit.
    build = (
        "<script>const kept = document.createDocumentFragment();"
        f"for (let i = 0; i < {MAX_ELEMENTS}; i++) kept.appendChild(document.createElement('i'));"
        "document.body.appendChild(kept);</script>"
    )
    with open_renderer(None) as renderer:
        page = scan_html_once(
            _elements(3, build),
            "https://bakery.example/",
            backend=Backend.LOCAL,
            markdown=True,
            renderer=renderer,
            supplied=True,
        )
    assert page.failure is FailureKind.TOO_LARGE
    assert (
        page.html_error == f"the page the browser built has more than {MAX_ELEMENTS:,} elements, the most loupe judges"
    )


def test_chromium_gives_a_pages_scripts_only_the_heap_loupe_allows(chromium: None) -> None:
    report = "<p id=limit></p><script>document.getElementById('limit').textContent = 'LIMIT ' + performance.memory.jsHeapSizeLimit;</script>"
    for allowed in (64, 1024):
        page = _render(report, RenderSettings(js_heap_limit_mb=allowed))
        assert page.page_text is not None
        limit = int(page.page_text.split("LIMIT ")[1].split()[0])
        # V8 adds its young generation to the old one the flag sets. Chromium's own default is 3,586 MB.
        assert allowed * 2**20 <= limit < (allowed + 128) * 2**20, limit


def test_a_page_whose_scripts_outgrow_the_heap_crashes_its_tab_and_says_why(chromium: None) -> None:
    hog = "<script>const kept = []; for (;;) kept.push(new Array(100000).fill(1.5));</script>"
    started = time.monotonic()
    with pytest.raises(RenderError) as raised:
        _render(hog, RenderSettings(js_heap_limit_mb=64))
    assert str(raised.value).endswith(
        ": the page's tab crashed, as it does when the page's scripts hold more than the 64 MB loupe gives them"
    )
    assert time.monotonic() - started < 60
