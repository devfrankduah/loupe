"""A page whose script keeps the browser busy can't hold a render, or loupe mcp, past the deadline."""

from __future__ import annotations

import multiprocessing
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")

from loupe_scan.render import IsolatedRenderer, RenderError, _RendererOptions, open_renderer  # noqa: E402

TEXT = "<p>Visible text for the scan to read.</p><p style='display:none'>CASE-HIDDEN note</p>"


@pytest.fixture(scope="module")
def chromium() -> None:
    """Skips when Chromium isn't installed. Playwright is closed again, so this process holds none."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


@pytest.mark.parametrize(
    "script",
    ["setTimeout(function () { while (true) {} }, 100);", "while (true) {}"],
    ids=["after the page loads", "while it loads"],
)
def test_a_page_that_keeps_the_browser_busy_is_stopped_at_the_deadline(chromium: None, script: str) -> None:
    # A script that never yields keeps the browser from answering any of loupe's checks, which no timeout of
    # Playwright's covers: before, the render waited for good, and loupe mcp with it. Each render now runs in a
    # process of its own, stopped with its browser at the deadline, and the next page gets a new one.
    with open_renderer(None, deadline_seconds=8) as renderer:
        started = time.monotonic()
        with pytest.raises(RenderError, match="kept the browser busy for more than 8 s"):
            renderer.render_html("http://bakery.test/page", f"{TEXT}<script>{script}</script>")
        assert time.monotonic() - started < 30
        page = renderer.render_html("http://bakery.test/page", TEXT)
    assert [re.findall(r"CASE-[A-Z]+", item.text) for item in page.hidden] == [["CASE-HIDDEN"]]


@pytest.mark.parametrize("module", [False, True], ids=["python script.py", "python -m script"])
def test_a_script_that_renders_with_no_main_guard_runs_once(tmp_path: Path, module: bool) -> None:
    # multiprocessing has each process it spawns import the script that started it. A plain script calling
    # scan(url, render=True), as docs/python.md shows, then failed as the renderer's process ran the call again.
    (tmp_path / "script.py").write_text(
        "from loupe_scan import SetupError, scan_html\n"
        'print("the script ran")\n'
        "try:\n"
        f'    result = scan_html("{TEXT}", "http://bakery.test/page", render=True)\n'
        "    print([item.text for item in result.hidden_text])\n"
        "except SetupError as error:\n"
        "    print(error)\n"
        "print(__file__, __spec__ and __spec__.name)\n",
        encoding="utf-8",
    )
    ran = subprocess.run(
        [sys.executable, *(["-m", "script"] if module else [str(tmp_path / "script.py")])],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert ran.returncode == 0 and "Traceback" not in ran.stderr, ran.stderr
    first, answer, names = ran.stdout.splitlines()
    assert first == "the script ran"
    # Where Chromium isn't installed, the renderer's process still starts and says so.
    assert answer == "['CASE-HIDDEN note']" or "playwright install" in answer
    assert names == f"{tmp_path / 'script.py'} {'script' if module else None}"


class TwoPartError(Exception):
    def __init__(self, first: str, second: str) -> None:
        super().__init__(first)
        self.second = second


def test_an_answer_the_renderer_cant_rebuild_is_an_error_of_loupes() -> None:
    # Pickle rebuilds an error from its message alone, so one whose class takes more arguments can't cross back.
    # That has to be a RenderError, which the scan reports, rather than whatever unpickling raised.
    ours, theirs = multiprocessing.Pipe()
    theirs.send(("error", TwoPartError("first", "second")))
    renderer = IsolatedRenderer(_RendererOptions(None, None, False, None, False, True), lambda note: None, 5)
    with pytest.raises(RenderError, match="sent something loupe doesn't read"):
        renderer._receive(ours, 5, "render")
    theirs.close()
