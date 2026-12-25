"""Check that a pytest run can fail, and that the last one ran every test it should have.

Usage: python scripts/check_test_run.py PYTEST_OUTPUT ...

CI runs it after the tests, with the files their output went to, one for each part they ran in. It first runs tests/canary_must_fail.py, whose one
test always fails, and expects pytest to report one failure and exit 1: a plugin or a hook that turned failures into
passes would let every other test pass as well. Then it reads the summary at the end of each PYTEST_OUTPUT and expects as
many tests to have passed in all as tests/test-count.txt says, and nothing else to have happened to any, so a test file that
stopped being collected shows up instead of leaving the run green. A commit that adds or removes tests changes that
number, where a reviewer sees it.

It exits 0 when both hold, 1 when either doesn't, and 2 on bad usage.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

USAGE = "Usage: python scripts/check_test_run.py PYTEST_OUTPUT ..."
ROOT = Path(__file__).resolve().parent.parent
CANARY = ROOT / "tests" / "canary_must_fail.py"
COUNT_FILE = ROOT / "tests" / "test-count.txt"
# The line pytest ends a run with, such as "2953 passed, 2 warnings in 744.32s (0:12:24)", with or without the
# equals signs round it that it adds when not run with -q.
_SUMMARY = re.compile(r"^=*\s*(?P<counts>\d+ \w+(?:, \d+ \w+)*) in \d+(?:\.\d+)?s\b", re.MULTILINE)
# Warnings don't change whether a test passed.
_HARMLESS = frozenset({"warning", "warnings"})


def summary_counts(output: str) -> dict[str, int]:
    """What pytest's last summary line counts, such as {"passed": 2953}, or ValueError if output has none."""
    matches = list(_SUMMARY.finditer(output))
    if not matches:
        raise ValueError("pytest's output has no summary line")
    counts: dict[str, int] = {}
    for part in matches[-1]["counts"].split(", "):
        number, outcome = part.split(" ")
        counts[outcome] = int(number)
    return counts


def _described(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{number} {outcome}" for outcome, number in counts.items())


def canary_problem(returncode: int, output: str) -> str | None:
    """What's wrong with pytest's run of the canary, or None if it failed as it has to."""
    try:
        counts = summary_counts(output)
    except ValueError:
        return f"pytest exited {returncode} on the canary without a summary line, where it should report 1 failed"
    outcomes = {outcome: number for outcome, number in counts.items() if outcome not in _HARMLESS}
    if returncode != 1 or outcomes != {"failed": 1}:
        return (
            f"pytest reported {_described(counts)} and exited {returncode} on a test that always fails, "
            "where it should report 1 failed and exit 1: something is turning failures into passes"
        )
    return None


def count_problem(counts: Mapping[str, int], expected: int) -> str | None:
    """What's wrong with a run that counted counts, against the expected number of passing tests, or None."""
    others = {outcome: number for outcome, number in counts.items() if outcome not in _HARMLESS | {"passed"}}
    if others:
        return f"the run reported {_described(others)}, where every test should pass"
    passed = counts.get("passed", 0)
    if passed < expected:
        return (
            f"{passed} tests passed, {expected - passed} fewer than the {expected} in {COUNT_FILE.name}: a test "
            "file may have stopped being collected, or tests were removed without changing the number"
        )
    if passed > expected:
        return (
            f"{passed} tests passed, more than the {expected} in {COUNT_FILE.name}: change it to {passed} in the "
            "commit that adds the tests"
        )
    return None


def run_canary() -> str | None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(CANARY)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return canary_problem(result.returncode, result.stdout)


def main(arguments: Sequence[str] | None = None) -> int:
    paths = list(sys.argv[1:] if arguments is None else arguments)
    if not paths:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        counts: Counter[str] = Counter()
        for path in paths:
            counts.update(summary_counts(Path(path).read_text(encoding="utf-8")))
        expected = int(COUNT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as error:
        print(f"can't check the run: {error}", file=sys.stderr)
        return 1
    problems = [problem for problem in (run_canary(), count_problem(counts, expected)) if problem is not None]
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print(f"the canary failed as it has to, and all {expected} tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
