"""loupe mcp on a machine whose Chromium is missing or won't start: what it says as it starts, and what it logs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from loupe_scan import mcp_server  # noqa: E402
from loupe_scan.audit import AuditLog  # noqa: E402
from loupe_scan.mcp_server import Fallback, PageScanner, ScanChoice, ServerSettings, browser_warning  # noqa: E402
from loupe_scan.render import BrowserMissingError, LocalChromium, RenderSetupError  # noqa: E402

from .route_site import Route, html_route, serve_routes  # noqa: E402
from .test_mcp_server import _call, _NoRun  # noqa: E402

GETS_THROUGH = (
    "Hidden text that only a browser finds can reach the agent, and the note on such a page says it wasn't checked."
)
NO_RENDER_EXTRA = "Chromium for rendered scans: the render extra isn't installed, so loupe reads the markup alone."


@pytest.mark.parametrize("scan", [ScanChoice.AUTO, ScanChoice.RENDER])
@pytest.mark.parametrize("state", [LocalChromium.SANDBOXED, LocalChromium.UNSANDBOXED])
def test_a_chromium_that_starts_needs_no_warning(state: LocalChromium, scan: ScanChoice) -> None:
    assert browser_warning(state, None, ServerSettings(scan=scan)) is None


@pytest.mark.parametrize(
    ("state", "scan", "warning"),
    [
        (
            LocalChromium.NO_PLAYWRIGHT,
            ScanChoice.AUTO,
            f"{NO_RENDER_EXTRA} {GETS_THROUGH} To render pages, as --render, loupe mcp's auto mode and loupe bench do, "
            "run pip install 'loupe-scan[render]' && playwright install chromium",
        ),
        (
            LocalChromium.NOT_INSTALLED,
            ScanChoice.AUTO,
            "Chromium for rendered scans: Playwright is installed, but its Chromium isn't. "
            f"{GETS_THROUGH} To render pages, run playwright install chromium",
        ),
        (
            LocalChromium.NOT_INSTALLED,
            ScanChoice.RENDER,
            "Chromium for rendered scans: Playwright is installed, but its Chromium isn't. Every fetch and scan of a "
            "page fails until it does, as this server renders them all. To render pages, run playwright install "
            "chromium",
        ),
        (
            LocalChromium.WONT_START,
            ScanChoice.AUTO,
            "Chromium is installed but won't start: Chromium didn't start: libnss3.so. Strip and block modes withhold "
            "every page that needs a browser until it does. Run playwright install --with-deps chromium, which on "
            "Linux also installs the libraries Chromium needs",
        ),
    ],
)
def test_a_missing_or_broken_chromium_is_said_with_what_it_means_and_what_to_do(
    state: LocalChromium, scan: ScanChoice, warning: str
) -> None:
    why = "Chromium didn't start: libnss3.so" if state is LocalChromium.WONT_START else None
    assert browser_warning(state, why, ServerSettings(scan=scan)) == warning


def test_a_server_that_requires_a_browser_says_a_missing_one_withholds_pages() -> None:
    warning = browser_warning(LocalChromium.NOT_INSTALLED, None, ServerSettings(require_browser=True))
    assert warning is not None and "Strip and block modes withhold every page that needs a browser until it" in warning


def _started(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> int:
    """Start loupe mcp without serving, with no Chromium to find, and return how many times it looked."""
    looked: list[None] = []

    def probe() -> tuple[LocalChromium, str | None]:
        looked.append(None)
        return LocalChromium.NOT_INSTALLED, None

    monkeypatch.setattr(mcp_server, "probe_local_chromium", probe)
    monkeypatch.setattr(mcp_server, "build_server", lambda scanner, *, audit_summary=False: _NoRun())
    assert mcp_server.main(["--backend", "local", *arguments]) == 0
    for thread in threading.enumerate():
        if thread.name == mcp_server.BROWSER_CHECK_THREAD:
            thread.join()
    return len(looked)


def test_the_warning_goes_to_standard_error_and_a_markup_server_never_looks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _started(monkeypatch) == 1
    printed = capsys.readouterr()
    assert printed.out == "" and f"{GETS_THROUGH} To render pages" in printed.err
    assert _started(monkeypatch, "--scan", "markup") == 0
    assert "Chromium" not in capsys.readouterr().err


def test_loupe_mcp_with_no_chromium_warns_as_it_starts_and_still_serves(tmp_path: Path) -> None:
    pytest.importorskip("playwright.sync_api")
    environment = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(tmp_path)}
    process = subprocess.Popen(
        [sys.executable, "-m", "loupe_scan", "mcp", "--backend", "local"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        text=True,
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    try:
        serving, warning = process.stderr.readline(), process.stderr.readline()
        request = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        process.stdin.write(json.dumps(request) + "\n")
        process.stdin.flush()
        assert json.loads(process.stdout.readline())["id"] == 1
    finally:
        process.stdin.close()
        process.wait(timeout=30)
        process.stdout.close()
        process.stderr.close()
    assert serving.startswith("loupe mcp: serving fetch_page")
    assert warning.startswith("loupe mcp: Chromium for rendered scans: Playwright is installed, but its Chromium isn't")


@pytest.mark.parametrize(
    ("error", "fell_back", "outcome"),
    [
        (BrowserMissingError("Chromium for Playwright isn't installed"), Fallback.NO_BROWSER, "unchanged"),
        (RenderSetupError("Chromium didn't start: libnss3.so"), Fallback.BROWSER_FAILED, "withheld"),
    ],
)
def test_the_audit_log_marks_a_page_that_needed_a_browser_and_got_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception, fell_back: Fallback, outcome: str
) -> None:
    @contextmanager
    def refuse(
        endpoint: object = None, settings: object = None, *, public_only: bool = False, on_note: object = None
    ) -> Iterator[None]:
        raise error
        yield

    monkeypatch.setattr(mcp_server, "open_renderer", refuse)
    log = tmp_path / "audit.jsonl"
    audit = AuditLog(log)
    scanner = PageScanner(
        ServerSettings(allow_private_addresses=True), environment={}, on_note=lambda note: None, audit=audit
    )
    pages = {
        "/robots.txt": Route(status=404),
        "/scripted": html_route("<script>go()</script><p>Fresh bread.</p>"),
        "/plain": html_route("<p>Fresh bread.</p>"),
    }
    with serve_routes(pages) as site:
        for tool, path in (("fetch_page", "/scripted"), ("scan_page", "/scripted"), ("fetch_page", "/plain")):
            _call(scanner, tool, {"url": site.url(path)})
    audit.close()
    lines = [json.loads(line) for line in log.read_text(encoding="ascii").splitlines()]
    assert [line["fell_back"] for line in lines] == [fell_back.value, fell_back.value, None]
    assert [line["outcome"] for line in lines] == [outcome, "reported", "unchanged"]
