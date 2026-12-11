"""The limits a rendered scan holds a page to in Chromium: its elements, its scripts' heap, the size of the HTML the
browser fetches, and the memory of the render's processes."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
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
    parse_proc_status,
    process_tree_memory,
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
MEMORY_READABLE = sys.platform.startswith("linux") or sys.platform == "darwin"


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
    # In the renderer's own process, which dumps no core: where crashes go to systemd-coredump, as on GitHub's runners,
    # one that did never reported its crash.
    hog = "<script>const kept = []; for (;;) kept.push(new Array(100000).fill(1.5));</script>"
    started = time.monotonic()
    with open_renderer(None, RenderSettings(js_heap_limit_mb=64), deadline_seconds=60) as renderer:
        with pytest.raises(RenderError) as raised:
            renderer.render_html("https://bakery.example/", hog)
    assert str(raised.value) == (
        "Rendering https://bakery.example/ failed: the page's tab crashed, as it does when the page's scripts hold "
        "more than the 64 MB loupe gives them"
    )
    assert time.monotonic() - started < 60


def test_without_core_dumps_a_process_and_what_it_starts_dump_none() -> None:
    script = (
        "import resource; from loupe_scan.render import _without_core_dumps; _without_core_dumps(); "
        "print(resource.getrlimit(resource.RLIMIT_CORE))"
    )
    ran = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert ran.stdout.strip() == "(0, 0)"


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux reads another process's limits")
def test_the_renderers_process_dumps_no_core(chromium: None) -> None:
    # The skip keeps this to Linux; the check says so to mypy, which reads prlimit only there.
    if sys.platform == "linux":
        import resource

        with open_renderer(None) as renderer:
            renderer.start()
            process = renderer._process
            assert process is not None and process.pid is not None
            assert resource.prlimit(process.pid, resource.RLIMIT_CORE) == (0, 0)


def test_html_the_browser_fetches_itself_is_held_to_the_fetchs_size_limit(
    chromium: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RENDER_MODULE, "MAX_BODY_BYTES", 1_000)
    page = "<p>" + "a" * 993 + "</p>"
    assert len(page.encode()) == 1_000
    _render(page)
    with pytest.raises(RenderError, match="it's larger than 0.001 MB$"):
        _render(page + " ")


@pytest.mark.skipif(not MEMORY_READABLE, reason="loupe reads processes' memory on Linux and macOS only")
def test_a_render_whose_processes_pass_the_memory_limit_is_stopped(chromium: None) -> None:
    # ArrayBuffers sit outside the heap the flag limits, so only the watch on the processes' memory stops these.
    hog = (
        "<script>const kept = []; const grow = () => { const block = new Uint8Array(50 * 1024 * 1024); "
        "block.fill(1); kept.push(block); if (kept.length < 60) setTimeout(grow, 20); }; grow();</script>"
    )
    with open_renderer(None, memory_limit_mb=1000) as renderer:
        with pytest.raises(RenderError) as raised:
            renderer.render_html("https://bakery.example/", hog)
    assert str(raised.value) == (
        "the page took more than the 1,000 MB of memory loupe gives a render, so loupe stopped the browser"
    )


@pytest.mark.skipif(not MEMORY_READABLE, reason="loupe reads processes' memory on Linux and macOS only")
def test_the_memory_of_a_process_counts_its_childrens() -> None:
    before = process_tree_memory(os.getpid())
    assert before is not None
    child = subprocess.Popen([sys.executable, "-c", "import time; held = b'x' * 200_000_000; time.sleep(60)"])
    try:
        grown = 0
        for _ in range(100):
            held = process_tree_memory(os.getpid())
            assert held is not None
            grown = held - before
            if grown > 150_000_000:
                break
            time.sleep(0.1)
        assert grown > 150_000_000, grown
    finally:
        child.kill()
        child.wait()


def test_memory_isnt_read_where_loupe_cant_read_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RENDER_MODULE.sys, "platform", "win32")
    assert process_tree_memory(os.getpid()) is None


def test_a_process_holds_its_resident_and_swapped_memory_and_a_kernel_thread_none() -> None:
    status = "Name:\tPPid: 9\nUmask:\t0022\nPPid:\t77\nVmRSS:\t  1000 kB\nVmSwap:\t    24 kB\nThreads:\t3\n"
    assert parse_proc_status(status) == (77, 1024 * 1024)
    assert parse_proc_status("Name:\tkthreadd\nPPid:\t0\nThreads:\t1\n") == (0, 0)


def test_macos_counts_each_processs_physical_footprint_not_its_resident_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    # Resident memory leaves out what macOS compressed. A process whose footprint can't be read, as another user's
    # can't, counts its resident memory instead, and a process outside the tree counts nothing.
    monkeypatch.setattr(RENDER_MODULE.sys, "platform", "darwin")
    monkeypatch.setattr(RENDER_MODULE, "_ps_processes", lambda: {10: (1, 1_000), 11: (10, 2_000), 12: (1, 4_000)})
    footprints = {10: 50_000, 12: 80_000}
    monkeypatch.setattr(RENDER_MODULE, "_footprint", footprints.get)
    assert process_tree_memory(10) == 50_000 + 2_000


def test_the_footprint_of_a_process_that_cant_be_read_is_unknown() -> None:
    # No process has this id on macOS, and elsewhere there's no libSystem to ask.
    assert RENDER_MODULE._footprint(2**31 - 1) is None
