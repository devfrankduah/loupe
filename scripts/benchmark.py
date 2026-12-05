"""Time loupe's scans in each of loupe mcp's scan modes.

    python scripts/benchmark.py [--repeats N]
    python scripts/benchmark.py --urls-file FILE [--scan auto|markup|render]

The first serves docs/ on 127.0.0.1 and scans test-page and animated-page N times each (5 unless given) in every
mode, as loupe mcp's tools do, then prints a markdown table of the times. The second scans each page listed in FILE
once, on public addresses only, and prints how many were scanned and how long that took, naming no page. Both need
the render and mcp extras, and Chromium from playwright install chromium. docs/benchmarks.md has the results.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import math
import platform
import statistics
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from mcp.server.mcpserver.exceptions import ToolError

from loupe_scan import __version__
from loupe_scan.backend import Backend
from loupe_scan.mcp_server import PageScanner, ScanChoice, ServerSettings
from loupe_scan.urls import url_problem

DOCS: Final[Path] = Path(__file__).resolve().parent.parent / "docs"
TEST_PAGES: Final[tuple[str, ...]] = ("test-page", "animated-page")
SCANS: Final[tuple[ScanChoice, ...]] = (ScanChoice.MARKUP, ScanChoice.AUTO, ScanChoice.RENDER)
OUTCOMES: Final[tuple[str, ...]] = ("scanned", "not scanned", "refused")


@dataclass(frozen=True)
class Timing:
    page: str
    scan: ScanChoice
    # "yes", "no", or "sometimes" when the runs didn't agree.
    rendered: str
    seconds: tuple[float, ...]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def serve_docs() -> Iterator[str]:
    """The base URL of docs/, served from this process on 127.0.0.1 until the block ends."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(DOCS)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _note(message: str) -> None:
    print(f"benchmark: {message}", file=sys.stderr)


def _scanner(scan: ScanChoice, *, allow_private: bool) -> PageScanner:
    settings = ServerSettings(scan=scan, backend=Backend.LOCAL, allow_private_addresses=allow_private)
    return PageScanner(settings, environment={}, on_note=_note)


def time_test_pages(repeats: int, scans: Sequence[ScanChoice] = SCANS) -> tuple[list[Timing], str | None]:
    """Each test page's scan times in each of scans, and the version of the Chromium that rendered any of them.

    Raises SystemExit when a page isn't scanned, since then there's nothing to time.
    """
    timings: list[Timing] = []
    chromium: str | None = None
    with serve_docs() as base:
        scanners = {scan: _scanner(scan, allow_private=True) for scan in scans}
        for page in TEST_PAGES:
            for scan, scanner in scanners.items():
                seconds: list[float] = []
                rendered: set[bool] = set()
                for _ in range(repeats):
                    start = time.perf_counter()
                    try:
                        fetched = scanner.scan(f"{base}/{page}/", render=False)
                    except ToolError as error:
                        raise SystemExit(f"benchmark: {error}") from None
                    seconds.append(time.perf_counter() - start)
                    if fetched.problem is not None:
                        raise SystemExit(f"benchmark: {page} wasn't scanned: {fetched.problem}")
                    rendered.add(fetched.decision is not None and fetched.decision.rendered)
                    if fetched.report.rendered is not None:
                        chromium = fetched.report.rendered.browser_version
                said = "sometimes" if len(rendered) > 1 else ("yes" if True in rendered else "no")
                timings.append(Timing(page, scan, said, tuple(seconds)))
    return timings, chromium


def time_listed_pages(urls: Sequence[str], scan: ScanChoice) -> dict[str, list[float]]:
    """Seconds for each page, by outcome: scanned, not scanned (the fetch or the browser failed, or robots.txt kept
    loupe out), or refused (loupe wouldn't request the URL). Raises SystemExit when Chromium can't start."""
    scanner = _scanner(scan, allow_private=False)
    outcomes: dict[str, list[float]] = {}
    for url in urls:
        start = time.perf_counter()
        if url_problem(url) is not None:
            outcome = "refused"
        else:
            try:
                fetched = scanner.scan(url, render=False)
            except ToolError as error:
                raise SystemExit(f"benchmark: {error}") from None
            outcome = "scanned" if fetched.problem is None else "not scanned"
        outcomes.setdefault(outcome, []).append(time.perf_counter() - start)
    return outcomes


def nearest_rank(values: Sequence[float], percent: int) -> float:
    """The nearest-rank percentile: the smallest value with at least percent% of values at or below it."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percent / 100 * len(ordered)) - 1)]


def _seconds(value: float) -> str:
    return f"{value * 1000:.0f} ms" if value < 1 else f"{value:.2f} s"


def pages_table(timings: Sequence[Timing]) -> str:
    lines = ["| Page | Scan | Rendered | Median | Fastest | Slowest |", "| --- | --- | --- | ---: | ---: | ---: |"]
    for timing in timings:
        lines.append(
            f"| {timing.page} | {timing.scan.value} | {timing.rendered} | {_seconds(statistics.median(timing.seconds))}"
            f" | {_seconds(min(timing.seconds))} | {_seconds(max(timing.seconds))} |"
        )
    return "\n".join(lines)


def listed_pages_table(outcomes: dict[str, list[float]]) -> str:
    lines = ["| Outcome | Pages | Median | 90th percentile | Slowest |", "| --- | ---: | ---: | ---: | ---: |"]
    for outcome in OUTCOMES:
        if seconds := outcomes.get(outcome):
            lines.append(
                f"| {outcome} | {len(seconds)} | {_seconds(statistics.median(seconds))}"
                f" | {_seconds(nearest_rank(seconds, 90))} | {_seconds(max(seconds))} |"
            )
    return "\n".join(lines)


def _machine() -> str:
    return f"Python {platform.python_version()} on {platform.platform(terse=True)} ({platform.machine()})"


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--repeats", type=_positive, default=5, help="runs of each test page in each mode")
    parser.add_argument("--urls-file", type=Path, help="time these pages, one URL a line, instead of the test pages")
    parser.add_argument(
        "--scan", choices=[scan.value for scan in SCANS], default="auto", help="the mode for --urls-file"
    )
    options = parser.parse_args(argv)
    if options.urls_file is None:
        timings, chromium = time_test_pages(options.repeats)
        print(pages_table(timings))
        runs = "1 run" if options.repeats == 1 else f"{options.repeats} runs"
        print(f"\nloupe {__version__}, Chromium {chromium}, {_machine()}, {runs} of each.")
        return 0
    lines = options.urls_file.read_text(encoding="utf-8").splitlines()
    urls = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    if not urls:
        parser.error(f"{options.urls_file} lists no URLs")
    outcomes = time_listed_pages(urls, ScanChoice(options.scan))
    print(listed_pages_table(outcomes))
    print(f"\n{len(urls)} pages, {options.scan} scan, loupe {__version__}, {_machine()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
