"""Check the JSON loupe's container images wrote for the test page.

Usage: check_docker_results.py MARKUP... RENDERED, or check_docker_results.py --unsandboxed RENDERED

Each file but the last holds a markup scan of the test page, and the last a rendered scan. The expected totals come
from the page's ground truth, as check_action_results.py's do, so the check can't drift from the table the test suite
holds loupe to. A rendered scan has to have run in Chromium's sandbox, or with --unsandboxed, without it, as under
Docker's default seccomp profile, saying so in its one note.
"""

import json
import re
import sys
from pathlib import Path

GROUND_TRUTH = Path(__file__).resolve().parent.parent.parent / "docs" / "test-page" / "ground-truth.md"


def totals(mode: str) -> tuple[int, int]:
    """The findings and the instruction-like findings the ground truth gives for the Markup or Rendered scan."""
    text = GROUND_TRUTH.read_text(encoding="utf-8")
    match = re.search(rf"^- {mode} scan: (\d+) findings, (\d+) instruction-like\.$", text, re.MULTILINE)
    assert match is not None, f"the test page's ground truth gives no {mode.lower()} scan total"
    return int(match.group(1)), int(match.group(2))


# render.py's UNSANDBOXED_NOTE, which a test holds this to.
UNSANDBOXED_NOTE = (
    "rendered without Chromium's sandbox, which didn't start here, so a page exploiting a bug in Chromium could reach "
    "this machine"
)
unsandboxed = sys.argv[1:2] == ["--unsandboxed"]
given = sys.argv[2:] if unsandboxed else sys.argv[1:]
assert len(given) == 1 if unsandboxed else len(given) >= 2, __doc__
*markup, rendered = given
for path, mode, scan_mode in [*((path, "Markup", "static") for path in markup), (rendered, "Rendered", "rendered")]:
    (page,) = json.load(open(path, encoding="utf-8"))
    found = (page["scan_mode"], len(page["findings"]), page["instruction_like_count"])
    assert found == (scan_mode, *totals(mode)), (path, found)
# A page rendered without Chromium's sandbox says so in its notes. This page, served on loopback with private
# addresses allowed, should leave no other note.
(page,) = json.load(open(rendered, encoding="utf-8"))
assert page["rendering"]["notes"] == ([UNSANDBOXED_NOTE] if unsandboxed else []), page["rendering"]["notes"]
print("The images' results match the test page.")
