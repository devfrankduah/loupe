"""loupe doctor: each check, what it says to do, that it never shows a credential, and the command's exit codes."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from loupe_scan import cli, doctor, render
from loupe_scan.doctor import (
    EXIT_OK,
    EXIT_PROBLEM,
    HEADER,
    Check,
    Status,
    chromium_check,
    container_memory_mb,
    credentials_check,
    doctor_main,
    mcp_check,
    memory_check,
    report_lines,
)
from loupe_scan.render import RENDER_MEMORY_LIMIT_MB, LocalChromium, RenderSetupError, probe_local_chromium

TOKEN = "token-hunter2-not-real"
ENDPOINT = "wss://brd-customer-x-zone-y:password-hunter2@brd.superproxy.example:9222"


@pytest.mark.parametrize(
    ("state", "status", "step"),
    [
        (LocalChromium.SANDBOXED, Status.OK, None),
        (LocalChromium.UNSANDBOXED, Status.WARNING, "Run loupe as an ordinary user rather than root"),
        (
            LocalChromium.NO_PLAYWRIGHT,
            Status.MISSING,
            "pip install 'loupe-scan[render]' && playwright install chromium",
        ),
        (LocalChromium.NOT_INSTALLED, Status.MISSING, "run playwright install chromium"),
        (LocalChromium.WONT_START, Status.PROBLEM, "playwright install --with-deps chromium"),
    ],
)
def test_each_state_chromium_can_be_in_says_what_to_do(state: LocalChromium, status: Status, step: str | None) -> None:
    check = chromium_check(state, "Chromium didn't start: missing libnss3.so")
    assert check.status is status
    if step is None:
        assert check.next_step is None
    else:
        assert check.next_step is not None and step in check.next_step
    if state is LocalChromium.WONT_START:
        assert check.summary.endswith("won't start: Chromium didn't start: missing libnss3.so")


def test_memory_is_fine_with_room_for_a_rendered_page_and_a_warning_without() -> None:
    fine = memory_check(readable=True, available_mb=16_384)
    assert fine.status is Status.OK and fine.next_step is None
    assert f"more than {RENDER_MEMORY_LIMIT_MB:,} MB, and this machine has 16,384 MB" in fine.summary
    assert memory_check(readable=True, available_mb=None).status is Status.OK
    short = memory_check(readable=True, available_mb=2_048)
    assert short.status is Status.WARNING and "has 2,048 MB, less than the 4,096 MB" in short.summary
    assert short.next_step is not None and "--scan markup" in short.next_step
    unread = memory_check(readable=False, available_mb=16_384)
    assert unread.status is Status.WARNING and "only the 300 s deadline stops" in unread.summary


def test_a_containers_memory_limit_is_read_from_cgroup_v2_then_v1(tmp_path: Path) -> None:
    v2, v1 = tmp_path / "memory.max", tmp_path / "memory.limit_in_bytes"
    assert container_memory_mb([v2, v1]) is None
    v1.write_text(f"{3 * 1024**3}\n", encoding="ascii")
    assert container_memory_mb([v2, v1]) == 3072
    v2.write_text("max\n", encoding="ascii")
    assert container_memory_mb([v2, v1]) is None
    v2.write_text("2147483648\n", encoding="ascii")
    assert container_memory_mb([v2, v1]) == 2048


def test_the_mcp_extra_is_named_with_the_command_that_installs_it() -> None:
    assert mcp_check(True).status is Status.OK
    missing = mcp_check(False)
    assert missing.status is Status.MISSING and missing.next_step is not None
    assert "pip install 'loupe-scan[mcp]'" in missing.next_step


@pytest.mark.parametrize(
    ("environment", "status", "says"),
    [
        ({}, Status.OK, "Pages come from this machine"),
        ({"BRIGHTDATA_API_TOKEN": "  "}, Status.OK, "Pages come from this machine"),
        ({"BRIGHTDATA_API_TOKEN": TOKEN}, Status.OK, "come through Web Unlocker, and rendered scans run in local"),
        (
            {"BRIGHTDATA_API_TOKEN": TOKEN, "BRIGHTDATA_BROWSER_WSS": ENDPOINT},
            Status.OK,
            "renders them in the Browser API",
        ),
        ({"BRIGHTDATA_BROWSER_WSS": ENDPOINT}, Status.PROBLEM, "stops for want of the token"),
        ({"BRIGHTDATA_BROWSER_WSS": "https://user:password-hunter2@example.com"}, Status.PROBLEM, "ws:// or wss://"),
    ],
)
def test_the_credentials_say_where_pages_come_from_and_never_what_they_hold(
    environment: dict[str, str], status: Status, says: str
) -> None:
    check = credentials_check(environment)
    assert check.status is status and says in check.summary
    shown = f"{check.summary} {check.next_step}"
    assert "hunter2" not in shown and "brd-customer" not in shown


def test_the_report_lists_each_check_then_what_to_do() -> None:
    checks = [
        Check(Status.OK, "Python 3.13.1, loupe 1.0"),
        Check(Status.MISSING, "The mcp extra isn't installed", "pip install it"),
        Check(Status.PROBLEM, "Something's broken", "Fix it"),
    ]
    assert report_lines(checks) == [
        "ok       Python 3.13.1, loupe 1.0",
        "missing  The mcp extra isn't installed",
        "problem  Something's broken",
        "",
        "What to do next:",
        "- pip install it",
        "- Fix it",
    ]
    assert report_lines(checks[:1])[-1] == "Nothing to do: loupe has everything it needs here."


def _set_up(monkeypatch: pytest.MonkeyPatch, state: LocalChromium, *, mcp: bool) -> None:
    monkeypatch.setattr(doctor, "probe_local_chromium", lambda: (state, None))
    monkeypatch.setattr(doctor, "physical_memory_mb", lambda: 16_384)
    monkeypatch.setattr(doctor, "container_memory_mb", lambda: None)
    monkeypatch.setattr(doctor, "process_tree_memory", lambda pid: 1)
    found = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, package=None: (found(name, package) if mcp else None) if name == "mcp" else found(name, package),
    )


def test_loupe_doctor_exits_0_with_nothing_to_do_when_all_is_well(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    _set_up(monkeypatch, LocalChromium.SANDBOXED, mcp=True)
    assert doctor_main([], environment={}) == EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith(f"{HEADER}\n\nok       Python {sys.version_info[0]}.{sys.version_info[1]}.")
    assert out.endswith("\nNothing to do: loupe has everything it needs here.\n")


def test_loupe_doctor_exits_0_when_only_extras_are_missing_and_says_how_to_add_them(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_up(monkeypatch, LocalChromium.NO_PLAYWRIGHT, mcp=False)
    assert cli.main(["doctor"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "missing  Chromium for rendered scans" in out and "missing  The mcp extra" in out
    assert "- To render pages, as --render" in out and "- To serve loupe to an agent" in out


def test_loupe_doctor_exits_1_for_a_problem_and_never_shows_a_credential(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_up(monkeypatch, LocalChromium.SANDBOXED, mcp=True)
    assert doctor_main([], environment={"BRIGHTDATA_BROWSER_WSS": ENDPOINT}) == EXIT_PROBLEM
    out = capsys.readouterr().out
    assert "problem  BRIGHTDATA_BROWSER_WSS is set and BRIGHTDATA_API_TOKEN isn't" in out
    assert "hunter2" not in out and "brd-customer" not in out
    _set_up(monkeypatch, LocalChromium.WONT_START, mcp=True)
    assert doctor_main([], environment={"BRIGHTDATA_API_TOKEN": TOKEN}) == EXIT_PROBLEM
    assert TOKEN not in capsys.readouterr().out


def test_the_probe_starts_chromium_here_as_a_render_does() -> None:
    state, why = probe_local_chromium()
    if state in (LocalChromium.NO_PLAYWRIGHT, LocalChromium.NOT_INSTALLED):
        pytest.skip(f"Chromium for Playwright isn't installed: {why}")
    # CI lets the sandbox start, and macOS always does.
    if sys.platform == "darwin" or os.environ.get("LOUPE_TEST_REQUIRE_SANDBOX") == "1":
        assert (state, why) == (LocalChromium.SANDBOXED, None)
    else:
        assert state in (LocalChromium.SANDBOXED, LocalChromium.UNSANDBOXED)


def test_the_probe_says_when_chromium_isnt_installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pytest.importorskip("playwright")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    state, why = probe_local_chromium()
    assert state is LocalChromium.NOT_INSTALLED and why is not None and "playwright install chromium" in why


class _Browser:
    def __init__(self, closed: list[bool]) -> None:
        self.closed = closed

    def close(self) -> None:
        self.closed.append(True)


@pytest.mark.parametrize(
    ("sandboxed", "unsandboxed", "expected"),
    [
        (None, None, (LocalChromium.SANDBOXED, None)),
        (
            "Chromium didn't start: No usable sandbox!",
            None,
            (LocalChromium.UNSANDBOXED, "Chromium didn't start: No usable sandbox!"),
        ),
        (
            "Chromium didn't start: No usable sandbox!",
            "Chromium didn't start: libnss3.so",
            (LocalChromium.WONT_START, "Chromium didn't start: libnss3.so"),
        ),
        (
            "missing",
            None,
            (LocalChromium.NOT_INSTALLED, "Chromium for Playwright isn't installed. Run: playwright install chromium"),
        ),
    ],
)
def test_the_probe_tries_the_sandbox_first_then_without_it_as_a_render_does(
    monkeypatch: pytest.MonkeyPatch,
    sandboxed: str | None,
    unsandboxed: str | None,
    expected: tuple[LocalChromium, str | None],
) -> None:
    found = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, package=None: object() if name == "playwright" else found(name, package),
    )
    stopped: list[bool] = []
    closed: list[bool] = []
    monkeypatch.setattr(
        render, "_start_playwright", lambda: SimpleNamespace(chromium="chromium", stop=lambda: stopped.append(True))
    )
    tried: list[bool] = []

    def launch(
        launcher: object, endpoint: object, settings: object, proxy: object = None, *, sandbox: bool = True
    ) -> _Browser:
        tried.append(sandbox)
        failure = sandboxed if sandbox else unsandboxed
        if failure == "missing":
            raise render._ChromiumMissingError(
                "Chromium for Playwright isn't installed. Run: playwright install chromium"
            )
        if failure is not None:
            raise RenderSetupError(failure)
        return _Browser(closed)

    monkeypatch.setattr(render, "acquire_browser", launch)
    assert probe_local_chromium() == expected
    # The sandbox first, and without it only when it was the sandbox that failed; whatever started is closed again.
    assert tried == ([True] if sandboxed in (None, "missing") else [True, False])
    assert closed == ([True] if expected[0] in (LocalChromium.SANDBOXED, LocalChromium.UNSANDBOXED) else [])
    assert stopped == [True]
