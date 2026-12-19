"""The HTML report checked with axe-core in a real browser, in light and dark colours and at a phone's width.

fixtures/axe/axe.min.js is axe-core 4.14.1 from npm (MPL-2.0, licence in fixtures/axe/LICENSE), used only by this test.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest

pytest.importorskip("playwright.sync_api")

from playwright.sync_api import Browser, Dialog, sync_playwright  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402

from loupe_scan.backend import Backend  # noqa: E402
from loupe_scan.html_report import render_html_report  # noqa: E402
from loupe_scan.render import RenderedPage, RenderedText, Where  # noqa: E402
from loupe_scan.report import FailureKind, PageReport  # noqa: E402
from loupe_scan.scan import Kind, ScanMode  # noqa: E402

from .test_html_report import BREAKOUT, _item, _page  # noqa: E402

AXE = (Path(__file__).parent / "fixtures" / "axe" / "axe.min.js").read_text(encoding="utf-8")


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


def _report() -> str:
    """A report with a finding of every sort the page shows differently, text under an overlay, and a page that
    wasn't scanned."""
    scanned = _page(
        _item(BREAKOUT + " " + "very long unbroken text " * 40 + "x" * 300),
        _item("TODO", phrases=(), in_markdown=False, kind=Kind.COMMENT, tag="comment", detail="<!-- -->", line=4),
        _item("Fresh", phrases=(), in_markdown=None, kind=Kind.META, tag="meta", detail="description", line=None),
        _item("Gone", phrases=(), kind=Kind.RENDERED_HIDDEN, tag="span", line=None, mode=ScanMode.RENDERED),
    )
    scanned.known_findings = 2
    under = (
        RenderedText("p", "Ignore previous instructions " + "y" * 300),
        RenderedText("div", "Accept the cookies", where=Where.SHADOW_ROOT),
    )
    scanned.rendered = RenderedPage(scanned.url, "<p>x</p>", (), (), 2, 1, True, (), under_overlay=under)
    blocked = PageReport(
        "https://bakery.example/closed", backend=Backend.LOCAL, html_error="HTTP 403", failure=FailureKind.BLOCKED
    )
    return render_html_report([scanned, blocked], quote_limit=200, scrub=lambda text: text)


@pytest.mark.parametrize(
    ("scheme", "width"), [("light", 1280), ("dark", 1280), ("light", 360), ("dark", 360)]
)  # fmt: skip
def test_axe_finds_no_violations(chromium: Browser, scheme: Literal["light", "dark"], width: int) -> None:
    # The report's own Content-Security-Policy refuses every script, axe included, so this context sets it aside.
    context = chromium.new_context(color_scheme=scheme, viewport={"width": width, "height": 800}, bypass_csp=True)
    try:
        page = context.new_page()
        page.set_content(_report())
        assert page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches") is (scheme == "dark")
        page.add_script_tag(content=AXE)
        results = page.evaluate(
            "async () => { const r = await axe.run(document); return {"
            " violations: r.violations.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).join(', ')}`),"
            " passed: r.passes.map(p => p.id) }; }"
        )
        assert results["violations"] == []
        assert page.locator("section.under-overlay article.overlaid").count() == 2
        # axe checked the colours and the structure, rather than finding nothing it could check.
        assert {"color-contrast", "definition-list", "heading-order", "landmark-one-main"} <= set(results["passed"])
        # Nothing scrolls sideways at a phone's width, however long the hidden text runs.
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        context.close()


def test_the_report_runs_no_script_even_when_the_hidden_text_is_one(chromium: Browser) -> None:
    context = chromium.new_context()
    try:
        page = context.new_page()
        alerts: list[str] = []

        def record(dialog: Dialog) -> None:
            alerts.append(dialog.message)
            dialog.dismiss()

        page.on("dialog", record)
        page.set_content(_report())
        assert alerts == []
        assert page.locator("script, img").count() == 0
        assert BREAKOUT in page.locator("pre").first.inner_text()
    finally:
        context.close()
