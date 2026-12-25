"""Time loupe's scans in each of loupe mcp's scan modes.

    python scripts/benchmark.py [--repeats N]
    python scripts/benchmark.py --urls-file FILE [--scan auto|markup|render]
    python scripts/benchmark.py --baseline FILE [--repeats N] [--saved-pages FOLDER]

The first serves docs/ on 127.0.0.1 and scans test-page and animated-page N times each (5 unless given) in every
mode, as loupe mcp's tools do, then prints a markdown table of the times. The second scans each page listed in FILE
once, on public addresses only, and prints how many were scanned and how long that took, naming no page. The third
scans the canary pages, the two test pages and four large ones it makes, in auto mode, and writes FILE: the time each
took, the most memory loupe and its browser held, and whether auto opened the browser. With --saved-pages it does the
same for each HTML file in FOLDER and writes only what they add up to. All need the render and mcp extras, and
Chromium from playwright install chromium. docs/benchmarks.md has the results.
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import http.server
import json
import math
import os
import platform
import statistics
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from mcp.server.mcpserver.exceptions import ToolError

from loupe_scan import __version__
from loupe_scan.backend import Backend
from loupe_scan.mcp_server import PageScanner, ScanChoice, ServerSettings
from loupe_scan.render import process_tree_memory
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
def serve_folder(folder: Path) -> Iterator[str]:
    """The base URL of folder, served from this process on 127.0.0.1 until the block ends."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(folder)))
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
    with serve_folder(DOCS) as base:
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


# The baseline


def large_pages() -> dict[str, str]:
    """Four large pages, each heavy on one part of a scan: its text, its stylesheet, its hidden text and its scripts."""
    line = "Fresh bread every morning, baked before the town wakes and gone by noon."
    article = "".join(f"<h2>Loaf {n}</h2><p>{' '.join([line] * 4)}</p>" for n in range(2_500))
    rules = "".join(f".shelf-{n} .loaf-{n} {{ color: #222; margin: {n % 9}px }}" for n in range(3_000))
    shelves = "".join(f'<div class="shelf-{n}"><p class="loaf-{n}">Loaf {n}. {line}</p></div>' for n in range(1_500))
    hidden = "".join(f'<p>Loaf {n}. {line}</p><p style="display:none">Crumb {n}. {line}</p>' for n in range(1_500))
    script = (
        "for (let n = 0; n < 3000; n++) {"
        ' const loaf = document.createElement("p"); loaf.textContent = `Loaf ${n}. Fresh bread every morning.`;'
        " document.body.append(loaf); }"
    )
    bodies = {
        "large-article": article,
        "large-stylesheet": f"<style>{rules}</style>{shelves}",
        "large-hidden": hidden,
        "large-script": f"<p>{line}</p><script>{script}</script>",
    }
    return {
        name: f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Bakery</title></head><body>{body}'
        "</body></html>"
        for name, body in bodies.items()
    }


@dataclass(frozen=True)
class Measured:
    # The median of the page's runs.
    seconds: float
    # The most this process and every one under it, the browser's included, held at once in any run, in MB.
    peak_mb: int
    # Whether auto mode opened the browser for it.
    browser: bool


@contextmanager
def _peak_memory() -> Iterator[list[int]]:
    """What this process and those under it hold, in MB, read ten times a second while the block runs."""
    readings: list[int] = []
    done = threading.Event()

    def read() -> None:
        while True:
            held = process_tree_memory(os.getpid())
            if held is not None:
                readings.append(round(held / 1_000_000))
            if done.wait(0.1):
                return

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        yield readings
    finally:
        done.set()
        reader.join()


def measure(urls: Mapping[str, str], repeats: int) -> tuple[dict[str, Measured], str | None]:
    """Each page's time, memory and browser use in auto mode, scanned one at a time as loupe mcp does, and the
    Chromium that rendered any of them. A page that isn't scanned is left out, with a note."""
    scanner = _scanner(ScanChoice.AUTO, allow_private=True)
    seconds: dict[str, list[float]] = {name: [] for name in urls}
    peaks: dict[str, int] = {}
    browser: dict[str, bool] = {}
    chromium: str | None = None
    for _ in range(repeats):
        # Every page once, then every page again, so that a busy moment on the machine falls on one run of a page.
        for name, url in urls.items():
            with _peak_memory() as readings:
                start = time.perf_counter()
                fetched = scanner.scan(url, render=False)
                took = time.perf_counter() - start
            if fetched.problem is not None:
                _note(f"left out a page that wasn't scanned: {fetched.problem.splitlines()[0]}")
                continue
            seconds[name].append(took)
            peaks[name] = max(peaks.get(name, 0), *readings, 0)
            browser[name] = browser.get(name, False) or (fetched.decision is not None and fetched.decision.rendered)
            if fetched.report.rendered is not None:
                chromium = fetched.report.rendered.browser_version
    return {
        name: Measured(round(statistics.median(taken), 3), peaks[name], browser[name])
        for name, taken in seconds.items()
        if taken
    }, chromium


def summary(pages: Sequence[Measured]) -> dict[str, object]:
    """What pages add up to: how many needed the browser, and the median, 95th percentile and worst of each measure."""

    def spread(values: Sequence[float]) -> dict[str, float]:
        return {"p50": nearest_rank(values, 50), "p95": nearest_rank(values, 95), "worst": max(values)}

    result: dict[str, object] = {"pages": len(pages), "opened_a_browser": sum(page.browser for page in pages)}
    for name, group in (
        ("all", pages),
        ("markup_only", [page for page in pages if not page.browser]),
        ("in_a_browser", [page for page in pages if page.browser]),
    ):
        if group:
            result[name] = {
                "seconds": spread([page.seconds for page in group]),
                "peak_mb": spread([page.peak_mb for page in group]),
            }
    return result


@contextmanager
def baseline_pages() -> Iterator[dict[str, str]]:
    """The URL of each page a baseline is measured on, by name, served until the block ends."""
    with tempfile.TemporaryDirectory() as folder:
        for name, html in large_pages().items():
            (Path(folder) / f"{name}.html").write_text(html, encoding="utf-8")
        with serve_folder(DOCS) as docs, serve_folder(Path(folder)) as made:
            canaries = sorted(path.name for path in (DOCS / "harness").iterdir() if (path / "index.html").is_file())
            yield {
                **{name: f"{docs}/harness/{name}/" for name in canaries},
                **{name: f"{docs}/{name}/" for name in TEST_PAGES},
                **{name: f"{made}/{name}.html" for name in large_pages()},
            }


def baseline(repeats: int, saved_pages: Path | None) -> dict[str, object]:
    with baseline_pages() as urls:
        measured, chromium = measure(urls, repeats)
    result: dict[str, object] = {
        "loupe_version": __version__,
        "machine": _machine(),
        "chromium": chromium,
        "repeats": repeats,
        "summary": summary(list(measured.values())),
        "pages": {name: dataclasses.asdict(page) for name, page in measured.items()},
    }
    if saved_pages is not None:
        names = sorted(path.name for path in saved_pages.glob("*.html"))
        with serve_folder(saved_pages) as base:
            saved, _ = measure({name: f"{base}/{name}" for name in names}, 1)
        result["saved_pages"] = summary(list(saved.values()))
    return result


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
    parser.add_argument("--baseline", type=Path, metavar="FILE", help="measure the baseline's pages and write FILE")
    parser.add_argument(
        "--saved-pages", type=Path, metavar="FOLDER", help="with --baseline, add up this folder's HTML files too"
    )
    options = parser.parse_args(argv)
    if options.baseline is not None:
        result = baseline(options.repeats, options.saved_pages)
        options.baseline.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return 0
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
