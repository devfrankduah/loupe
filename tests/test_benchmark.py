"""scripts/benchmark.py: it times the test pages in the modes it's given, and never names a page from a list."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parent.parent
BASELINE = ROOT / "results" / "speed-baseline.json"


@pytest.fixture(scope="module")
def benchmark() -> ModuleType:
    spec = importlib.util.spec_from_file_location("loupe_benchmark", ROOT / "scripts" / "benchmark.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclass looks its module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_a_markup_run_times_each_test_page_without_a_browser(benchmark: ModuleType) -> None:
    timings, chromium = benchmark.time_test_pages(2, (benchmark.ScanChoice.MARKUP,))
    assert [(timing.page, timing.scan.value, timing.rendered, len(timing.seconds)) for timing in timings] == [
        ("test-page", "markup", "no", 2),
        ("animated-page", "markup", "no", 2),
    ]
    assert all(seconds > 0 for timing in timings for seconds in timing.seconds)
    assert chromium is None
    table = benchmark.pages_table(timings).splitlines()
    assert len(table) == 4
    assert table[2].startswith("| test-page | markup | no | ")


def test_a_list_of_pages_is_counted_by_outcome_and_no_page_is_named(
    benchmark: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    urls = tmp_path / "pages.txt"
    # A private address the scan refuses to fetch, and a URL loupe won't request at all.
    urls.write_text("# my pages\nhttp://127.0.0.1:9/a-private-page/\n\nnot-a-url-at-all\n", encoding="utf-8")
    assert benchmark.main(["--urls-file", str(urls), "--scan", "markup"]) == 0
    output = capsys.readouterr().out
    assert "| not scanned | 1 | " in output
    assert "| refused | 1 | " in output
    assert "| scanned |" not in output
    assert "\n2 pages, markup scan, loupe " in output
    assert "a-private-page" not in output and "not-a-url-at-all" not in output and "127.0.0.1" not in output


def test_an_empty_list_is_an_error(benchmark: ModuleType, tmp_path: Path) -> None:
    urls = tmp_path / "pages.txt"
    urls.write_text("# nothing yet\n\n", encoding="utf-8")
    with pytest.raises(SystemExit) as stopped:
        benchmark.main(["--urls-file", str(urls)])
    assert stopped.value.code == 2


@pytest.mark.parametrize(
    ("values", "expected"),
    [([5.0], 5.0), ([1.0, 2.0, 3.0], 3.0), ([float(n) for n in range(1, 11)], 9.0), ([3.0, 1.0, 2.0, 4.0], 4.0)],
)
def test_the_90th_percentile_is_nearest_rank(benchmark: ModuleType, values: list[float], expected: float) -> None:
    assert benchmark.nearest_rank(values, 90) == expected


# The baseline


def test_the_baselines_pages_need_a_browser_as_often_as_the_committed_numbers_say(benchmark: ModuleType) -> None:
    # How often auto opens the browser decides what a scan costs, and it's the one number here no machine changes.
    committed = json.loads(BASELINE.read_text(encoding="utf-8"))["pages"]
    with benchmark.baseline_pages() as urls:
        scanner = benchmark._scanner(benchmark.ScanChoice.MARKUP, allow_private=True)
        started = time.perf_counter()
        needs = {name: bool(scanner.scan(url, render=False).report.needs_browser) for name, url in urls.items()}
        took = time.perf_counter() - started
    assert needs == {name: page["browser"] for name, page in committed.items()}
    # Every page's markup in a time only a scan gone quadratic on a large one would pass, on a slow machine too.
    assert took < 60


def test_a_baseline_adds_up_its_pages(benchmark: ModuleType) -> None:
    pages = [benchmark.Measured(seconds, 100 + n, n > 2) for n, seconds in enumerate([0.1, 0.2, 0.3, 2.0, 4.0])]
    assert benchmark.summary(pages) == {
        "pages": 5,
        "opened_a_browser": 2,
        "all": {"seconds": {"p50": 0.3, "p95": 4.0, "worst": 4.0}, "peak_mb": {"p50": 102, "p95": 104, "worst": 104}},
        "markup_only": {
            "seconds": {"p50": 0.2, "p95": 0.3, "worst": 0.3},
            "peak_mb": {"p50": 101, "p95": 102, "worst": 102},
        },
        "in_a_browser": {
            "seconds": {"p50": 2.0, "p95": 4.0, "worst": 4.0},
            "peak_mb": {"p50": 103, "p95": 104, "worst": 104},
        },
    }


def test_saved_pages_are_added_up_and_never_named(
    benchmark: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = tmp_path / "saved"
    saved.mkdir()
    (saved / "a-private-page.html").write_text("<p>Bread.</p>", encoding="utf-8")
    monkeypatch.setattr(benchmark, "large_pages", dict)
    monkeypatch.setattr(benchmark, "TEST_PAGES", ())
    monkeypatch.setattr(benchmark, "DOCS", tmp_path)
    (tmp_path / "harness" / "control").mkdir(parents=True)
    (tmp_path / "harness" / "control" / "index.html").write_text("<p>Cake.</p>", encoding="utf-8")
    output = tmp_path / "baseline.json"
    assert benchmark.main(["--baseline", str(output), "--repeats", "1", "--saved-pages", str(saved)]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["pages"]["control"]["browser"] is False
    assert result["saved_pages"]["pages"] == 1
    assert "a-private-page" not in output.read_text(encoding="utf-8")
