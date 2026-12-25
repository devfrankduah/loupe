"""scripts/check_test_run.py, which CI runs after the tests to show a failing test fails the run and none went missing."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("loupe_check_test_run", ROOT / "scripts" / "check_test_run.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check = _load()


@pytest.mark.parametrize(
    ("output", "counts"),
    [
        ("2953 passed in 744.32s (0:12:24)\n", {"passed": 2953}),
        ("===== 2953 passed, 2 warnings in 12.00s =====\n", {"passed": 2953, "warnings": 2}),
        (
            "FAILED tests/test_a.py::test_b - assert 2 == 3\n1 failed, 2952 passed in 700s\n",
            {"failed": 1, "passed": 2952},
        ),
        # A run that printed an earlier summary, such as a nested pytest's, ends with its own.
        ("1 failed in 0.03s\n...\n2953 passed in 700.1s\n", {"passed": 2953}),
    ],
)
def test_the_summary_line_is_read_from_the_end_of_the_output(output: str, counts: dict[str, int]) -> None:
    assert check.summary_counts(output) == counts


def test_a_run_in_parts_adds_up_and_one_without_a_summary_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(check, "run_canary", lambda: None)
    monkeypatch.setattr(check, "COUNT_FILE", tmp_path / "count.txt")
    (tmp_path / "count.txt").write_text("5\n", encoding="utf-8")
    parts = [tmp_path / "one.txt", tmp_path / "two.txt"]
    parts[0].write_text("2 passed, 1 warning in 3.00s\n", encoding="utf-8")
    parts[1].write_text("3 passed in 4.00s\n", encoding="utf-8")
    assert check.main([str(part) for part in parts]) == 0
    assert check.main([str(parts[0])]) == 1
    parts[1].write_text("2 passed, 1 failed in 4.00s\n", encoding="utf-8")
    assert check.main([str(part) for part in parts]) == 1
    assert "the run reported 1 failed" in capsys.readouterr().out
    parts[1].write_text("Killed\n", encoding="utf-8")
    assert check.main([str(part) for part in parts]) == 1
    assert "no summary line" in capsys.readouterr().err
    assert check.main([]) == 2


def test_output_without_a_summary_line_is_refused() -> None:
    for output in ("", "no tests ran in 0.01s\n", "collected 3 items\n"):
        with pytest.raises(ValueError, match="no summary line"):
            check.summary_counts(output)


def test_the_canary_has_to_fail_once_and_exit_1() -> None:
    assert check.canary_problem(1, "F\n1 failed in 0.03s\n") is None
    assert check.canary_problem(1, "1 failed, 1 warning in 0.03s\n") is None
    for returncode, output in (
        (0, "1 passed in 0.02s\n"),
        (1, "1 error in 0.02s\n"),
        (1, "1 failed, 1 passed in 0.02s\n"),
        (0, "1 failed in 0.03s\n"),
        (5, "no tests ran in 0.01s\n"),
        (2, "1 error in 0.10s\n"),
    ):
        assert check.canary_problem(returncode, output) is not None, (returncode, output)


def test_the_run_has_to_pass_exactly_as_many_tests_as_the_count_file_says() -> None:
    assert check.count_problem({"passed": 2953}, 2953) is None
    assert check.count_problem({"passed": 2953, "warnings": 4}, 2953) is None
    fewer = check.count_problem({"passed": 2950}, 2953)
    assert fewer is not None and "3 fewer than the 2953" in fewer
    more = check.count_problem({"passed": 2960}, 2953)
    assert more is not None and "change it to 2960" in more
    for counts in (
        {"passed": 2952, "failed": 1},
        {"passed": 2953, "skipped": 1},
        {"passed": 2953, "xfailed": 1},
        {"passed": 2953, "error": 1},
        {"passed": 2951, "errors": 2},
    ):
        problem = check.count_problem(counts, 2953)
        assert problem is not None and "where every test should pass" in problem, counts


def test_the_canary_fails_when_pytest_runs_it() -> None:
    assert check.run_canary() is None


def test_the_canary_stays_out_of_the_normal_run() -> None:
    assert not check.CANARY.name.startswith("test_") and not check.CANARY.stem.endswith("_test")
