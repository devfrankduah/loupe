"""A test that always fails, for scripts/check_test_run.py.

Its name keeps it out of the normal run. CI runs it on its own and expects pytest to report one failure and exit 1:
if a plugin, a hook or a changed setting turned failures into passes, every other test would pass too, and this one
is how that shows.
"""

from __future__ import annotations


def test_this_has_to_fail() -> None:
    assert 1 + 1 == 3
