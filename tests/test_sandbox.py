"""Real local Chromium starts in its sandbox where the system gives it one, and says so when it can't.

macOS always gives Chromium its sandbox. Linux does when unprivileged user namespaces are allowed and loupe isn't
running as root, so there either answer is right as long as the pages and the notice agree, except where
LOUPE_TEST_REQUIRE_SANDBOX is 1, as CI sets it once it has let the sandbox start.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from loupe_scan.render import SANDBOX_FAILED_NOTICE, UNSANDBOXED_NOTE, open_renderer

from .fixture_site import serve_fixtures

pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def chromium() -> None:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


def test_real_chromium_runs_sandboxed_where_it_can_and_says_so_where_it_cant(chromium: None) -> None:
    notices: list[str] = []
    with serve_fixtures() as site, open_renderer(None, on_note=notices.append) as renderer:
        pages = [renderer.render(f"{site.base_url}/covered.html") for _ in range(2)]
    unsandboxed = [UNSANDBOXED_NOTE in page.notes for page in pages]
    assert unsandboxed in ([False, False], [True, True])
    assert notices == ([SANDBOX_FAILED_NOTICE] if unsandboxed[0] else [])
    if sys.platform == "darwin" or os.environ.get("LOUPE_TEST_REQUIRE_SANDBOX") == "1":
        assert unsandboxed == [False, False]


def _commands_under(root: int) -> list[str]:
    """The command line of each process under root."""
    listing = subprocess.run(
        ["ps", "-A", "-ww", "-o", "pid=,ppid=,command="], capture_output=True, text=True, timeout=10, check=True
    ).stdout
    processes = [line.split(None, 2) for line in listing.splitlines() if len(line.split(None, 2)) == 3]
    under = {str(root)}
    commands: list[str] = []
    # A process's number is larger than its parent's only until the numbers run out, so this goes round until it's done.
    while True:
        found = [(pid, command) for pid, parent, command in processes if parent in under and pid not in under]
        if not found:
            return commands
        under.update(pid for pid, _ in found)
        commands.extend(command for _, command in found)


@pytest.mark.skipif(sys.platform == "win32", reason="ps lists the browser's processes")
def test_a_browser_without_its_sandbox_never_goes_unsaid(chromium: None) -> None:
    # Read from the browser's own command line, so it holds even if loupe loses track of how it started the browser.
    seen: list[str] = []
    done = threading.Event()

    def look() -> None:
        while not done.wait(0.1):
            seen.extend(command for command in _commands_under(os.getpid()) if "--type=renderer" in command)

    watcher = threading.Thread(target=look, daemon=True)
    notices: list[str] = []
    with serve_fixtures() as site, open_renderer(None, on_note=notices.append) as renderer:
        watcher.start()
        page = renderer.render(f"{site.base_url}/covered.html")
        done.set()
        watcher.join()
    assert seen
    unsandboxed = any("--no-sandbox" in command for command in seen)
    assert (UNSANDBOXED_NOTE in page.notes) == unsandboxed
    assert (SANDBOX_FAILED_NOTICE in notices) == unsandboxed


def test_ci_lets_the_sandbox_start_in_the_test_jobs_and_requires_it() -> None:
    workflow = (Path(__file__).parent.parent / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    test_jobs = workflow.split("\n  action:\n")[0]
    assert "run: sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0" in test_jobs
    assert 'LOUPE_TEST_REQUIRE_SANDBOX: "1"' in test_jobs
