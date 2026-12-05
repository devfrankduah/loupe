"""Real local Chromium starts in its sandbox where the system gives it one, and says so when it can't.

macOS always gives Chromium its sandbox. Linux does when unprivileged user namespaces are allowed and loupe isn't
running as root, so there either answer is right as long as the pages and the notice agree, except where
LOUPE_TEST_REQUIRE_SANDBOX is 1, as CI sets it once it has let the sandbox start.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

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
    if sys.platform == "darwin" or os.environ.get("LOUPE_TEST_REQUIRE_SANDBOX") == "1":
        assert unsandboxed == [False, False]


def test_ci_lets_the_sandbox_start_in_the_test_jobs_and_requires_it() -> None:
    workflow = (Path(__file__).parent.parent / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    test_jobs = workflow.split("\n  action:\n")[0]
    assert "run: sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0" in test_jobs
    assert 'LOUPE_TEST_REQUIRE_SANDBOX: "1"' in test_jobs
