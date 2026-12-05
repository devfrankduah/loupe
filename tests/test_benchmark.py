"""scripts/benchmark.py: it times the test pages in the modes it's given, and never names a page from a list."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parent.parent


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
