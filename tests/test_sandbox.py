"""Real local Chromium starts in its sandbox where the system gives it one, and says so when it can't.

macOS always gives Chromium its sandbox. Linux does when unprivileged user namespaces are allowed and loupe isn't
running as root, so there either answer is right as long as the pages and the notice agree.
"""

from __future__ import annotations

import sys

import pytest

from loupe_scan.render import SANDBOX_FAILED_NOTICE, UNSANDBOXED_NOTE, open_renderer

from .fixture_site import serve_fixtures

pytest.importorskip("playwright.sync_api")


def test_real_chromium_runs_sandboxed_where_it_can_and_says_so_where_it_cant() -> None:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")
    notices: list[str] = []
    with serve_fixtures() as site, open_renderer(None, on_note=notices.append) as renderer:
        pages = [renderer.render(f"{site.base_url}/covered.html") for _ in range(2)]
    unsandboxed = [UNSANDBOXED_NOTE in page.notes for page in pages]
    assert unsandboxed in ([False, False], [True, True])
    assert notices == ([SANDBOX_FAILED_NOTICE] if unsandboxed[0] else [])
    if sys.platform == "darwin":
        assert unsandboxed == [False, False]
