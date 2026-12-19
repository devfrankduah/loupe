"""loupe log dashboard's page checked with axe-core in a real browser, in light and dark colours and at a phone's width.

fixtures/axe/axe.min.js is axe-core, as tests/test_html_report_browser.py describes.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest
from playwright.sync_api import Browser, Dialog, Request, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from loupe_scan.dashboard import gather, render_dashboard

from .test_dashboard import BREAKOUT, _log, _record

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


def _busy_page(tmp_path: Path) -> str:
    """A month of calls of every verdict, many hosts and pages, instructions under an overlay, and a URL written to
    break out of its cell."""
    verdicts = ["hides-instructions", "hides-text", "no-hidden-text", "not-scanned", "no-text"]
    lines = [
        _record(
            time=f"2026-11-{1 + index % 30:02d}T12:00:00.000Z",
            url=f"https://shop{index % 25}.example/a/very/long/path/{'x' * (index % 90)}",
            verdict=verdicts[index % 5],
            counts_by_kind={["inline-style", "stylesheet", "comment"][index % 3]: 1 + index % 4},
            outcome="stripped",
            stripped=[{}] * (index % 6),
            overlaid_instruction_like=index % 2,
            generated_unjudged=index % 3,
        )
        for index in range(240)
    ]
    lines.append(_record(url=BREAKOUT, verdict="hides-instructions", outcome="stripped", stripped=[{}] * 50))
    return render_dashboard(gather([_log(tmp_path, *lines)]))


@pytest.mark.parametrize(
    ("scheme", "width"), [("light", 1280), ("dark", 1280), ("light", 360), ("dark", 360)]
)  # fmt: skip
def test_axe_finds_no_violations_in_the_dashboard(
    chromium: Browser, tmp_path: Path, scheme: Literal["light", "dark"], width: int
) -> None:
    # The page's own Content-Security-Policy refuses every script, axe included, so this context sets it aside.
    context = chromium.new_context(color_scheme=scheme, viewport={"width": width, "height": 800}, bypass_csp=True)
    try:
        page = context.new_page()
        page.set_content(_busy_page(tmp_path))
        assert page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches") is (scheme == "dark")
        # Opened, so axe checks the table view too.
        page.locator("details").evaluate("element => { element.open = true; }")
        page.add_script_tag(content=AXE)
        results = page.evaluate(
            "async () => { const r = await axe.run(document); return {"
            " violations: r.violations.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).join(', ')}`),"
            " passed: r.passes.map(p => p.id) }; }"
        )
        assert results["violations"] == []
        # axe checked the colours, the tables and the chart, rather than finding nothing it could check, and at a
        # phone's width the boxes that scroll, which at a desktop's don't.
        checked = {"color-contrast", "th-has-data-cells", "svg-img-alt"}
        if width < 600:
            checked.add("scrollable-region-focusable")
        assert checked <= set(results["passed"])
        # Nothing scrolls the page sideways at a phone's width: the chart and the tables scroll in their own boxes.
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        context.close()


def test_the_dashboard_runs_no_script_loads_nothing_and_shows_a_breakout_as_text(
    chromium: Browser, tmp_path: Path
) -> None:
    context = chromium.new_context()
    try:
        page = context.new_page()
        requests: list[str] = []
        dialogs: list[str] = []

        def record_request(request: Request) -> None:
            requests.append(request.url)

        def record_dialog(dialog: Dialog) -> None:
            dialogs.append(dialog.message)
            dialog.dismiss()

        page.on("request", record_request)
        page.on("dialog", record_dialog)
        page.set_content(_busy_page(tmp_path))
        assert dialogs == [] and requests == []
        assert page.locator("script, img").count() == 0
        stripped = page.locator('section[aria-labelledby="stripped"] tbody tr').first.inner_text()
        assert "https://evil.example/</th><script>alert(1)</script>\\u202egpj.exe" in stripped
    finally:
        context.close()
